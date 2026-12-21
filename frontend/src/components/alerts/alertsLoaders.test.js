// The Alerts tab's requests, run with fake timers: the 90-second limit on
// every request, the "waking up" note, the back-off, and what the tab shows
// when a request runs out of time (never a spinner forever, never an
// unhandled rejection).
import { getEventListeners } from "node:events";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import replaySample from "./__fixtures__/replay_sample.json";
import { normalizeReplay, normalizeStatus } from "./alertsUtils.js";
import {
  POLL_MS,
  REQUEST_TIMEOUT_MS,
  RETRY_DELAYS_MS,
  UNAVAILABLE_AFTER,
  WAKING_AFTER_MS,
  createStatusPoller,
  fetchJson,
  retryDelay,
  startReplayLoad,
} from "./alertsLoaders.js";

// Stands in for fetch: each request waits until the test answers it, and an
// aborted request fails the way the browser's does, with an AbortError.
function fakeFetch() {
  const calls = [];
  const impl = (url, init) => new Promise((resolve, reject) => {
    calls.push({ url, signal: init.signal, resolve, reject });
    const abort = () => reject(new DOMException("The operation was aborted.", "AbortError"));
    if (init.signal.aborted) abort();
    else init.signal.addEventListener("abort", abort);
  });
  return { impl, calls };
}

/** A response; with no body given, reading it as JSON fails. */
const answer = (status, body) => ({
  status,
  ok: status >= 200 && status < 300,
  json: async () => {
    if (body === undefined) throw new SyntaxError("Unexpected end of JSON input");
    return body;
  },
});

/** Runs every promise that is ready; the fake clock does not move. */
const settle = () => vi.advanceTimersByTimeAsync(0);
const outcomeOf = (promise) => promise.then(() => "answered", (e) => e.name);

let unhandled = [];
const onUnhandled = (reason) => unhandled.push(reason);

beforeEach(() => {
  unhandled = [];
  process.on("unhandledRejection", onUnhandled);
  vi.useFakeTimers();
});

afterEach(async () => {
  await settle();
  vi.useRealTimers();
  await new Promise((resolve) => setTimeout(resolve, 0)); // let Node report any unhandled rejection
  process.off("unhandledRejection", onUnhandled);
  expect(unhandled).toEqual([]);
});

describe("fetchJson", () => {
  it("reads a JSON answer and leaves no timer behind", async () => {
    const f = fakeFetch();
    const p = fetchJson("/api/alerts/status", { fetchImpl: f.impl });
    expect(f.calls).toHaveLength(1);
    f.calls[0].resolve(answer(200, { a: 1 }));
    await expect(p).resolves.toEqual({ status: 200, ok: true, data: { a: 1 } });
    expect(vi.getTimerCount()).toBe(0);
  });

  it("gives no data for a body that is not JSON, or for an answer that is not 2xx", async () => {
    const f = fakeFetch();
    const notJson = fetchJson("/a", { fetchImpl: f.impl });
    f.calls[0].resolve(answer(200));
    await expect(notJson).resolves.toEqual({ status: 200, ok: true, data: null });
    const down = fetchJson("/b", { fetchImpl: f.impl });
    f.calls[1].resolve(answer(503, { detail: "unavailable" }));
    await expect(down).resolves.toEqual({ status: 503, ok: false, data: null });
  });

  it("aborts a request with no answer after 90 seconds, like the sign-up form", async () => {
    expect(REQUEST_TIMEOUT_MS).toBe(90 * 1000);
    const f = fakeFetch();
    const outcome = outcomeOf(fetchJson("/a", { fetchImpl: f.impl }));
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS - 1);
    expect(f.calls[0].signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(await outcome).toBe("TimeoutError");
    expect(f.calls[0].signal.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("counts the time spent reading the body", async () => {
    const f = fakeFetch();
    const outcome = outcomeOf(fetchJson("/a", { fetchImpl: f.impl }));
    const { signal } = f.calls[0];
    f.calls[0].resolve({
      status: 200,
      ok: true,
      json: () => new Promise((_, reject) => {
        signal.addEventListener("abort", () => reject(new DOMException("The operation was aborted.", "AbortError")));
      }),
    });
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
    expect(await outcome).toBe("TimeoutError");
  });

  it("keeps the limit even when fetch ignores the abort", async () => {
    const outcome = outcomeOf(fetchJson("/a", { fetchImpl: () => new Promise(() => {}) }));
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
    expect(await outcome).toBe("TimeoutError");
    expect(vi.getTimerCount()).toBe(0);
  });

  it("reports the caller's own abort as an AbortError, at once", async () => {
    const f = fakeFetch();
    const ctrl = new AbortController();
    const outcome = outcomeOf(fetchJson("/a", { signal: ctrl.signal, fetchImpl: f.impl }));
    ctrl.abort();
    expect(await outcome).toBe("AbortError");
    expect(f.calls[0].signal.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    // A signal that is already aborted: no request goes out unanswered.
    expect(await outcomeOf(fetchJson("/b", { signal: ctrl.signal, fetchImpl: f.impl }))).toBe("AbortError");
    expect(vi.getTimerCount()).toBe(0);
  });

  it("passes a network failure through", async () => {
    const p = fetchJson("/a", { fetchImpl: () => Promise.reject(new TypeError("Failed to fetch")) });
    await expect(p).rejects.toThrow(TypeError);
    expect(vi.getTimerCount()).toBe(0);
  });

  // The replay loader passes one signal to every try, so a listener left on it
  // would pile up with each retry.
  it("takes its listener off the caller's signal when it is done", async () => {
    const f = fakeFetch();
    const ctrl = new AbortController();
    const listeners = () => getEventListeners(ctrl.signal, "abort").length;
    const answered = fetchJson("/a", { signal: ctrl.signal, fetchImpl: f.impl });
    expect(listeners()).toBe(1);
    f.calls[0].resolve(answer(200, { a: 1 }));
    await answered;
    expect(listeners()).toBe(0);
    const timedOut = outcomeOf(fetchJson("/b", { signal: ctrl.signal, fetchImpl: f.impl }));
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
    expect(await timedOut).toBe("TimeoutError");
    expect(listeners()).toBe(0);
    const failed = fetchJson("/c", { signal: ctrl.signal, fetchImpl: () => Promise.reject(new TypeError("Failed to fetch")) });
    await expect(failed).rejects.toThrow(TypeError);
    expect(listeners()).toBe(0);
  });

  it("backs off like the map: 2, 5, 15 and 30 seconds, then once a minute", () => {
    expect(RETRY_DELAYS_MS).toEqual([2000, 5000, 15000, 30000, 60000]);
    expect([1, 2, 3, 4, 5, 6, 40].map(retryDelay)).toEqual([2000, 5000, 15000, 30000, 60000, 60000, 60000]);
    expect(retryDelay(0)).toBe(2000);
  });
});

describe("startReplayLoad (GET /api/alerts/replay/<id>)", () => {
  const load = (f) => {
    const states = [];
    const stop = startReplayLoad({
      url: "/api/alerts/replay/s123456_20260704T2100",
      normalize: normalizeReplay,
      onState: (s) => states.push(s),
      fetchImpl: f.impl,
    });
    return { states, phases: () => states.map((s) => s.phase), stop };
  };

  it("shows the replay when it arrives", async () => {
    const f = fakeFetch();
    const r = load(f);
    expect(r.phases()).toEqual(["loading"]);
    expect(f.calls[0].url).toBe("/api/alerts/replay/s123456_20260704T2100");
    f.calls[0].resolve(answer(200, replaySample));
    await settle();
    expect(r.phases()).toEqual(["loading", "ready"]);
    expect(r.states[1].replay.hours).toHaveLength(19);
    expect(vi.getTimerCount()).toBe(0); // the "waking" timer is cleared too
  });

  it("says it is waking after 4 s, and not available once a request runs out of time; retries go on", async () => {
    const f = fakeFetch();
    const r = load(f);
    await vi.advanceTimersByTimeAsync(WAKING_AFTER_MS);
    expect(r.phases()).toEqual(["loading", "waking"]);
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS - WAKING_AFTER_MS - 1);
    expect(r.phases()).toEqual(["loading", "waking"]);
    await vi.advanceTimersByTimeAsync(1);
    expect(r.phases()).toEqual(["loading", "waking", "unavailable"]);
    expect(f.calls[0].signal.aborted).toBe(true);
    // The back-off retry comes 2 s later.
    await vi.advanceTimersByTimeAsync(RETRY_DELAYS_MS[0] - 1);
    expect(f.calls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(f.calls).toHaveLength(2);
    // A quick failure now does not bring "waking up" back.
    f.calls[1].resolve(answer(502));
    await settle();
    expect(r.phases().at(-1)).toBe("unavailable");
    // The next retry, 5 s later, gets the file and the replay appears.
    await vi.advanceTimersByTimeAsync(RETRY_DELAYS_MS[1]);
    expect(f.calls).toHaveLength(3);
    f.calls[2].resolve(answer(200, replaySample));
    await settle();
    expect(r.phases().at(-1)).toBe("ready");
    r.stop();
    expect(vi.getTimerCount()).toBe(0);
  });

  it("keeps the back-off for quick failures: waking until the 4th failure in a row", async () => {
    const f = fakeFetch();
    const r = load(f);
    f.calls[0].reject(new TypeError("Failed to fetch"));
    await settle();
    expect(r.phases()).toEqual(["loading", "waking"]);
    for (let i = 1; i < UNAVAILABLE_AFTER; i++) {
      await vi.advanceTimersByTimeAsync(retryDelay(i));
      expect(f.calls).toHaveLength(i + 1);
      f.calls[i].resolve(answer(503));
      await settle();
      expect(r.phases().at(-1)).toBe(i + 1 >= UNAVAILABLE_AFTER ? "unavailable" : "waking");
    }
    expect(r.phases()).toEqual(["loading", "waking", "unavailable"]);
    r.stop();
  });

  it("says not found for a 404 or a file it cannot draw, and stops asking", async () => {
    const f = fakeFetch();
    const r = load(f);
    f.calls[0].resolve(answer(404, { detail: "not_found" }));
    await settle();
    expect(r.phases()).toEqual(["loading", "not_found"]);
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
    expect(f.calls).toHaveLength(1);
    const g = fakeFetch();
    const bad = load(g);
    g.calls[0].resolve(answer(200, { hours: "not a list" }));
    await settle();
    expect(bad.phases()).toEqual(["loading", "not_found"]);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("stops at once when the replay closes: no more requests, states or timers", async () => {
    const f = fakeFetch();
    const r = load(f);
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS); // ran out of time; a retry is due in 2 s
    r.stop();
    const shown = r.states.length;
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);
    expect(f.calls).toHaveLength(1);
    expect(r.states).toHaveLength(shown);
    expect(vi.getTimerCount()).toBe(0);

    const g = fakeFetch();
    const s = load(g);
    s.stop(); // while the first request is on its way
    await settle();
    expect(g.calls[0].signal.aborted).toBe(true);
    expect(s.phases()).toEqual(["loading"]);
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("createStatusPoller (GET /api/alerts/status)", () => {
  const STATUS_JSON = {
    updated_at: "2026-12-21T04:07:31Z",
    zips: { 75212: { zip: "75212", status: "ok", nowcast: 18.2, updated_at: "2026-12-21T04:07:31Z" } },
  };
  const makePoller = (f, memory = { status: null, statusAt: 0 }) => {
    const s = { phases: [], statuses: [], memory, hidden: false };
    s.poller = createStatusPoller({
      url: "/api/alerts/status",
      memory,
      normalize: normalizeStatus,
      onStatus: (status) => s.statuses.push(status),
      onPhase: (phase) => s.phases.push(phase),
      isHidden: () => s.hidden,
      fetchImpl: f.impl,
    });
    return s;
  };

  it("goes from loading to waking at 4 s and to not available when a request runs out of time; a retry brings the status", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    expect(f.calls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(WAKING_AFTER_MS);
    expect(s.phases).toEqual(["waking"]);
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS - WAKING_AFTER_MS);
    expect(s.phases).toEqual(["waking", "unavailable"]);
    expect(f.calls[0].signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(RETRY_DELAYS_MS[0]);
    expect(f.calls).toHaveLength(2);
    f.calls[1].resolve(answer(200, STATUS_JSON));
    await settle();
    expect(s.phases).toEqual(["waking", "unavailable", "ready"]);
    expect(s.statuses).toHaveLength(1);
    expect(s.memory.status.zips["75212"].nowcast).toBe(18.2);
    // From then on it asks every 5 minutes.
    await vi.advanceTimersByTimeAsync(POLL_MS - 1);
    expect(f.calls).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(f.calls).toHaveLength(3);
    s.poller.stop();
  });

  it("keeps the last status on screen when a later poll runs out of time, and tries again", async () => {
    const f = fakeFetch();
    const memory = { status: normalizeStatus(STATUS_JSON), statusAt: Date.now() };
    const s = makePoller(f, memory);
    s.poller.start();
    expect(f.calls).toHaveLength(0); // the status is fresh: it waits for the next poll
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(f.calls).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
    expect(f.calls[0].signal.aborted).toBe(true);
    expect(s.phases).toEqual([]);
    expect(memory.status).not.toBeNull();
    await vi.advanceTimersByTimeAsync(RETRY_DELAYS_MS[0]);
    expect(f.calls).toHaveLength(2);
    s.poller.stop();
  });

  it("keeps the back-off for quick failures, and a body that is not a status counts as one", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    f.calls[0].resolve(answer(200, ["not", "a", "status"]));
    await settle();
    expect(s.phases).toEqual(["waking"]);
    for (let i = 1; i < UNAVAILABLE_AFTER; i++) {
      await vi.advanceTimersByTimeAsync(retryDelay(i));
      expect(f.calls).toHaveLength(i + 1);
      f.calls[i].reject(new TypeError("Failed to fetch"));
      await settle();
    }
    expect(s.phases).toEqual(["waking", "unavailable"]);
    s.poller.stop();
  });

  it("stops asking when this backend has no alerts service (404)", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    f.calls[0].resolve(answer(404, { detail: "Not Found" }));
    await settle();
    expect(s.phases).toEqual(["unavailable"]);
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000);
    expect(f.calls).toHaveLength(1);
    expect(vi.getTimerCount()).toBe(0);
    s.poller.stop();
  });

  it("does not poll a hidden page, and asks again when it is shown", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    f.calls[0].resolve(answer(200, STATUS_JSON));
    await settle();
    s.hidden = true;
    s.poller.pause();
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000);
    expect(f.calls).toHaveLength(1);
    s.hidden = false;
    s.poller.resume(); // the status is an hour old: ask at once
    expect(f.calls).toHaveLength(2);
    s.poller.resume(); // a request on its way is not started over
    expect(f.calls).toHaveLength(2);
    expect(f.calls[1].signal.aborted).toBe(false);
    s.poller.stop();
  });

  it("starts over on Try again: loading at once, then waking after 4 s", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS);
    expect(s.phases).toEqual(["waking", "unavailable"]);
    s.poller.retry();
    expect(s.phases.at(-1)).toBe("loading");
    expect(f.calls).toHaveLength(2); // right away, not after the back-off
    await vi.advanceTimersByTimeAsync(WAKING_AFTER_MS);
    expect(s.phases.at(-1)).toBe("waking");
    f.calls[1].resolve(answer(200, STATUS_JSON));
    await settle();
    expect(s.phases.at(-1)).toBe("ready");
    s.poller.stop();
  });

  it("starts the count over on Try again: a quick failure after it says waking, and the next try comes 2 s later", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    await vi.advanceTimersByTimeAsync(REQUEST_TIMEOUT_MS); // the first request runs out of time
    await vi.advanceTimersByTimeAsync(RETRY_DELAYS_MS[0]); // the back-off retry goes out...
    expect(f.calls).toHaveLength(2);
    f.calls[1].resolve(answer(502)); // ...and fails at once: 2 failures, one of them a timeout
    await settle();
    expect(s.phases).toEqual(["waking", "unavailable"]);
    s.poller.retry();
    expect(f.calls).toHaveLength(3);
    f.calls[2].resolve(answer(503)); // the first failure since Try again
    await settle();
    expect(s.phases).toEqual(["waking", "unavailable", "loading", "waking"]);
    await vi.advanceTimersByTimeAsync(RETRY_DELAYS_MS[0] - 1);
    expect(f.calls).toHaveLength(3);
    await vi.advanceTimersByTimeAsync(1);
    expect(f.calls).toHaveLength(4);
    s.poller.stop();
  });

  it("starts the back-off over after a good status", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    f.calls[0].reject(new TypeError("Failed to fetch"));
    await settle();
    for (let i = 1; i < UNAVAILABLE_AFTER - 1; i++) {
      await vi.advanceTimersByTimeAsync(retryDelay(i));
      f.calls[i].resolve(answer(502));
      await settle();
    }
    const k = UNAVAILABLE_AFTER - 1; // quick failures so far, still "waking"
    expect(s.phases).toEqual(["waking"]);
    await vi.advanceTimersByTimeAsync(retryDelay(k));
    expect(f.calls).toHaveLength(k + 1);
    f.calls[k].resolve(answer(200, STATUS_JSON));
    await settle();
    expect(s.phases).toEqual(["waking", "ready"]);
    await vi.advanceTimersByTimeAsync(POLL_MS);
    expect(f.calls).toHaveLength(k + 2);
    f.calls[k + 1].resolve(answer(503)); // a later poll fails: the first failure since the good status
    await settle();
    await vi.advanceTimersByTimeAsync(RETRY_DELAYS_MS[0]);
    expect(f.calls).toHaveLength(k + 3);
    expect(s.phases).toEqual(["waking", "ready"]); // the status stays on screen
    s.poller.stop();
  });

  it("sets no timer for an answer that comes while the page is hidden, and asks when it is shown", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    s.hidden = true;
    s.poller.pause(); // hidden while the first request is on its way
    f.calls[0].resolve(answer(200, STATUS_JSON));
    await settle();
    expect(s.phases).toEqual(["ready"]);
    expect(vi.getTimerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000);
    expect(f.calls).toHaveLength(1);
    s.hidden = false;
    s.poller.resume(); // an hour later the status is due
    expect(f.calls).toHaveLength(2);
    s.poller.stop();

    // A failure while hidden does not retry until the page is shown.
    const g = fakeFetch();
    const t = makePoller(g);
    t.poller.start();
    t.hidden = true;
    t.poller.pause();
    g.calls[0].reject(new TypeError("Failed to fetch"));
    await settle();
    expect(t.phases).toEqual(["waking"]);
    expect(vi.getTimerCount()).toBe(0);
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000);
    expect(g.calls).toHaveLength(1);
    t.hidden = false;
    t.poller.resume(); // still no status: it asks at once
    expect(g.calls).toHaveLength(2);
    t.poller.stop();
  });

  it("does not count a request it replaced as a failure", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    s.poller.retry(); // replaces the request on its way
    await settle();
    expect(f.calls).toHaveLength(2);
    expect(f.calls[0].signal.aborted).toBe(true);
    expect(s.phases).toEqual([]); // still loading: no "waking up", no retry timer
    f.calls[1].resolve(answer(200, STATUS_JSON));
    await settle();
    expect(s.phases).toEqual(["ready"]);
    expect(vi.getTimerCount()).toBe(1); // only the next poll
    s.poller.stop();
  });

  it("stops at once when the tab closes: the request is aborted and nothing more happens", async () => {
    const f = fakeFetch();
    const s = makePoller(f);
    s.poller.start();
    s.poller.stop();
    await settle();
    expect(f.calls[0].signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(60 * 60 * 1000);
    expect(f.calls).toHaveLength(1);
    expect(s.phases).toEqual([]);
    expect(vi.getTimerCount()).toBe(0);
  });
});

/**
 * The Alerts tab's requests: the status poll (GET /api/alerts/status) and the
 * replay download (GET /api/alerts/replay/<id>). They are written without
 * React, so the time limit, the retries and the back-off are tested with fake
 * timers (alertsLoaders.test.js); AlertsTab.jsx and AlertReplay.jsx only pass
 * what they report on to React state.
 *
 * Every request gives up after REQUEST_TIMEOUT_MS, like the sign-up form. A
 * request that ran out of time counts as a failure: when nothing is on screen
 * yet, the tab says the service is not available right now (with a "Try
 * again" button), and either way it keeps retrying with the usual back-off,
 * instead of waiting on a request that may never end.
 */

/** A Render free-tier cold start can hold a request for about a minute (the sign-up form waits as long). */
export const REQUEST_TIMEOUT_MS = 90 * 1000;
/** Same back-off as the map (App.jsx): quick retries at first, then once a minute. */
export const RETRY_DELAYS_MS = Object.freeze([2000, 5000, 15000, 30000, 60000]);
/** An awake backend answers in well under a second; after this, say it is waking up. */
export const WAKING_AFTER_MS = 4000;
/** Failed attempts in a row before "waking up" becomes "not available right now" (retries go on). */
export const UNAVAILABLE_AFTER = 4;
/** The API caches the status for 5 minutes; the hourly job rewrites it once an hour. */
export const POLL_MS = 5 * 60 * 1000;

/** The wait before the next try, after `failures` failed attempts in a row (1 or more). */
export function retryDelay(failures) {
  const i = Math.min(Math.max(1, Math.floor(failures) || 1), RETRY_DELAYS_MS.length) - 1;
  return RETRY_DELAYS_MS[i];
}

function namedError(name, message) {
  const e = new Error(message);
  e.name = name;
  return e;
}

/**
 * GET `url` and read its JSON body, giving up after `timeoutMs` (reading the
 * body included). Resolves to {status, ok, data}: `data` is the parsed JSON of
 * a 2xx answer, and null for a body that is not JSON or for any other status.
 * Rejects with an error named "TimeoutError" when the time ran out and
 * "AbortError" when the caller's `signal` aborted (the request itself is
 * aborted in both cases), or with fetch's own error when there was no answer.
 * The time limit holds even if `fetchImpl` ignores the abort signal.
 */
export function fetchJson(url, { signal, timeoutMs = REQUEST_TIMEOUT_MS, fetchImpl } = {}) {
  const ctrl = new AbortController();
  let stopReason = null; // "timeout" or "abort", once the request is cut short
  let timer = null;
  let onAbort = null;
  // Settles only if the request is cut short; then it wins the race below.
  const cutShort = new Promise((_, reject) => {
    const stop = (reason) => {
      if (stopReason) return;
      stopReason = reason;
      reject(reason === "timeout"
        ? namedError("TimeoutError", `no answer within ${timeoutMs} ms`)
        : namedError("AbortError", "the request was cancelled"));
      ctrl.abort();
    };
    timer = setTimeout(() => stop("timeout"), timeoutMs);
    onAbort = () => stop("abort");
    if (signal?.aborted) onAbort();
    else signal?.addEventListener("abort", onAbort);
  });
  const request = (async () => {
    const init = { signal: ctrl.signal };
    const res = await (fetchImpl ? fetchImpl(url, init) : fetch(url, init));
    let data = null;
    if (res.ok) {
      try {
        data = await res.json();
      } catch (_) {
        data = null; // not JSON; the caller decides what that means
      }
    }
    return { status: res.status, ok: res.ok, data };
  })();
  return Promise.race([request, cutShort]).finally(() => {
    clearTimeout(timer);
    signal?.removeEventListener("abort", onAbort);
  });
}

/**
 * Loads one replay file, retrying with back-off while the backend wakes up.
 * Reports {phase, replay} through onState: "loading" at once, "waking" when
 * there is no answer after WAKING_AFTER_MS or after a failure, "unavailable"
 * after a request that ran out of time or UNAVAILABLE_AFTER failures in a row
 * (retries go on, and a later answer still shows the replay), "not_found" for
 * a 404 or a file that `normalize` cannot use, and "ready" with the replay.
 * Returns a function that stops everything: no more requests or reports.
 */
export function startReplayLoad({ url, normalize, onState, fetchImpl, timeoutMs = REQUEST_TIMEOUT_MS }) {
  const ctrl = new AbortController();
  let stopped = false;
  let failures = 0;
  let gaveUp = false; // a request ran out of time: keep saying "not available" until an answer
  let phase = null;
  let retryTimer = null;
  let wakeTimer = null;

  const report = (next, replay = null) => {
    if (next === phase && replay == null) return; // nothing new to show
    phase = next;
    onState({ phase: next, replay });
  };
  const finish = (next, replay = null) => {
    clearTimeout(wakeTimer);
    report(next, replay);
  };

  const attempt = async () => {
    let res = null;
    let timedOut = false;
    try {
      res = await fetchJson(url, { signal: ctrl.signal, timeoutMs, fetchImpl });
    } catch (e) {
      timedOut = e?.name === "TimeoutError";
    }
    if (stopped) return;
    if (res?.status === 404) {
      finish("not_found");
      return;
    }
    if (res?.ok) {
      let replay = null;
      try {
        replay = normalize(res.data);
      } catch (_) {
        replay = null;
      }
      if (replay) finish("ready", replay);
      else finish("not_found");
      return;
    }
    failures += 1;
    if (timedOut) gaveUp = true;
    clearTimeout(wakeTimer);
    report(gaveUp || failures >= UNAVAILABLE_AFTER ? "unavailable" : "waking");
    retryTimer = setTimeout(attempt, retryDelay(failures));
  };

  report("loading");
  wakeTimer = setTimeout(() => {
    if (!stopped && phase === "loading") report("waking");
  }, WAKING_AFTER_MS);
  attempt();

  return () => {
    stopped = true;
    ctrl.abort();
    clearTimeout(retryTimer);
    clearTimeout(wakeTimer);
  };
}

/**
 * Polls the status: again POLL_MS after each answer, and with back-off after
 * a failure (no answer, a request that ran out of time, an HTTP error, or a
 * body that `normalize` rejects). `memory` ({status, statusAt}) keeps the last
 * good status across mounts of the tab. Reports through onStatus(status) and
 * onPhase(phase), only when the phase changes:
 *   "loading"     at first, when there is no status yet;
 *   "waking"      no answer after WAKING_AFTER_MS, or a failure;
 *   "unavailable" a request ran out of time, or UNAVAILABLE_AFTER failures in
 *                 a row (retries go on), or a 404: this backend has no alerts
 *                 service, so no more requests;
 *   "ready"       a status arrived.
 * Once a status has been shown, failures keep it on screen and leave the
 * phase alone (statusView decides when it is too old to show as current).
 * Hidden pages do not poll: pause() stops the timer and resume() starts again.
 */
export function createStatusPoller({
  url,
  memory,
  normalize,
  onStatus,
  onPhase,
  isHidden = () => false,
  fetchImpl,
  timeoutMs = REQUEST_TIMEOUT_MS,
  now = () => Date.now(),
}) {
  let phase = memory.status ? "ready" : "loading";
  let timer = null;
  let wakeTimer = null;
  let ctrl = null; // the request in flight, if any
  let failures = 0;
  let gaveUp = false;
  let stopped = false;

  const setPhase = (next) => {
    if (next === phase) return;
    phase = next;
    onPhase(next);
  };

  const schedule = (ms) => {
    clearTimeout(timer);
    timer = null;
    if (!stopped && !isHidden()) timer = setTimeout(load, ms);
  };

  async function load() {
    if (stopped) return;
    clearTimeout(timer);
    timer = null;
    ctrl?.abort();
    const mine = new AbortController();
    ctrl = mine;
    let res = null;
    let timedOut = false;
    try {
      res = await fetchJson(url, { signal: mine.signal, timeoutMs, fetchImpl });
    } catch (e) {
      timedOut = e?.name === "TimeoutError";
    }
    // Unmounted, or a newer request took over: this one has nothing to say.
    if (stopped || ctrl !== mine) return;
    ctrl = null;
    if (res?.status === 404) {
      // This backend has no alerts service: stop asking.
      clearTimeout(wakeTimer);
      if (!memory.status) setPhase("unavailable");
      return;
    }
    let data = null;
    if (res?.ok) {
      try {
        data = normalize(res.data);
      } catch (_) {
        data = null;
      }
    }
    if (data) {
      memory.status = data;
      memory.statusAt = now();
      failures = 0;
      gaveUp = false;
      clearTimeout(wakeTimer);
      onStatus(data);
      setPhase("ready");
      schedule(POLL_MS);
      return;
    }
    failures += 1;
    if (timedOut) gaveUp = true;
    if (!memory.status) {
      clearTimeout(wakeTimer);
      setPhase(gaveUp || failures >= UNAVAILABLE_AFTER ? "unavailable" : "waking");
    }
    schedule(retryDelay(failures));
  }

  const startWakeTimer = () => {
    clearTimeout(wakeTimer);
    wakeTimer = setTimeout(() => {
      if (!stopped && phase === "loading") setPhase("waking");
    }, WAKING_AFTER_MS);
  };

  /** Asks now if the last status is due (or missing), else when it is; a request in flight is left alone. */
  const resume = () => {
    if (stopped || ctrl) return;
    clearTimeout(timer);
    timer = null;
    const age = now() - memory.statusAt;
    if (!memory.status || !(age < POLL_MS)) load();
    else schedule(POLL_MS - Math.max(0, age));
  };

  return {
    start() {
      if (!memory.status) startWakeTimer();
      resume();
    },
    resume,
    pause() {
      clearTimeout(timer);
      timer = null;
    },
    /** The "Try again" button: forget the failures and ask at once. */
    retry() {
      if (stopped) return;
      failures = 0;
      gaveUp = false;
      setPhase("loading");
      startWakeTimer();
      load();
    },
    stop() {
      stopped = true;
      clearTimeout(timer);
      clearTimeout(wakeTimer);
      ctrl?.abort();
      ctrl = null;
    },
  };
}

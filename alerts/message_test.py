"""The message test for the report (spec Phase 3): generate messages with
Claude from real test-period cases and run every check on each one.

    python -m alerts.message_test [--cases alerts/eval/message_cases.json] [--n 200] [--seed 42]

The cases file is the one `python -m alerts.evaluate` writes: an object whose
"cases" list holds
    {"zip", "place", "place_es", "level", "kind", "prob" (float or null),
     "nowcast_recent" (list, newest last), "since_local" (ISO local time or null),
     "source": {...}}
built from real test-period alerts (a bare JSON list of cases also works). The test picks n of them, a balanced mix
of kinds and levels (round-robin over the (kind, level) groups, shuffled with
the seed, so the same seed picks the same cases; with fewer cases than n,
cases are used again in a fresh order). Each case is one real API call,
exactly as the hourly job makes it (`messages.generate`).

Outputs, all in alerts/eval/:
  message_test.json              n, passed, failed, pass_rate, reasons (messages per
                                 reason code), api_errors, model_written (the messages
                                 the model actually wrote: every request except API
                                 errors and requests not sent for want of a key),
                                 model_written_passed, by_kind, by_level, model,
                                 run_at_utc, ...
  message_test_log.jsonl         every attempt (the alert_messages row plus the case source)
  message_failure_example.json   one real failure (raw and filled) and the template that
                                 replaced it (raw and filled), for the video: the first
                                 failure whose reply was a JSON object (so its text can be
                                 shown filled), else the first real failure; written only
                                 when the run has a failure

Without ANTHROPIC_API_KEY it prints a message and exits with code 2. When no request gets a
reply (a wrong key, no credit, an outage), it still writes the files but exits with code 1.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import config as C
from . import messages as M
from . import templates

DEFAULT_CASES = C.EVAL / "message_cases.json"
SUMMARY_NAME = "message_test.json"
LOG_NAME = "message_test_log.jsonl"
FAILURE_NAME = "message_failure_example.json"

# Reasons about the run itself (no key, an API error, a call a CallGuard skipped
# or a missing readability dictionary), not about what Claude wrote.
NOT_CONTENT = ("api_error", "api_skipped", "no_api_key", "fk_unavailable")
# Outcomes where the model wrote nothing: the request failed, or was never sent.
# (The test makes its calls without a CallGuard, so api_skipped does not occur
# here; it is listed so the counts stay right if one is ever used.)
NOT_WRITTEN = ("api_error", "api_skipped", "no_api_key")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def reason_code(reason: str) -> str:
    """'too_long:es:52' -> 'too_long'."""
    return reason.split(":", 1)[0]


def model_wrote(result: dict) -> bool:
    """True when the model was asked and replied, so the checks judged its
    text; False after an API error or when no request was sent (no key)."""
    return not any(reason_code(x) in NOT_WRITTEN for x in result["reasons"])


# ── Cases ────────────────────────────────────────────────────────────────────
def case_problem(case: Any) -> Optional[str]:
    """Why a case cannot be used, or None if it is fine."""
    if not isinstance(case, dict):
        return "not an object"
    for key in ("zip", "place", "place_es"):
        if not isinstance(case.get(key), str) or not case[key].strip():
            return f"missing {key}"
    kind, level = case.get("kind"), case.get("level")
    if kind not in M.KINDS:
        return f"unknown kind {kind!r}"
    if level not in M.LEVELS_IN or (level == "improving" and kind != "improving"):
        return f"level {level!r} does not fit kind {kind!r}"
    recent = case.get("nowcast_recent", [])
    if recent is not None and not isinstance(recent, list):
        return "nowcast_recent is not a list"
    try:
        M.values_for(kind, case.get("prob"), case.get("since_local"))
    except (ValueError, TypeError) as exc:
        return str(exc)
    return None


def load_cases(path: Path) -> tuple[list[dict], list[str]]:
    """The usable cases in the file, and a note for each one left out.
    The file is the object `python -m alerts.evaluate` writes (the cases under
    "cases", next to counts and a note) or a bare JSON list of cases."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("cases")
    if not isinstance(data, list):
        raise ValueError('the cases file must hold a JSON list of cases or an object with a "cases" list')
    usable, notes = [], []
    for i, case in enumerate(data):
        problem = case_problem(case)
        if problem:
            notes.append(f"case {i}: {problem}")
        else:
            usable.append(case)
    return usable, notes


def pick_cases(cases: list[dict], n: int, seed: int = C.SEED) -> list[dict]:
    """n cases, a balanced mix of (kind, level) groups: each group is shuffled
    with the seed, then the groups take turns. When every group is used up
    before n, the groups are reshuffled and the cases are used again."""
    if n <= 0 or not cases:
        return []
    rng = random.Random(seed)
    groups: dict[tuple, list[dict]] = {}
    for case in cases:
        groups.setdefault((case["kind"], case["level"]), []).append(case)
    keys = sorted(groups)

    def shuffled() -> dict[tuple, list[dict]]:
        return {k: rng.sample(groups[k], len(groups[k])) for k in keys}

    queues = shuffled()
    picked: list[dict] = []
    while len(picked) < n:
        took = False
        for k in keys:
            if len(picked) >= n:
                break
            if queues[k]:
                picked.append(queues[k].pop(0))
                took = True
        if not took:
            queues = shuffled()
    return picked


# ── Running ──────────────────────────────────────────────────────────────────
def _rate(passed: int, n: int) -> Optional[float]:
    return round(passed / n, 4) if n else None


def _group_counts(items: list[tuple[str, bool]]) -> dict:
    out: dict[str, dict] = {}
    for key, ok in items:
        g = out.setdefault(key, {"n": 0, "passed": 0, "failed": 0})
        g["n"] += 1
        g["passed" if ok else "failed"] += 1
    for g in out.values():
        g["pass_rate"] = _rate(g["passed"], g["n"])
    return dict(sorted(out.items()))


def summarize(records: list[dict], *, seed: int, cases_file: Optional[str],
              cases_available: int, run_at_utc: str) -> dict:
    """The numbers for REPORT_NUMBERS.md from the per-message records.

    n, passed, pass_rate, by_kind and by_level count every request (an API
    error counts as a failure there). model_written counts only the messages
    the model actually wrote (every request except api_error and no_api_key
    outcomes), and model_written_passed is how many of those passed every
    check: the report's pass count."""
    n = len(records)
    passed = sum(1 for r in records if r["result"]["passed"])
    written = [r for r in records if model_wrote(r["result"])]
    written_passed = sum(1 for r in written if r["result"]["passed"])
    codes: Counter = Counter()
    details: Counter = Counter()
    for r in records:
        reasons = r["result"]["reasons"]
        codes.update(list(dict.fromkeys(reason_code(x) for x in reasons)))   # each code once per message
        details.update(reasons)
    served = sorted({r["result"]["model"] for r in records if r["result"].get("model")})
    unique = len({json.dumps(r["case"], sort_keys=True, ensure_ascii=False) for r in records})
    return {
        "n": n,
        "passed": passed,
        "failed": n - passed,
        "pass_rate": _rate(passed, n),
        "reasons": dict(codes.most_common()),
        "reason_details": dict(details.most_common()),
        "by_kind": _group_counts([(r["case"]["kind"], r["result"]["passed"]) for r in records]),
        "by_level": _group_counts([(r["case"]["level"], r["result"]["passed"]) for r in records]),
        "used": dict(Counter(r["result"]["used"] for r in records)),
        "api_errors": sum(1 for r in records
                          if any(reason_code(x) == "api_error" for x in r["result"]["reasons"])),
        "no_api_key": sum(1 for r in records
                          if any(reason_code(x) == "no_api_key" for x in r["result"]["reasons"])),
        "model_written": len(written),
        "model_written_passed": written_passed,
        "model_written_pass_rate": _rate(written_passed, len(written)),
        "model": C.llm_model(),
        "models_served": served,
        "run_at_utc": run_at_utc,
        "seed": seed,
        "cases_file": cases_file,
        "cases_available": cases_available,
        "unique_cases": unique,
        "sampling": "balanced round-robin over (kind, level) groups, each shuffled with the seed",
        "checks": [
            "valid JSON with non-empty en and es",
            "no digits and no numbers or times in words; only {place} {chance} {hours} {since_time}; {place} "
            "in both; {chance} in both for forecasts; no repeated unit or label next to a placeholder; "
            "{hours} never used as a time of day; in Spanish no article right before {place}; no dash of any "
            "kind (em, en, minus, box-drawing, a double hyphen or a hyphen with spaces around it); no "
            f"markdown or HTML characters ({' '.join(M.MARKUP_CHARS)})",
            f"{M.MAX_WORDS} words or fewer per language after filling",
            f"English Flesch-Kincaid grade {M.FK_MAX:g} or lower (textstat) after filling",
            "no banned words (medical, alarming, blaming) in either language",
            "the right level: each language names the alert's color and no higher level, and an improving "
            "note does not say the air is getting worse",
            "the right language: Spanish that is not a copy of the English, has no English words and uses "
            "usted; English with no Spanish words",
        ],
    }


def is_real_failure(result: dict) -> bool:
    """A message Claude wrote that failed at least one check about its text."""
    return (not result["passed"]) and result.get("raw") is not None and any(
        reason_code(x) not in NOT_CONTENT for x in result["reasons"])


def failure_example(case: dict, result: dict, row: Optional[dict], values: dict,
                    run_at_utc: str) -> dict:
    """One failed message and the template that replaced it, raw and filled."""
    vals = {"en": {**values["en"], "place": case["place"]},
            "es": {**values["es"], "place": case["place_es"]}}
    _, _, parsed = M.check(result["raw"], case["kind"], vals)
    ai_filled = None
    if parsed:
        ai_filled = {lang: (M.fill_known(parsed[lang], vals[lang]) if parsed.get(lang) else None)
                     for lang in templates.LANGS}
    level = case["level"] if case["level"] in templates.LEVELS else "orange"
    return {
        "run_at_utc": run_at_utc,
        "model": result["model"],
        "case": {k: case.get(k) for k in ("zip", "place", "place_es", "level", "kind", "prob",
                                          "nowcast_recent", "since_local", "source")},
        "inputs_sent": (row or {}).get("inputs"),
        "raw_output": result["raw"],
        "reasons": result["reasons"],
        "ai_text": parsed,
        "ai_text_filled": ai_filled,
        "template": templates.fallback(case["kind"], level),
        "template_filled": {"en": result["en"], "es": result["es"]},
        "what_happened": ("Claude's text failed the checks listed in reasons, so the alert used "
                          "the fixed template instead (template_filled is what the email says)."),
    }


def _write_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(cases: list[dict], client: Any, *, n: int = 200, seed: int = C.SEED,
        out_dir: Path = C.EVAL, cases_file: Optional[str] = None, quiet: bool = False) -> dict:
    """Generate n messages with `client`, write the three output files and
    return the summary."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    run_at = _utc_now()
    picked = pick_cases(cases, n, seed)
    records: list[dict] = []
    example = None
    with open(out_dir / LOG_NAME, "w", encoding="utf-8") as log_file:
        for i, case in enumerate(picked):
            kind, level = case["kind"], case["level"]
            trend = M.trend_phrase(kind, level, case.get("nowcast_recent") or [], case.get("prob"))
            values = M.values_for(kind, case.get("prob"), case.get("since_local"))
            rows: list[dict] = []
            result = M.generate(case["place"], case["place_es"], level, kind, trend, values,
                                client=client, log=rows.append, zip_code=case["zip"])
            for row in rows:
                line = {"i": i, "created_at": _utc_now(), **row, "source": case.get("source")}
                log_file.write(json.dumps(line, ensure_ascii=False) + "\n")
            records.append({"case": case, "result": result})
            # Keep the first failure whose reply parsed (its text can be shown raw and
            # filled); until one comes, the first real failure of any kind.
            if is_real_failure(result) and (example is None or example["ai_text"] is None):
                candidate = failure_example(case, result, rows[0] if rows else None, values, run_at)
                if example is None or candidate["ai_text"] is not None:
                    example = candidate
            if not quiet and (i + 1) % 20 == 0:
                done = sum(1 for r in records if r["result"]["passed"])
                print(f"  {i + 1}/{len(picked)} messages, {done} passed every check")

    summary = summarize(records, seed=seed, cases_file=cases_file, cases_available=len(cases),
                        run_at_utc=run_at)
    _write_json(out_dir / SUMMARY_NAME, summary)
    if example is not None:
        _write_json(out_dir / FAILURE_NAME, example)
    elif not quiet:
        print(f"No real failure in this run, so {FAILURE_NAME} was not written.")
    return summary


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m alerts.message_test",
        description="Generate alert messages with Claude from real test-period cases and run every check.")
    ap.add_argument("--cases", default=str(DEFAULT_CASES),
                    help="cases file written by python -m alerts.evaluate (default: %(default)s)")
    ap.add_argument("--n", type=int, default=200, help="messages to generate (default: %(default)s)")
    ap.add_argument("--seed", type=int, default=C.SEED, help="seed for picking cases (default: %(default)s)")
    args = ap.parse_args(argv)

    if not C.env("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set, so the message test cannot call Claude. "
              "Set it in the environment and run again. Nothing was written.", file=sys.stderr)
        return 2
    if args.n < 1:
        print("--n must be 1 or more.", file=sys.stderr)
        return 2
    cases_path = Path(args.cases)
    if not cases_path.is_file():
        print(f"No cases file at {cases_path}. Build it from the test-period alerts first.", file=sys.stderr)
        return 2
    try:
        cases, notes = load_cases(cases_path)
    except (ValueError, OSError) as exc:
        print(f"Could not read {cases_path}: {exc}", file=sys.stderr)
        return 2
    for note in notes:
        print(f"Skipping {note}", file=sys.stderr)
    if not cases:
        print("The cases file has no usable cases.", file=sys.stderr)
        return 2
    if not M.ensure_cmudict():
        print("textstat needs the CMU Pronouncing Dictionary for the reading-level check and it could not "
              "be installed. Run: python -m nltk.downloader cmudict", file=sys.stderr)
        return 2

    print(f"Message test: {args.n} messages from {len(cases)} cases with {C.llm_model()} (seed {args.seed})")
    if args.n > len(cases):
        print(f"Note: only {len(cases)} cases, so some cases are used more than once.")
    summary = run(cases, M.make_client(), n=args.n, seed=args.seed, out_dir=C.EVAL,
                  cases_file=str(args.cases))
    if summary["model_written"]:
        print(f"{summary['model_written_passed']} of {summary['model_written']} messages the model wrote passed "
              f"every check (pass rate {summary['model_written_pass_rate']}).")
    else:
        print(f"The model wrote no messages: none of the {summary['n']} requests got a reply, so there is no "
              f"pass count.")
    if summary["api_errors"]:
        print(f"{summary['api_errors']} of {summary['n']} requests failed with an API error, so the model wrote "
              f"nothing for them; they used the template and are not counted above.")
    if summary["reasons"]:
        print("Failure reasons (messages per reason): "
              + ", ".join(f"{k} {v}" for k, v in summary["reasons"].items()))
    print(f"Wrote {C.EVAL / SUMMARY_NAME} and {C.EVAL / LOG_NAME}")
    # Exit 1 when no request got a reply (a wrong key, no credit, an outage): the files are
    # written, but the run measured nothing about the model.
    return 0 if summary["model_written"] else 1


if __name__ == "__main__":
    sys.exit(main())

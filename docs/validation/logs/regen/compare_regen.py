"""Compare the results regen.sh wrote with the versions committed before it ran.

    python docs/validation/logs/regen/compare_regen.py [--before COMMIT] [--out FILE]

COMMIT defaults to the commit regen.sh started at (the first line of
queue.log). Every leaf of each results file in docs/validation/results/ is
compared, apart from provenance and timing keys; numbers must agree to 1e-12
relative. Writes, per file: leaves compared, every leaf that differs (path,
before, after), and the keys found only before or only after.
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
RESULTS = "docs/validation/results"
PROVENANCE = {"meta", "made_at", "carried_over", "written_by", "git_commit_at_run",
              "uncommitted_source_files_at_run", "harness_source_sha256"}


def leaves(x, path=""):
    if isinstance(x, dict):
        for k, v in x.items():
            if k in PROVENANCE or "seconds" in k:
                continue
            yield from leaves(v, path + "/" + str(k))
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from leaves(v, path + "/" + str(i))
    else:
        yield path.lstrip("/"), x


def same(a, b):
    num = (int, float)
    if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, num) or not isinstance(b, num):
        return a == b
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
        return True
    return abs(a - b) <= 1e-12 * max(1.0, abs(a), abs(b))


def git(*args):
    return subprocess.run(["git", "-C", ROOT] + list(args), capture_output=True, text=True, check=True).stdout


def start_commit():
    with open(os.path.join(HERE, "queue.log")) as f:
        m = re.search(r"regen start at ([0-9a-f]{40})", f.readline())
    if not m:
        sys.exit("queue.log does not name the commit the re-run started at; pass --before")
    return m.group(1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--before")
    ap.add_argument("--out", default=os.path.join(HERE, "compare_before_after.json"))
    a = ap.parse_args(argv)
    before = a.before or start_commit()
    old_names = {os.path.basename(p) for p in git("ls-tree", "--name-only", before, RESULTS + "/").split()
                 if p.endswith(".json")}
    new_names = {f for f in os.listdir(os.path.join(ROOT, RESULTS)) if f.endswith(".json")}
    files, unchanged_bytes = {}, []
    for name in sorted(old_names & new_names):
        old_text = git("show", "%s:%s/%s" % (before, RESULTS, name))
        with open(os.path.join(ROOT, RESULTS, name)) as f:
            new_text = f.read()
        if old_text == new_text:
            unchanged_bytes.append(name)
            continue
        lo, ln = dict(leaves(json.loads(old_text))), dict(leaves(json.loads(new_text)))
        diff = [{"path": p, "before": lo[p], "after": ln[p]} for p in lo if p in ln and not same(lo[p], ln[p])]
        absd = [abs(d["after"] - d["before"]) for d in diff
                if all(isinstance(d[k], (int, float)) and not isinstance(d[k], bool) for k in ("before", "after"))]
        files[name] = {"leaves_compared": sum(1 for p in lo if p in ln), "leaves_differing": len(diff),
                       "largest_numeric_difference": max(absd) if absd else 0.0,
                       "only_before": sorted(p for p in lo if p not in ln),
                       "only_after": sorted(p for p in ln if p not in lo), "differences": diff}
    out = {"written_by": "python docs/validation/logs/regen/compare_regen.py",
           "before_commit": before, "after": "working tree at %s" % git("rev-parse", "HEAD").strip(),
           "rule": "provenance and timing keys skipped; numbers equal to 1e-12 relative",
           "files": files, "byte_identical": unchanged_bytes,
           "only_before": sorted(old_names - new_names), "only_after": sorted(new_names - old_names)}
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
        f.write("\n")
    for name, r in files.items():
        print("%-46s compared %6d  differ %5d  largest %-10.3g only-before %3d  only-after %3d"
              % (name, r["leaves_compared"], r["leaves_differing"], r["largest_numeric_difference"],
                 len(r["only_before"]), len(r["only_after"])))
    print("byte-identical:", " ".join(unchanged_bytes) or "none")
    print("only before:", " ".join(out["only_before"]) or "none", "| only after:", " ".join(out["only_after"]) or "none")


if __name__ == "__main__":
    main()

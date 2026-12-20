"""Where a results file came from: the code that wrote it and the state of the
repository at that moment. A results file written from uncommitted code says so."""
from __future__ import annotations

import glob
import hashlib
import os
import subprocess

from . import config as C

WATCHED = ("pipeline", "tests")


def source_sha256() -> str:
    """One hash over every source file of the harness package."""
    h = hashlib.sha256()
    for p in sorted(glob.glob(os.path.join(C.PIPE, "validation", "*.py"))):
        h.update(os.path.basename(p).encode())
        with open(p, "rb") as f:
            h.update(f.read())
    return h.hexdigest()[:16]


def _git(*args) -> str:
    try:
        return subprocess.run(["git", *args], cwd=C.ROOT, capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return ""


def stamp() -> dict:
    changed = [ln[3:] for ln in _git("status", "--porcelain", "--untracked-files=all", "--", *WATCHED).splitlines()
               if ln[3:].endswith(".py")]
    return {"git_commit_at_run": _git("rev-parse", "HEAD").strip(),
            "uncommitted_source_files_at_run": len(changed),
            "harness_source_sha256": source_sha256()}

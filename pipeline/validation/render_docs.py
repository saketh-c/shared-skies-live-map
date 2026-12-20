"""Fill the validation documents from the results files, so that no number in
them is typed by hand.

A template is Markdown with placeholders:

    {{v4_main.json:protocols/block_b50/methods/rf80/r2|.3f}}

    file    a JSON file under docs/validation/results/ (or a path from the repo
            root that starts with pipeline/ or docs/ or models/)
    path    keys separated by "/"; a number indexes a list
    format  a Python format ("." "3f", "+.3f", ",d"), or one of
              pct0 pct1    a share times 100, with the % sign
              ci.3f        a [low, high] pair as "low to high"
              ci+.3f       the same with signs
              cipct0       a [low, high] pair of shares as "47% to 82%"
              int          rounded, with thousands separators
            default: the value as text

Templates live in docs/validation/templates/ and name their output on the first
line:  <!-- output: docs/validation/REPORT.md -->
A second header line may list the plain numbers a template is allowed to
contain:  <!-- literals: 2024 2025 1,000 -->  (a note for whoever edits the
template goes in <!-- template: ... -->, which is not rendered). Any other number must be a
placeholder: every run of digits counts (signs, decimals, numbers glued to a
unit such as 0.83ug), except digits inside a word or name (v4, rf80, D3,
PM2.5), inside a `code span` or a link target, a commit hash, and the number
of an ordered-list item. A template may also
fill a marked block inside an existing file (README.md):
<!-- output: README.md block: validation -->  replaces the text between
<!-- validation:start --> and <!-- validation:end -->.

    python -m pipeline.validation.render_docs            # write every document
    python -m pipeline.validation.render_docs --check    # fail if a committed document is stale
    python -m pipeline.validation.render_docs --text "D3: {{...}}"   # fill one string (commit messages),
                                                                       # under the same rule on numbers
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

from . import config as C

TEMPLATES = os.path.join(C.ROOT, "docs", "validation", "templates")
SOURCES = os.path.join(C.ROOT, "docs", "validation", "sources")
PLACEHOLDER = re.compile(r"\{\{\s*([^{}|:]+?)\s*:\s*([^{}|]+?)\s*(?:\|\s*([^{}]+?)\s*)?\}\}")
HEADER_OUT = re.compile(r"<!--\s*output:\s*(\S+)(?:\s+block:\s*(\S+))?\s*-->")
HEADER_LIT = re.compile(r"<!--\s*literals:\s*(.*?)\s*-->")
TEMPLATE_NOTE = re.compile(r"<!--\s*template:.*?-->\n?", re.S)   # a note for template editors, not rendered
NUMBER = re.compile(r"(?<![\w.#])(-?\d+(?:,\d{3})*(?:\.\d+)?)")
COMMIT_HASH = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b")
LIST_ITEM = re.compile(r"^(\s*#*\s*)\d+[.)]\s", re.M)
ALWAYS_ALLOWED = {"2.5"}            # as in PM2.5
EM_DASH = "\u2014"
_cache: dict = {}


class RenderError(Exception):
    pass


def _load(name):
    if name not in _cache:
        p = os.path.join(C.ROOT, name) if name.split("/")[0] in ("pipeline", "docs", "models") \
            else os.path.join(C.RESULTS, name)
        if not os.path.exists(p):
            raise RenderError("no such results file: %s" % name)
        with open(p) as f:
            _cache[name] = json.load(f)
    return _cache[name]


def lookup(name, path):
    v = _load(name)
    for key in path.split("/"):
        if isinstance(v, list):
            try:
                v = v[int(key)]
            except (ValueError, IndexError):
                raise RenderError("%s: no list item %r in %s" % (name, key, path))
        elif isinstance(v, dict) and key in v:
            v = v[key]
        else:
            raise RenderError("%s: no key %r in %s" % (name, key, path))
    return v


def fmt(v, spec):
    if spec is None:
        if isinstance(v, (dict, list)):
            raise RenderError("a placeholder must name one value, not a %s" % type(v).__name__)
        return str(v)
    if spec.startswith("pct"):
        return "%.*f%%" % (int(spec[3:] or 0), 100.0 * float(v))
    if spec.startswith("cipct"):
        lo, hi = v
        return "%s to %s" % (fmt(lo, spec[2:]), fmt(hi, spec[2:]))
    if spec.startswith("ci"):
        lo, hi = v
        return "%s to %s" % (format(float(lo), spec[2:]), format(float(hi), spec[2:]))
    if spec == "int":
        return format(int(round(float(v))), ",d")
    if v is None:
        raise RenderError("value is null")
    return format(v, spec)


def fill(text, used=None):
    def sub(m):
        name, path, spec = m.group(1), m.group(2), m.group(3)
        out = fmt(lookup(name, path), spec)
        if used is not None:
            used.append({"file": name, "path": path, "format": spec, "shown": out})
        return out
    return PLACEHOLDER.sub(sub, text)


def hand_typed_numbers(template_text):
    """Numbers in a template that are neither placeholders nor declared literals."""
    lit = set(ALWAYS_ALLOWED)
    for m in HEADER_LIT.finditer(template_text):
        lit |= set(m.group(1).split())
    body = PLACEHOLDER.sub("", template_text)
    body = HEADER_LIT.sub("", HEADER_OUT.sub("", body))
    body = re.sub(r"`[^`\n]*`", "", body)                 # code spans: file names, commands
    body = re.sub(r"\]\([^)\n]*\)", "]", body)            # link targets
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)     # HTML comments
    body = COMMIT_HASH.sub("", body)
    body = LIST_ITEM.sub(r"\1", body)
    return sorted({n for n in NUMBER.findall(body) if n not in lit and n.lstrip("-") not in lit})


def fill_message(text):
    """Fill one string (a commit message): the same rule as a template, so a
    number in it is a placeholder or a declared literal. A literals line is
    dropped from the output."""
    bad = hand_typed_numbers(text)
    if bad:
        raise RenderError("numbers typed by hand (make them placeholders or declare them as literals): %s" % bad)
    out = fill(TEMPLATE_NOTE.sub("", HEADER_LIT.sub("", text)).lstrip("\n"))
    if EM_DASH in out:
        raise RenderError("contains an em dash")
    return out


def render(template_path):
    """(output path, block name or None, text, placeholders used)."""
    with open(template_path) as f:
        text = f.read()
    m = HEADER_OUT.search(text)
    if not m:
        raise RenderError("%s: the first line must name the output" % template_path)
    bad = hand_typed_numbers(text)
    if bad:
        raise RenderError("%s: numbers typed by hand (make them placeholders or declare them as literals): %s"
                          % (os.path.basename(template_path), bad))
    body = TEMPLATE_NOTE.sub("", HEADER_LIT.sub("", HEADER_OUT.sub("", text, count=1))).lstrip("\n")
    used = []
    try:
        body = fill(body, used)
    except RenderError as e:
        raise RenderError("%s: %s" % (os.path.basename(template_path), e))
    if EM_DASH in body:
        raise RenderError("%s: contains an em dash" % os.path.basename(template_path))
    return os.path.join(C.ROOT, m.group(1)), m.group(2), body, used


def _apply(out_path, block, body):
    """The full text of the output file once this template is applied."""
    if block is None:
        return body
    with open(out_path) as f:
        cur = f.read()
    a, b = "<!-- %s:start -->" % block, "<!-- %s:end -->" % block
    if a not in cur or b not in cur:
        raise RenderError("%s has no %s ... %s block" % (os.path.relpath(out_path, C.ROOT), a, b))
    head, rest = cur.split(a, 1)
    _, tail = rest.split(b, 1)
    return head + a + "\n" + body.rstrip("\n") + "\n" + b + tail


def render_all(check=False, write_sources=True):
    stale, done = [], []
    for tp in sorted(glob.glob(os.path.join(TEMPLATES, "*.md"))):
        out_path, block, body, used = render(tp)
        text = _apply(out_path, block, body)
        cur = open(out_path).read() if os.path.exists(out_path) else None
        if check:
            if cur != text:
                stale.append(os.path.relpath(out_path, C.ROOT))
            continue
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w") as f:
            f.write(text)
        if write_sources:
            os.makedirs(SOURCES, exist_ok=True)
            name = os.path.splitext(os.path.basename(tp))[0] + ".json"
            with open(os.path.join(SOURCES, name), "w") as f:
                json.dump({"document": os.path.relpath(out_path, C.ROOT),
                           "template": os.path.relpath(tp, C.ROOT),
                           "every_number_shown": used}, f, indent=1)
        done.append(os.path.relpath(out_path, C.ROOT))
    return stale if check else done


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m pipeline.validation.render_docs", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--text", help="fill one string and print it")
    ap.add_argument("--file", help="fill one text file and print it (commit messages)")
    a = ap.parse_args(argv)
    try:
        if a.text or a.file:
            out = fill_message(a.text if a.text else open(a.file).read())
            print(out, end="" if out.endswith("\n") else "\n")
            return 0
        res = render_all(check=a.check)
    except RenderError as e:
        print("render_docs:", e, file=sys.stderr)
        return 1
    if a.check:
        if res:
            print("stale documents (run python -m pipeline.validation.render_docs):", ", ".join(res), file=sys.stderr)
            return 1
        print("every document matches its template and the results files")
        return 0
    for p in res:
        print("wrote", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())

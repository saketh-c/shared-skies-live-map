"""The document renderer (pipeline/validation/render_docs.py): numbers in the
validation documents come from results files, never from a keyboard."""
import json
import os

import pytest

from pipeline.validation import config as C, render_docs as R


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "docs" / "validation" / "results").mkdir(parents=True)
    (tmp_path / "docs" / "validation" / "templates").mkdir(parents=True)
    monkeypatch.setattr(C, "ROOT", str(tmp_path))
    monkeypatch.setattr(C, "RESULTS", str(tmp_path / "docs" / "validation" / "results"))
    monkeypatch.setattr(R, "TEMPLATES", str(tmp_path / "docs" / "validation" / "templates"))
    monkeypatch.setattr(R, "SOURCES", str(tmp_path / "docs" / "validation" / "sources"))
    R._cache.clear()
    with open(tmp_path / "docs" / "validation" / "results" / "a.json", "w") as f:
        json.dump({"p": {"block_b50": {"r2": 0.59512, "ci": [0.561, 0.6349], "rows": 256881, "share": 0.3274,
                                       "methods": {"baseline:kriging": {"r2": 0.6231}}}},
                   "list": [{"x": 1}, {"x": 2}], "none": None}, f)
    yield tmp_path
    R._cache.clear()


def _template(repo, name, text):
    p = repo / "docs" / "validation" / "templates" / name
    p.write_text(text)
    return str(p)


def test_placeholders_are_filled_from_the_results_file(repo):
    t = ("R2 {{a.json:p/block_b50/r2|.3f}} ({{a.json:p/block_b50/ci|ci.2f}}) on {{a.json:p/block_b50/rows|,d}} rows, "
         "{{a.json:p/block_b50/share|pct1}} of people, kriging {{ a.json : p/block_b50/methods/baseline:kriging/r2 | .3f }}, "
         "second item {{a.json:list/1/x}}")
    used = []
    assert R.fill(t, used) == ("R2 0.595 (0.56 to 0.63) on 256,881 rows, 32.7% of people, kriging 0.623, second item 2")
    assert [u["shown"] for u in used] == ["0.595", "0.56 to 0.63", "256,881", "32.7%", "0.623", "2"]
    assert R.fill("{{a.json:p/block_b50/ci|cipct0}}") == "56% to 63%"


@pytest.mark.parametrize("bad", ["{{a.json:p/nope/r2|.3f}}", "{{missing.json:p|.3f}}", "{{a.json:list/7/x}}",
                                 "{{a.json:p/block_b50}}", "{{a.json:none|.2f}}"])
def test_a_placeholder_that_cannot_be_filled_is_an_error(repo, bad):
    with pytest.raises(R.RenderError):
        R.fill(bad)


def test_numbers_typed_by_hand_are_refused(repo):
    head = "<!-- output: docs/validation/X.md -->\n<!-- literals: 2024 1,000 50 -->\n"
    ok = head + "PM2.5 in 2024, 1,000 resamples, the 50 km buffer, `pipeline/v4.py --n 300`, R2 {{a.json:p/block_b50/r2|.3f}}.\n"
    out, block, body, used = R.render(_template(repo, "X.md", ok))
    assert body == "PM2.5 in 2024, 1,000 resamples, the 50 km buffer, `pipeline/v4.py --n 300`, R2 0.595.\n"
    assert out.endswith("docs/validation/X.md") and block is None and len(used) == 1
    for sneaky in ("R2 was 0.595 here.", "It used 256,881 rows.", "There were 39101 rows.", "An MAE of 2.08."):
        with pytest.raises(R.RenderError, match="typed by hand"):
            R.render(_template(repo, "Y.md", head + sneaky + "\n"))


def test_em_dashes_are_refused(repo):
    with pytest.raises(R.RenderError, match="em dash"):
        R.render(_template(repo, "Z.md", "<!-- output: docs/validation/Z.md -->\nA \u2014 B\n"))


def test_documents_are_written_checked_and_traceable(repo):
    _template(repo, "X.md", "<!-- output: docs/validation/X.md -->\nR2 {{a.json:p/block_b50/r2|.3f}}\n")
    (repo / "README.md").write_text("top\n<!-- validation:start -->\nold\n<!-- validation:end -->\nbottom\n")
    _template(repo, "README_block.md", "<!-- output: README.md block: validation -->\nkriging {{a.json:p/block_b50/methods/baseline:kriging/r2|.2f}}\n")
    assert R.render_all(check=True) == ["README.md", "docs/validation/X.md"]          # both stale before writing
    assert sorted(R.render_all()) == ["README.md", "docs/validation/X.md"]
    assert (repo / "docs" / "validation" / "X.md").read_text() == "R2 0.595\n"
    assert (repo / "README.md").read_text() == "top\n<!-- validation:start -->\nkriging 0.62\n<!-- validation:end -->\nbottom\n"
    assert R.render_all(check=True) == []
    src = json.load(open(repo / "docs" / "validation" / "sources" / "X.json"))
    assert src["every_number_shown"] == [{"file": "a.json", "path": "p/block_b50/r2", "format": ".3f", "shown": "0.595"}]
    # a results file changes: the committed document is now stale
    R._cache.clear()
    with open(repo / "docs" / "validation" / "results" / "a.json", "w") as f:
        json.dump({"p": {"block_b50": {"r2": 0.61, "methods": {"baseline:kriging": {"r2": 0.6231}}}}}, f)
    assert R.render_all(check=True) == ["docs/validation/X.md"]


def test_the_committed_documents_match_the_results_files():
    """Every validation document in the repo is exactly what its template and
    the results files produce."""
    R._cache.clear()
    assert R.render_all(check=True) == []

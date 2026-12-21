"""End to end on a synthetic panel: table, training, evaluation, replays, message cases, report."""
import json
import shutil

import numpy as np
import pytest

from alerts import config as C


@pytest.fixture()
def out_dirs(tmp_path, monkeypatch):
    for d in ("models", "eval", "replay"):
        (tmp_path / d).mkdir()
    monkeypatch.setattr(C, "REPLAY", tmp_path / "replay")
    monkeypatch.setattr(C, "EVAL", tmp_path / "eval")
    monkeypatch.setattr(C, "MODELS", tmp_path / "models")
    return tmp_path


def test_pipeline_end_to_end(out_dirs, monkeypatch):
    from alerts import dataset as D, evaluate as EV, report as R, train as TR
    from alerts.tests.synthetic import make_panel
    P = make_panel(n_sensors=6, seed=3)
    table = D.build_table(P)
    assert set(table["split"].unique()) == {"train", "validation", "test"}
    held = table.loc[table["held_out"], "sensor_index"].unique()
    assert len(held) == 1                                        # 20% of 6 sensors, rounded
    grid = {"num_leaves": (15,), "learning_rate": (0.05,), "min_child_samples": (20,)}
    out = TR.run(table, models_dir=out_dirs / "models", eval_dir=out_dirs / "eval", grid=grid, level2_events=0)
    assert 0 < out["level1"]["threshold"]["threshold"] < 1
    assert (out_dirs / "models" / "forecast_v1.txt").exists() and (out_dirs / "eval" / "training_curve.png").exists()
    monkeypatch.setattr(EV, "sensor_zips", lambda lat, lon: ["75212", "75212", "75216", "75216", None, "75201"])
    res = EV.run(P, table, EV.load_models(out_dirs / "models"), n_boot=50, do_shap=True, do_fairness=False,
                 eval_dir=out_dirs / "eval")
    ours = res["all_test_sensors"]["ours"]
    assert ours["events"] > 0 and ours["hit_rate"] is not None
    assert res["all_test_sensors"]["current"]["alerts_outside_events"] == 0
    assert len(res["shap"]["top5"]) == 5
    for r in res["replays"]:
        doc = json.loads((out_dirs / "replay" / f"{r['event_id']}.json").read_text())
        assert len(doc["hours"]) == 19 and doc["hours"][12]["offset_h"] == 0
        assert doc["first_alert_offset_h"] <= -1
    cases = json.loads((out_dirs / "eval" / "message_cases.json").read_text())["cases"]
    assert cases and {c["kind"] for c in cases} <= {"forecast", "sensor_first", "improving"}
    (out_dirs / "eval" / "dataset_summary.json").write_text(json.dumps(D.summarise(P, table)))
    shutil.copy(C.ROOT / "eval" / "history_quote.json", out_dirs / "eval")
    text = R.build()
    assert "## Summary" in text and "\u2014" not in text

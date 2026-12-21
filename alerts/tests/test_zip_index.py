"""The ZIP index the hourly job and the Alerts tab both read (spec Phase 2)."""
import json

from alerts import config as C

ZI = json.loads((C.STATIC / "zip_index.json").read_text())


def test_every_zip_has_sensors_or_a_nearest_one_and_the_note_rule_holds():
    assert len(ZI["zips"]) == ZI["counts"]["zips"] > 0
    for z, d in ZI["zips"].items():
        assert len(z) == 5 and z.isdigit()
        assert d["uses_nearest"] == (not d["sensors"])
        assert d["distance_note"] == (d["uses_nearest"] and d["nearest"]["km"] > C.DISTANCE_NOTE_KM)
        for s in d["sensors"] + [d["nearest"]["sensor_index"]]:
            assert str(s) in ZI["sensors"]
        assert d["label"] == ("West Dallas" if z == "75212" else f"ZIP {z}")
        assert "\u2014" not in d["label"] + d["label_es"]


def test_frontend_copy_is_identical():
    front = C.REPO / "frontend" / "src" / "data" / "alerts_zip_index.json"
    assert front.read_bytes() == (C.STATIC / "zip_index.json").read_bytes()

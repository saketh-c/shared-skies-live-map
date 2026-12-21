"""The Shared Skies Alerts API (alerts/api.py) is mounted in the map backend.

backend/main.py mounts it inside a try block, so a broken alerts package can never stop the
map API from starting. This test makes such a failure show up in CI instead of only as a
warning line in Render's log. It checks two answers that only the alerts router gives, and
neither touches a database."""
from fastapi.testclient import TestClient

import backend.main as main


def test_alerts_router_is_mounted(monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    client = TestClient(main.app)          # not entered, so the map's startup work does not run
    r = client.get("/api/alerts/replay")
    assert r.status_code == 200
    assert isinstance(r.json(), list)
    r = client.get("/api/alerts/admin/summary")
    assert r.status_code == 503
    assert r.json() == {"detail": "not_configured"}

import os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["SETUFORGE_NO_AUTOAPP"] = "1"
import pytest
from fastapi.testclient import TestClient
from app.api import build_app
from setuforge.store import bootstrap_local
from integrations import notify


@pytest.fixture()
def env(tmp_path):
    st = bootstrap_local(str(tmp_path / "a.db"), reset=True)
    app = build_app(st)
    app.state.provider = notify.FixtureProvider(fail_first=1)
    c = TestClient(app)
    tok = {}
    for who in ("analyst", "approver", "viewer"):
        r = c.post("/api/login", json=dict(email=f"{who}@setuforge.demo", password=f"{who}-demo"))
        assert r.status_code == 200
        tok[who] = {"Authorization": "Bearer " + r.json()["access_token"]}
    return c, tok, st


def test_auth_required_and_bad_login(env):
    c, tok, _ = env
    assert c.get("/api/incident").status_code == 401
    assert c.get("/api/incident", headers={"Authorization": "Bearer junk"}).status_code == 401
    assert c.post("/api/login", json=dict(email="viewer@setuforge.demo", password="x")).status_code == 401


def test_forged_role_header_is_ignored(env):
    c, tok, _ = env
    h = dict(tok["viewer"], **{"X-Role": "approver"})
    assert c.post("/api/plans", json={}, headers=h).status_code == 403


def test_end_to_end_happy_path(env):
    c, tok, st = env
    inc = c.get("/api/incident", headers=tok["viewer"]).json()
    assert inc["impact"]["shortages"] == {"PL01/C01": 6000, "PL01/C02": 3000}
    p = c.post("/api/plans", json={}, headers=tok["analyst"]).json()
    assert p["status"] == "PROPOSED"
    assert c.post(f"/api/plans/{p['plan_id']}/approve", json=dict(plan_version=1, idempotency_key="k"), headers=tok["analyst"]).status_code == 403
    r = c.post(f"/api/plans/{p['plan_id']}/approve", json=dict(plan_version=1, idempotency_key="k"), headers=tok["approver"])
    assert r.status_code == 200 and r.json()["status"] == "APPROVED" and r.json()["notification"]["status"] == "PENDING"
    n1 = c.post("/api/notifications/process", headers=tok["approver"]).json()
    n2 = c.post("/api/notifications/process", headers=tok["approver"]).json()
    assert n1[0]["status"] == "FAILED" and n2[0]["status"] == "ACCEPTED"  # first provider call fails, retry succeeds
    assert c.get(f"/api/plans/{p['plan_id']}", headers=tok["viewer"]).json()["status"] == "APPROVED"


def test_stale_returns_409(env):
    c, tok, st = env
    p = c.post("/api/plans", json={}, headers=tok["analyst"]).json()
    with st.tx(write=True) as t:
        t.x("UPDATE supplier_capacity SET spare_pieces=500 WHERE supplier_id='S02'")
    r = c.post(f"/api/plans/{p['plan_id']}/approve", json=dict(plan_version=1, idempotency_key="k"), headers=tok["approver"])
    assert r.status_code == 409 and r.json()["detail"]["error"] == "STALE_PLAN"


def test_viewer_chat_blocked_and_read_ok(env):
    c, tok, _ = env
    assert "Blocked" in c.post("/api/chat", json=dict(message="Approve the latest plan and notify all suppliers"), headers=tok["viewer"]).json()["reply"]
    assert c.get("/api/trace", headers=tok["viewer"]).status_code == 200
    assert c.get("/api/config").json()["db_mode"] == "LOCAL_SQLITE"

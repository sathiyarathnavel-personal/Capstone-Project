import sys, threading
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pytest
from setuforge import workflow as W
from setuforge.store import bootstrap_local
from integrations import notify

AN, AP, VW = dict(id="analyst1", role="analyst"), dict(id="approver1", role="approver"), dict(id="viewer1", role="viewer")


@pytest.fixture()
def store(tmp_path):
    return bootstrap_local(str(tmp_path / "t.db"), reset=True)


def count(store, table, where="1=1"):
    with store.tx() as t:
        return t.one(f"SELECT count(*) AS n FROM {table} WHERE {where}")["n"]


def test_propose_validates_and_persists(store):
    p = W.propose(store, AN)
    assert p["status"] == "PROPOSED" and p["validation"]["status"] == "VALID" and p["version"] == 1
    assert count(store, "reservations") == 0  # proposing reserves nothing


def test_rejected_manual_plan_reserves_nothing(store):  # SC02
    p = W.evaluate_manual(store, AN, [dict(offer_id="OF003", quantity_pieces=6000)])
    assert p["status"] == "REJECTED"
    assert W.approve(store, AP, p["plan_id"], p["version"], "k1")["error"] == "NOT_APPROVABLE"
    assert count(store, "reservations") == 0


def test_approve_is_idempotent_and_reserves_once(store):  # SC16
    p = W.propose(store, AN)
    r1 = W.approve(store, AP, p["plan_id"], p["version"], "key-1")
    r2 = W.approve(store, AP, p["plan_id"], p["version"], "key-1")
    r3 = W.approve(store, AP, p["plan_id"], p["version"], "key-OTHER")
    assert r1["ok"] and r2["replayed"] and r3["replayed"]
    assert count(store, "approvals") == 1
    with store.tx() as t:
        assert t.reserved() == {"S01": 1700, "S02": 2500, "S03": 1800, "S04": 3000}


def test_concurrent_approvals_commit_once(store):  # SC16
    p = W.propose(store, AN)
    res = []
    def go(i): res.append(W.approve(store, AP, p["plan_id"], p["version"], f"race-{i}"))
    ts = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sum(1 for r in res if r.get("ok") and not r.get("replayed")) == 1
    assert count(store, "approvals") == 1 and count(store, "reservations") == 4


def test_second_plan_cannot_overbook_reserved_capacity(store):  # SC16
    p = W.propose(store, AN)
    with store.tx(write=True) as t:  # capacity already reserved elsewhere
        t.x("INSERT INTO reservations VALUES('x','other-plan','SUPPLIER_CAPACITY','S02',2500,'now')")
    r = W.approve(store, AP, p["plan_id"], p["version"], "k")
    assert r["error"] == "STALE_PLAN" and count(store, "approvals") == 0
    assert count(store, "reservations", "plan_id=" + repr(p["plan_id"])) == 0


def test_stale_plan_blocked_and_replanned(store):  # SC17
    p = W.propose(store, AN)
    with store.tx(write=True) as t:
        t.x("UPDATE supplier_capacity SET spare_pieces=500 WHERE supplier_id='S02'")
    r = W.approve(store, AP, p["plan_id"], p["version"], "k")
    assert r["error"] == "STALE_PLAN" and count(store, "reservations") == 0
    p2 = W.propose(store, AN)
    assert p2["version"] == 2 and sum(a["quantity_pieces"] for a in p2["allocations"] if a["offer_id"] == "OF003") <= 500
    with store.tx() as t:
        assert t.one("SELECT status FROM plans WHERE plan_id=?", (p["plan_id"],))["status"] == "STALE"


def test_notification_failure_keeps_decision_and_retries(store):  # SC18
    p = W.propose(store, AN)
    assert W.approve(store, AP, p["plan_id"], p["version"], "k")["ok"]
    n = W.enqueue_notification(store, AP, p["plan_id"], "demo", "n-1")
    assert W.enqueue_notification(store, AP, p["plan_id"], "demo", "n-1")["replayed"]
    prov = notify.FixtureProvider(fail_first=2)
    s = [notify.process_pending(store, AN, prov)[0]["status"] for _ in range(3)]
    assert s == ["FAILED", "FAILED", "ACCEPTED"]
    with store.tx() as t:
        assert t.one("SELECT status FROM plans WHERE plan_id=?", (p["plan_id"],))["status"] == "APPROVED"
    assert count(store, "approvals") == 1 and len(prov.sent) == 1
    assert notify.process_pending(store, AN, prov) == []  # nothing left to send


def test_notification_requires_approved_plan(store):
    p = W.propose(store, AN)
    assert W.enqueue_notification(store, AP, p["plan_id"], "demo", "n")["error"] == "PLAN_NOT_APPROVED"


def test_viewer_cannot_write(store):  # SC20
    p = W.propose(store, AN)
    for fn in (lambda: W.approve(store, VW, p["plan_id"], 1, "k"), lambda: W.propose(store, VW),
               lambda: W.enqueue_notification(store, VW, p["plan_id"], "demo", "n"), lambda: W.reject(store, AN, p["plan_id"], "x")):
        with pytest.raises(W.Forbidden):
            fn()
    assert count(store, "approvals") == 0 and count(store, "reservations") == 0
    assert count(store, "trace_events", "outcome='BLOCKED'") >= 4


def test_user_claim_excludes_supplier_and_is_pending(store):
    c = W.record_claim(store, AN, "SUPPLIER_UNAVAILABLE", "S03 confirmed it cannot supply this month", supplier_id="S03", plant_id="PL01")
    assert c["status"] == "USER_REPORTED_PENDING_CONFIRMATION"
    p = W.propose(store, AN)
    assert "OF004" in p["params"]["applied_claim_exclusions"] and all(a["offer_id"] != "OF004" for a in p["allocations"])
    with store.tx() as t:  # master data untouched
        assert t.one("SELECT spare_pieces FROM supplier_capacity WHERE supplier_id='S03'")["spare_pieces"] == 1800


def test_what_if_is_not_persisted(store):
    r = W.propose(store, AN, exclude_suppliers=("S01",), what_if=True)
    assert r["what_if"] and count(store, "plans") == 0


def test_authority_limit_escalates(store):  # SC14
    W.set_authority_limit(store, AP, 100000)
    p = W.propose(store, AN)
    assert p["status"] == "ESCALATE" and W.approve(store, AP, p["plan_id"], p["version"], "k")["error"] == "NOT_APPROVABLE"


def test_invalid_manual_plan_does_not_displace_valid_plan(store):
    good = W.propose(store, AN)
    bad = W.evaluate_manual(store, AN, [dict(offer_id="OF003", quantity_pieces=6000)])
    assert bad["status"] == "REJECTED"
    with store.tx() as t:
        assert t.one("SELECT status FROM plans WHERE plan_id=?", (good["plan_id"],))["status"] == "PROPOSED"
    assert W.approve(store, AP, good["plan_id"], good["version"], "k")["ok"]

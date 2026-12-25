"""Run the core workflow against the configured Postgres (Supabase) and report PASS/FAIL.
WARNING: deletes ALL app state (plans, approvals, notifications, claims, chat, trace, usage). Requires --wipe-app-state if any exists."""
import os, sys, threading
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for l in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
    l = l.strip()
    if l and not l.startswith("#") and "=" in l:
        k, v = l.split("=", 1); os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
from setuforge import workflow as W
from setuforge.store import Store
from integrations import notify

st = Store(); assert st.kind == "pg", "DATABASE_URL must be a postgres URL"
AN, AP, VW = dict(id="analyst@verify", role="analyst"), dict(id="approver@verify", role="approver"), dict(id="viewer@verify", role="viewer")
res = []
def check(name, ok, detail=""):
    res.append(ok); print(("PASS " if ok else "FAIL ") + name, detail)
def n(table, where="1=1"):
    with st.tx() as t: return t.one(f"SELECT count(*) AS n FROM {table} WHERE {where}")["n"]
def clean():
    with st.tx(write=True) as t:
        for tb in ("notifications", "approvals", "reservations", "plans", "evidence_claims", "trace_events", "chat_messages", "model_usage", "settings"):
            t.x(f"DELETE FROM {tb}")
        t.x("UPDATE supplier_capacity SET spare_pieces=2500 WHERE supplier_id='S02'")
if (n("plans") or n("model_usage")) and "--wipe-app-state" not in sys.argv:
    sys.exit("Refusing to run: app records exist and this check deletes them. Re-run with --wipe-app-state if that is intended.")
clean()
try:
    check("db reachable, seed loaded", st.ping())
    p = W.propose(st, AN)
    check("propose -> validated plan", p["status"] == "PROPOSED" and p["validation"]["total_cost"] == 4373000.0, f"cost {p['validation']['total_cost']}")
    try: W.approve(st, VW, p["plan_id"], 1, "k"); check("viewer approve blocked", False)
    except W.Forbidden: check("viewer approve blocked", n("approvals") == 0)
    out = []
    ts = [threading.Thread(target=lambda i=i: out.append(W.approve(st, AP, p["plan_id"], 1, "same" if i < 3 else f"o{i}"))) for i in range(6)]
    [t.start() for t in ts]; [t.join() for t in ts]
    check("6 concurrent approvals -> one commit", sum(1 for r in out if r.get("ok") and not r.get("replayed")) == 1 and n("approvals") == 1 and n("reservations") == 4, f"approvals={n('approvals')} reservations={n('reservations')}")
    W.enqueue_notification(st, AP, p["plan_id"], "demo", "n1")
    prov = notify.FixtureProvider(fail_first=1)
    seq = [notify.process_pending(st, AN, prov)[0]["status"] for _ in range(2)]
    check("notification fail then retry (plan stays approved)", seq == ["FAILED", "ACCEPTED"] and n("plans", "status='APPROVED'") == 1, str(seq))
    clean()
    p2 = W.propose(st, AN)
    with st.tx(write=True) as t: t.x("UPDATE supplier_capacity SET spare_pieces=500 WHERE supplier_id='S02'")
    r = W.approve(st, AP, p2["plan_id"], p2["version"], "k2")
    check("stale plan blocked, nothing reserved", r.get("error") == "STALE_PLAN" and n("reservations") == 0)
    c = W.record_claim(st, AN, "SUPPLIER_UNAVAILABLE", "S03 cannot supply", supplier_id="S03", plant_id="PL01")
    check("user claim recorded as pending", c["status"].startswith("USER_REPORTED"))
finally:
    clean()
print("\nALL PASS" if all(res) else "\nSOME FAILED")

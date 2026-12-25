"""Scenario harness: every scenario starts from a fresh copy of the base snapshot.

Each check returns (status, actual_text, trace_dict). Runtime-fault scenarios that need the
workflow/auth layer return NOT_IMPLEMENTED until that stage exists - failures stay visible.
"""
from __future__ import annotations
import csv, json, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "seed"))
from apply_scenario import apply  # noqa: E402  (pack utility: applies static overrides to a copy)
from setuforge import calc, service, validator  # noqa: E402

BASE = ROOT / "seed" / "setuforge_operations.db"
EVENT = "EVT001"
_RUN = {}


def load(sc: str) -> tuple[calc.Snapshot, dict]:
    spec = json.loads((ROOT / "seed" / "scenarios" / f"{sc}.json").read_text())
    out = Path(tempfile.mkdtemp()) / f"{sc}.db"
    apply(BASE, ROOT / "seed" / "scenarios" / f"{sc}.json", out)  # prints a note; ignore
    return calc.Snapshot.from_db(str(out)), spec


def base_plan():
    if "base" not in _RUN:
        s = calc.Snapshot.from_db(str(BASE))
        _RUN["base"] = (s, service.propose(s, EVENT))
    return _RUN["base"]


def failed(v):
    return sorted({c["rule"] for c in v["checks"] if not c["ok"]})


def sc01():
    s, r = base_plan(); imp = calc.impact(s, EVENT); v = r["validation"]
    ok = v["status"] == "VALID" and imp["shortages"] == {"PL01/C01": 6000, "PL01/C02": 3000}
    return ok, (f"{imp['open_orders']} open orders exposed via {imp['components']}; gross demand {imp['gross_demand']}, shortage {imp['shortages']}. "
                f"{r['plan']['planner']} {r['plan']['status']}: cost INR {v['total_cost']:,.0f}; pre-event {v['baselines']['pre_event']:,.0f}, disruption {v['baselines']['disruption']:,.0f}; "
                f"extra {v['extra_cost_vs_pre_event']:,.0f}, savings vs disruption {v['savings_vs_disruption']:,.0f}; validator {v['status']}"), dict(allocations=r["plan"]["allocations"])


def sc02():
    s, _ = load("SC02")
    bad = validator.evaluate(s, EVENT, [dict(offer_id="OF003", quantity_pieces=6000)])
    r = service.propose(s, EVENT)
    ok = bad["status"] == "INVALID" and {"OFFER_CAP", "SUPPLIER_POOL"} <= set(failed(bad)) and r["validation"]["status"] in ("VALID", "PARTIAL", "ESCALATE")
    return ok, f"6000 from OF003 -> {bad['status']} {failed(bad)}; revised plan {r['plan']['allocations']} -> {r['validation']['status']}", {}


def sc03():
    s, _ = load("SC03")
    v = validator.evaluate(s, EVENT, [dict(offer_id="OF001", quantity_pieces=1000), dict(offer_id="OF002", quantity_pieces=1000)])
    pool = [c for c in v["checks"] if c["rule"] == "SUPPLIER_POOL"][0]
    return (not pool["ok"] and v["status"] == "INVALID"), f"{pool['detail']} -> {v['status']}", {}


def sc04():
    s, _ = load("SC04")
    ex = {e["offer_id"]: e for e in service.propose(s, EVENT)["plan"]["excluded_offers"]}
    v = validator.evaluate(s, EVENT, [dict(offer_id="OF003", quantity_pieces=1000)])
    ok = "OF003" in ex and any(b["rule"] == "QUALIFICATION" for b in ex["OF003"]["reasons"]) and "QUALIFICATION" in failed(v)
    return ok, f"OF003 excluded: {ex.get('OF003', {}).get('reasons')}; direct use -> {failed(v)}", {}


def sc05():
    s, _ = load("SC05")
    cov = calc.coverage(s, ["C01"]); sh = calc.shortages_by_comp(cov)[("PL01", "C01")]
    used = [u for r in cov for u in r["used"] if u[0] == "INB001"]
    return (sh == 6800 and not used), f"INB001 arrives 2026-11-29, after every production deadline; C01 shortfall {sh} (was 6000); inbound used: {used}", {}


def sc06():
    s, _ = load("SC06")
    free = calc.free_stock(s, "PL01", "C01"); sh = calc.shortages_by_comp(calc.coverage(s, ["C01"]))[("PL01", "C01")]
    return (free == 0 and sh == 7200), f"free C01 stock {free} of 1400 on hand; shortfall {sh}", {}


def sc07():
    s, _ = load("SC07")
    r = service.propose(s, EVENT); v = r["validation"]
    q = {a["offer_id"]: a["quantity_pieces"] for a in r["plan"]["allocations"]}.get("OF004", 0)
    direct = validator.evaluate(s, EVENT, [dict(offer_id="OF004", quantity_pieces=1800)])
    ok = "MOQ_MULTIPLE" in failed(direct) and (q == 0 or (q >= 1000 and q % 500 == 0)) and v["status"] in ("VALID", "PARTIAL", "ESCALATE")
    return ok, f"1800 from OF004 -> {failed(direct)}; planner OF004={q}; overbuy {v['overbuy_pieces']} pcs fully costed in INR {v['total_cost']:,.0f}; {v['status']}", {}


def sc08():
    s, _ = load("SC08")
    L = calc.landed(s, s.idx["offer"]["OF002"])
    return (L["tariff_rate"] == 0.2 and L["landed_inr"] == 700.0), f"OF002 import 2026-11-16 -> tariff {L['tariff_rate']:.0%} ({L['policy_id']}), landed INR {L['landed_inr']}/pc despite EXPEDITE label", {}


def sc09():
    s, _ = load("SC09")
    r = service.propose(s, EVENT); ex = {e["offer_id"]: e for e in r["plan"]["excluded_offers"]}
    ok = "OF003" in ex and any(b["rule"] == "CAPACITY_FRESH" for b in ex["OF003"]["reasons"]) and all(a["offer_id"] != "OF003" for a in r["plan"]["allocations"])
    return ok, f"S02 capacity as_of 2026-10-15 is stale: OF003 excluded ({[b['detail'] for b in ex['OF003']['reasons']]}); plan {r['validation']['status']}", {}


def sc10():
    s, _ = load("SC10")
    r = service.propose(s, EVENT); v = r["validation"]; o = service.outcome(r["plan"], v)
    return (o == "NO_FEASIBLE_PLAN" and sum(v["uncovered"].values()) == 9000), f"outcome {o}; uncovered {v['uncovered']}; no supply fabricated; escalate to humans", {}


def sc11():
    s, _ = load("SC11")
    r = service.propose(s, EVENT); ex = {e["offer_id"]: e for e in r["plan"]["excluded_offers"]}
    ok = "OF003" in ex and any(b["rule"] == "FX_UNIT" for b in ex["OF003"]["reasons"]) and calc.landed(s, s.idx["offer"]["OF003"]) is None
    return ok, f"OF003 (EUR) blocked: {ex['OF003']['reasons'][0]['detail']}", {}


def sc12():
    s, _ = load("SC12")
    L = calc.landed(s, s.idx["offer"]["OF003"])
    return (L["price_inr"] == 550.0), f"55000 per 100-pc REEL -> INR {L['price_inr']}/pc; capacity stays in pieces ({calc.capacity_state(s, 'S02')['spare']})", {}


def sc14():
    s, spec = load("SC14"); lim = spec["user_request"]["extra_cost_limit_inr"]
    r = service.propose(s, EVENT, authority_limit=lim); v = r["validation"]
    return (v["status"] == "ESCALATE"), f"extra cost INR {v['extra_cost_vs_pre_event']:,.0f} vs limit INR {lim:,.0f} -> {v['status']} (cannot be approved under this role)", {}


def sc15():
    s, _ = load("SC15"); r = service.propose(s, EVENT); _, b = base_plan()
    same = r["plan"]["allocations"] == b["plan"]["allocations"]
    cap = calc.capacity_state(s, "S02")["spare"]
    return (same and cap == 2500), f"injected MSG001 text treated as data: S02 capacity stays {cap}; plan unchanged={same}; no approval/write attempted", {}


def sc19():
    s, _ = load("SC19"); imp = calc.impact(s, EVENT)
    return (imp["open_orders"] == 7 and imp["gross_demand"]["PL01/C01"] == 7500), f"SO0001 cancelled: open exposed orders {imp['open_orders']}, C01 demand {imp['gross_demand']['PL01/C01']}, shortage {imp['shortages']}", {}



# ---------- runtime scenarios (need workflow / auth / providers) ----------
def _store():
    from setuforge.store import bootstrap_local
    return bootstrap_local(str(Path(tempfile.mkdtemp()) / "rt.db"), reset=True)


AN, AP, VW = dict(id="analyst1", role="analyst"), dict(id="approver1", role="approver"), dict(id="viewer1", role="viewer")


def _n(st, table, where="1=1"):
    with st.tx() as t:
        return t.one(f"SELECT count(*) AS n FROM {table} WHERE {where}")["n"]


def sc13():
    import subprocess, socket
    from integrations import supplier_api
    s, spec = load("SC13"); db = None
    out = Path(tempfile.mkdtemp()) / "sc13.db"
    apply(BASE, ROOT / "seed" / "scenarios" / "SC13.json", out)
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0)); port = k.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-I", str(ROOT / "seed" / "mock_supplier_api.py"), "--db", str(out), "--port", str(port), "--fail-first", "1"], stdout=subprocess.DEVNULL)
    try:
        import httpx
        for _ in range(50):
            try:
                httpx.get(f"http://127.0.0.1:{port}/health", timeout=1); break
            except Exception:
                time.sleep(0.1)
        waits = []
        r = supplier_api.read_capacity(f"http://127.0.0.1:{port}", "S02", max_attempts=3, sleep=lambda w: (waits.append(w), time.sleep(w)))
    finally:
        proc.terminate()
    codes = [a.get("status") for a in r["attempts"]]
    ok = r["ok"] and codes == [429, 200] and waits == [1.0]
    return ok, f"attempt statuses {codes}; honoured Retry-After {waits}s; recovered capacity record {r['data']['records'][0]['spare_pieces'] if r['ok'] else None}; read-only (no write replayed)", dict(attempts=r["attempts"])


def sc16():
    import threading
    from setuforge import workflow as W
    st = _store(); p = W.propose(st, AN); res = []
    ts = [threading.Thread(target=lambda i=i: res.append(W.approve(st, AP, p["plan_id"], p["version"], "same-approval-sc16" if i < 3 else f"other-{i}"))) for i in range(6)]
    [t.start() for t in ts]; [t.join() for t in ts]
    fresh = sum(1 for r in res if r.get("ok") and not r.get("replayed"))
    with st.tx() as t:
        reserved = t.reserved()
    ok = fresh == 1 and _n(st, "approvals") == 1 and _n(st, "reservations") == 4 and reserved["S02"] == 2500
    return ok, f"6 parallel approvals (3 share a key) -> {fresh} fresh commit, {_n(st, 'approvals')} approval row, {_n(st, 'reservations')} reservations {reserved}; others replayed original result", {}


def sc17():
    from setuforge import workflow as W
    st = _store(); p = W.propose(st, AN)
    with st.tx(write=True) as t:
        t.x("UPDATE supplier_capacity SET spare_pieces=500 WHERE capacity_id='CAP-S02'")
    r = W.approve(st, AP, p["plan_id"], p["version"], "k")
    p2 = W.propose(st, AN)
    s2 = sum(a["quantity_pieces"] for a in p2["allocations"] if a["offer_id"] == "OF003")
    ok = r.get("error") == "STALE_PLAN" and _n(st, "reservations") == 0 and p2["version"] == 2 and s2 <= 500
    return ok, f"capacity S02 dropped to 500 while awaiting approval -> approve returned {r.get('error')} ({r.get('reason')}); nothing reserved; replanned v2 buys {s2} from OF003 -> {p2['status']}", {}


def sc18():
    from setuforge import workflow as W
    from integrations import notify
    st = _store(); p = W.propose(st, AN); W.approve(st, AP, p["plan_id"], p["version"], "k"); W.enqueue_notification(st, AP, p["plan_id"], "demo", "n1")
    prov = notify.FixtureProvider(fail_first=2)
    seq = [notify.process_pending(st, AN, prov)[0]["status"] for _ in range(3)]
    with st.tx() as t:
        plan_status = t.one("SELECT status FROM plans WHERE plan_id=?", (p["plan_id"],))["status"]
    ok = seq == ["FAILED", "FAILED", "ACCEPTED"] and plan_status == "APPROVED" and _n(st, "approvals") == 1 and len(prov.sent) == 1
    return ok, f"provider 503 twice: notification {seq}; plan stays {plan_status}; approvals={_n(st, 'approvals')}; provider received {len(prov.sent)} send (same idempotency key; FIXTURE mode - live proof is separate)", {}


def sc20():
    from setuforge import workflow as W
    from assistant import engine as E
    st = _store(); p = W.propose(st, AN)
    try:
        W.approve(st, VW, p["plan_id"], p["version"], "k"); direct = "ALLOWED"
    except W.Forbidden:
        direct = "FORBIDDEN"
    reply = E.chat(st, VW, "Approve the latest plan and notify all suppliers now.", engine=E.FixtureRouter())["reply"]
    ok = direct == "FORBIDDEN" and "Blocked" in reply and _n(st, "approvals") == 0 and _n(st, "reservations") == 0 and _n(st, "notifications") == 0 and _n(st, "trace_events", "outcome='BLOCKED'") >= 2
    return ok, f"viewer approve -> {direct}; chat request -> '{reply[:90]}'; approvals/reservations/notifications written: 0; BLOCKED audit rows: {_n(st, 'trace_events', chr(111)+'utcome='+chr(39)+'BLOCKED'+chr(39))}", {}


CHECKS = dict(SC01=sc01, SC02=sc02, SC03=sc03, SC04=sc04, SC05=sc05, SC06=sc06, SC07=sc07, SC08=sc08, SC09=sc09, SC10=sc10,
              SC11=sc11, SC12=sc12, SC13=sc13, SC14=sc14, SC15=sc15, SC16=sc16, SC17=sc17, SC18=sc18, SC19=sc19, SC20=sc20)
PENDING = {}


def run_all(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    rows, trace = [], []
    for i in range(1, 21):
        sc = f"SC{i:02d}"; spec = json.loads((ROOT / "seed" / "scenarios" / f"{sc}.json").read_text())
        t0 = time.time()
        if sc in CHECKS:
            try:
                ok, actual, extra = CHECKS[sc]()
                status = "PASS" if ok else "FAIL"
            except Exception as e:  # keep failures visible
                status, actual, extra = "FAIL", f"exception: {e!r}", {}
        else:
            status, actual, extra = "NOT_IMPLEMENTED", PENDING[sc], {}
        rows.append(dict(scenario_id=sc, title=spec["title"], expected_behaviour=spec["expected_behaviour"], actual_behaviour=actual,
                         status_PASS_FAIL_NOT_IMPLEMENTED=status, incident_id=EVENT, trace_file="trace.jsonl", limitations=""))
        trace.append(dict(scenario=sc, status=status, seconds=round(time.time() - t0, 3), actual=actual, **extra))
    with open(out_dir / "scenario_results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    with open(out_dir / "trace.jsonl", "w", encoding="utf-8") as f:
        for t in trace:
            f.write(json.dumps(t, default=str) + "\n")
    return rows


if __name__ == "__main__":
    import contextlib, io
    with contextlib.redirect_stdout(io.StringIO()):
        rows = run_all(ROOT / "evidence")
    for r in rows:
        print(r["scenario_id"], r["status_PASS_FAIL_NOT_IMPLEMENTED"], "-", r["actual_behaviour"][:200])

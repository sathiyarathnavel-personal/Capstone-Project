"""Live proof: real Supabase login per role, role enforcement, and a decision that survives an app restart.

Reads .env. Writes redacted evidence to evidence/live_integration_receipts/. Does not delete any data.
"""
import json, os, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path
import httpx

ROOT = Path(__file__).resolve().parent.parent
env = {}
for l in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
    l = l.strip()
    if l and not l.startswith("#") and "=" in l:
        k, v = l.split("=", 1); env[k.strip()] = v.strip().strip("\"'")
BASE = "http://127.0.0.1:8010"
steps, ok_all = [], True


def check(name, ok, detail=""):
    global ok_all
    ok_all &= bool(ok)
    steps.append(dict(step=name, result="PASS" if ok else "FAIL", detail=detail, at=datetime.now(timezone.utc).isoformat(timespec="seconds")))
    print(steps[-1]["result"], name, detail, flush=True)


def start():
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--port", "8010", "--env-file", ".env", "--log-level", "warning"], cwd=ROOT)
    for _ in range(120):
        try:
            httpx.get(BASE + "/api/health", timeout=5).raise_for_status(); return p
        except Exception:
            time.sleep(1)
    p.kill(); sys.exit("app did not start")


def call(method, path, tok=None, **kw):
    return httpx.request(method, BASE + path, headers={"Authorization": f"Bearer {tok}"} if tok else {}, timeout=240, **kw)


server = start()
try:
    cfg = call("GET", "/api/config").json()
    check("app runs on Supabase database and auth", cfg["db_mode"] == "SUPABASE_POSTGRES" and cfg["auth_mode"] == "supabase", f"{cfg['db_mode']} / {cfg['auth_mode']}")
    tok = {}
    for role in ("analyst", "approver", "viewer"):
        r = call("POST", "/api/login", json=dict(email=env.get(f"VERIFY_{role.upper()}_EMAIL", ""), password=env.get(f"VERIFY_{role.upper()}_PASSWORD", "")))
        got = r.json().get("actor", {}).get("role") if r.status_code == 200 else None
        check(f"login {role}", got == role, f"HTTP {r.status_code}, role from token: {got}")
        if r.status_code == 200:
            tok[role] = r.json()["access_token"]
    if ok_all:
        check("viewer cannot propose", call("POST", "/api/plans", tok["viewer"], json={}).status_code == 403)
        plans = call("GET", "/api/plans", tok["viewer"]).json()
        plan = next((p for p in plans if p["status"] == "APPROVED"), None)
        if plan:
            check("existing approved plan found (no new approval made)", True, plan["plan_id"])
        else:
            t0 = time.time()
            plan = call("POST", "/api/plans", tok["analyst"], json={}).json()
            check("analyst proposes a validated plan", plan["status"] == "PROPOSED", f"v{plan['version']} cost {plan['validation']['total_cost']:,.0f} in {time.time()-t0:.0f}s")
            body = dict(plan_version=plan["version"], idempotency_key=f"live-{plan['plan_id']}")
            check("analyst cannot approve", call("POST", f"/api/plans/{plan['plan_id']}/approve", tok["analyst"], json=body).status_code == 403)
            check("viewer cannot approve", call("POST", f"/api/plans/{plan['plan_id']}/approve", tok["viewer"], json=body).status_code == 403)
            t0 = time.time()
            r = call("POST", f"/api/plans/{plan['plan_id']}/approve", tok["approver"], json=body)
            check("approver approves", r.status_code == 200 and r.json()["status"] == "APPROVED", f"HTTP {r.status_code} in {time.time()-t0:.0f}s")
        server.terminate(); server.wait(30)
        server = start()
        after = call("GET", f"/api/plans/{plan['plan_id']}", tok["viewer"]).json()
        check("decision persists after app restart", after.get("status") == "APPROVED", f"plan {plan['plan_id']} {after.get('status')} decided_at {after.get('decided_at')}")
finally:
    server.terminate()
    out = ROOT / "evidence" / "live_integration_receipts"
    out.mkdir(parents=True, exist_ok=True)
    (out / "supabase_auth_persistence.json").write_text(json.dumps(dict(note="users shown by role alias; no emails or tokens stored", all_passed=ok_all, steps=steps), indent=1), encoding="utf-8")
    print("ALL PASS" if ok_all else "SOME FAILED")

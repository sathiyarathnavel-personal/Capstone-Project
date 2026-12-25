"""FastAPI backend. Every write goes through setuforge.workflow, which enforces roles from the VERIFIED token."""

import os
import sys
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from assistant import engine as assistant_engine  # noqa: E402
from integrations import notify, supplier_api  # noqa: E402
from setuforge import auth, calc, rag, workflow  # noqa: E402
from setuforge.store import Store, bootstrap_local  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
EVENT = "EVT001"


def build_app(store: Store | None = None) -> FastAPI:
    app = FastAPI(title="SetuForge Operations", version="1.0")
    app.state.store = store or bootstrap_local(os.environ.get("DATABASE_URL"))
    app.state.provider = None  # lazily default_provider(); tests can inject

    def actor(authorization: str = Header(default="")) -> dict:
        if not authorization.lower().startswith("bearer "):
            raise HTTPException(401, "missing bearer token")
        try:
            return auth.verify(authorization.split(" ", 1)[1])
        except PermissionError as e:
            raise HTTPException(401, str(e))

    S = lambda: app.state.store  # noqa: E731

    def guard(fn, *a, **k):
        try:
            return fn(*a, **k)
        except workflow.Forbidden as e:
            raise HTTPException(403, str(e))

    def result(r: dict):
        if isinstance(r, dict) and r.get("ok") is False:
            code = 404 if r.get("error") == "PLAN_NOT_FOUND" else 409
            raise HTTPException(code, r)
        return r

    @app.get("/api/health")
    def health():
        return dict(ok=True, db=S().mode)

    @app.get("/api/config")
    def config():
        prov = app.state.provider or notify.default_provider()
        return dict(db_mode=S().mode, auth_mode=auth.mode(), notify_mode=prov.mode, notify_provider=prov.name,
                    assistant_mode="LLM" if isinstance(assistant_engine.make_engine(), assistant_engine.LLMEngine) else "FIXTURE_ROUTER",
                    business_clock="2026-11-02T09:00:00+05:30 (Asia/Kolkata)", event_id=EVENT)

    class Login(BaseModel):
        email: str
        password: str

    @app.post("/api/login")
    def login(b: Login):
        try:
            return auth.login(b.email, b.password)
        except PermissionError:
            raise HTTPException(401, "invalid credentials")

    @app.get("/api/me")
    def me(a=Depends(actor)):
        return a

    @app.get("/api/incident")
    def incident(a=Depends(actor)):
        with S().tx() as t:
            snap, res = t.snapshot(), t.reserved()
            imp = calc.impact(snap, EVENT)
            cov = imp.pop("coverage")
            ev = snap.idx["event"][EVENT]
            doc = t.one("SELECT * FROM documents WHERE doc_id=?", (ev["source_doc_id"],))
        for r in cov:
            r["deadline"], r["due"] = str(r["deadline"]), str(r["due"])
        return dict(event=ev, source_document=doc, impact=imp, coverage=cov, supplier_pools={sid: calc.capacity_state(snap, sid, res) for sid in sorted({o["supplier_id"] for o in snap.t["supplier_offers"] if o["component_id"] in imp["components"]})},
                    reserved=res, snapshot_version=snap.version())

    @app.get("/api/offers")
    def offers(a=Depends(actor)):
        return assistant_engine.Tools(S(), a).list_offers()

    class Propose(BaseModel):
        method: str = "cp_sat"
        exclude_suppliers: list[str] = []
        exclude_offers: list[str] = []

    @app.post("/api/plans")
    def propose(b: Propose, a=Depends(actor)):
        return guard(workflow.propose, S(), a, EVENT, b.method, b.exclude_suppliers, b.exclude_offers)

    class Manual(BaseModel):
        allocations: list[dict]

    @app.post("/api/plans/evaluate")
    def evaluate(b: Manual, a=Depends(actor)):
        return guard(workflow.evaluate_manual, S(), a, b.allocations, EVENT)

    @app.get("/api/plans")
    def plans(a=Depends(actor)):
        with S().tx() as t:
            return [workflow.get_plan_tx(t, r["plan_id"]) for r in t.q("SELECT plan_id FROM plans ORDER BY version DESC")]

    @app.get("/api/plans/{plan_id}")
    def plan(plan_id: str, a=Depends(actor)):
        with S().tx() as t:
            p = workflow.get_plan_tx(t, plan_id)
        if not p:
            raise HTTPException(404, "plan not found")
        return p

    class Approve(BaseModel):
        plan_version: int
        idempotency_key: str

    @app.post("/api/plans/{plan_id}/approve")
    def approve(plan_id: str, b: Approve, a=Depends(actor)):
        r = result(guard(workflow.approve, S(), a, plan_id, b.plan_version, b.idempotency_key))
        if not r.get("replayed"):  # approval and notification are separate durable steps; enqueue only
            recipient = os.environ.get("NOTIFY_DEFAULT_ALIAS", "ops-approver")
            r["notification"] = workflow.enqueue_notification(S(), a, plan_id, recipient, f"notify-{plan_id}")
        return r

    class Reject(BaseModel):
        reason: str = ""

    @app.post("/api/plans/{plan_id}/reject")
    def reject(plan_id: str, b: Reject, a=Depends(actor)):
        return result(guard(workflow.reject, S(), a, plan_id, b.reason))

    @app.post("/api/notifications/process")
    def process(a=Depends(actor)):
        app.state.provider = app.state.provider or notify.default_provider()
        return guard(notify.process_pending, S(), a, app.state.provider)

    @app.get("/api/notifications")
    def notifications(a=Depends(actor)):
        with S().tx() as t:
            return t.q("SELECT * FROM notifications ORDER BY created_at DESC")

    @app.get("/api/claims")
    def claims(a=Depends(actor)):
        with S().tx() as t:
            return t.q("SELECT * FROM evidence_claims ORDER BY created_at DESC")

    @app.get("/api/trace")
    def trace(limit: int = 100, a=Depends(actor)):
        with S().tx() as t:
            return t.q("SELECT * FROM trace_events ORDER BY ts DESC LIMIT ?", (min(limit, 500),))

    @app.get("/api/documents/search")
    def search(q: str, a=Depends(actor)):
        return assistant_engine.Tools(S(), a).search_documents(q)

    class Limit(BaseModel):
        value: float

    @app.put("/api/settings/authority_limit")
    def set_limit(b: Limit, a=Depends(actor)):
        return dict(authority_limit_inr=guard(workflow.set_authority_limit, S(), a, b.value))

    @app.post("/api/suppliers/{supplier_id}/refresh_capacity")
    def refresh(supplier_id: str, a=Depends(actor)):
        guard(workflow.require, S(), a, "analyst", "read supplier API")
        url = os.environ.get("SUPPLIER_API_URL")
        if not url:
            raise HTTPException(503, "SUPPLIER_API_URL not configured")
        r = supplier_api.read_capacity(url, supplier_id)
        with S().tx(write=True) as t:
            t.trace(a["id"], "TOOL", "supplier_capacity_read", dict(supplier_id=supplier_id), dict(ok=r["ok"], attempts=r["attempts"]), "OK" if r["ok"] else "ERROR")
        return dict(r, note="read-only: confirmed supplier records are not modified")

    class Chat(BaseModel):
        message: str

    @app.post("/api/chat")
    def chat(b: Chat, a=Depends(actor)):
        return assistant_engine.chat(S(), a, b.message)

    @app.get("/api/costs")
    def costs(a=Depends(actor)):
        with S().tx() as t:
            return dict(model_usage=t.q("SELECT mode,model,COUNT(*) AS calls,SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,SUM(cache_read_tokens) AS cache_read_tokens,AVG(latency_ms) AS avg_latency_ms,SUM(ok) AS ok_calls FROM model_usage GROUP BY mode,model"),
                        tool_calls=t.q("SELECT kind,name,outcome,COUNT(*) AS n FROM trace_events GROUP BY kind,name,outcome ORDER BY n DESC"),
                        notifications=t.q("SELECT provider_mode,status,COUNT(*) AS n FROM notifications GROUP BY provider_mode,status"))

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = None if os.environ.get("SETUFORGE_NO_AUTOAPP") else build_app()

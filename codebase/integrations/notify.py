"""Notification providers. Recipients are aliases; real addresses come only from env and must be allowlisted.

Provider-accepted is NOT delivered/read. Only ACCEPTED is recorded here; delivery needs a provider webhook.
"""
from __future__ import annotations

import json
import os

import httpx

from setuforge import workflow
from setuforge.store import Store, now


class NotifyError(Exception):
    def __init__(self, msg, retryable=True):
        super().__init__(msg)
        self.retryable = retryable


def recipient_map() -> dict[str, str]:
    raw = os.environ.get("NOTIFY_RECIPIENTS", "")
    return dict(p.split("=", 1) for p in raw.split(",") if "=" in p)


def resolve(alias: str) -> str:
    m = recipient_map()
    addr = m.get(alias)
    if not addr:
        raise NotifyError(f"recipient alias '{alias}' is not on the allowlist", retryable=False)
    if addr.lower().endswith(".test") or addr.lower().endswith("example.com"):
        raise NotifyError("synthetic/placeholder destination refused before any provider call", retryable=False)
    return addr


class FixtureProvider:
    """LOCAL FIXTURE - not a live service. Can be told to fail the first N sends (SC18)."""
    mode = "FIXTURE"
    name = "fixture-outbox"

    def __init__(self, fail_first: int = 0):
        self.fail_first, self.calls, self.sent = fail_first, 0, []

    def send(self, to_alias: str, subject: str, body: str, idem: str) -> dict:
        self.calls += 1
        if self.calls <= self.fail_first:
            raise NotifyError("503 simulated provider outage", retryable=True)
        if any(s["idem"] == idem for s in self.sent):  # provider-side idempotency
            return dict(request_id=[s for s in self.sent if s["idem"] == idem][0]["id"], deduplicated=True)
        rid = f"fx-{len(self.sent) + 1}"
        self.sent.append(dict(id=rid, to=to_alias, subject=subject, idem=idem))
        return dict(request_id=rid)


class ResendProvider:
    mode = "LIVE"
    name = "resend"

    def __init__(self, api_key: str, sender: str):
        self.key, self.sender = api_key, sender

    def send(self, to_alias: str, subject: str, body: str, idem: str) -> dict:
        to = resolve(to_alias)
        try:
            r = httpx.post("https://api.resend.com/emails", timeout=15,
                           headers={"Authorization": f"Bearer {self.key}", "Idempotency-Key": idem},
                           json={"from": self.sender, "to": [to], "subject": subject, "text": body})
        except httpx.HTTPError as e:
            raise NotifyError(f"network error: {e.__class__.__name__}", True)
        if r.status_code in (429,) or r.status_code >= 500:
            raise NotifyError(f"{r.status_code} from provider", True)
        if r.status_code >= 400:
            raise NotifyError(f"{r.status_code} {r.text[:200]}", False)
        return dict(request_id=r.json().get("id"))


def default_provider():
    k, f = os.environ.get("RESEND_API_KEY"), os.environ.get("NOTIFY_FROM")
    return ResendProvider(k, f) if k and f else FixtureProvider(int(os.environ.get("NOTIFY_FIXTURE_FAIL_FIRST", "0")))


def message_for(plan: dict) -> tuple[str, str]:
    v = plan["validation"]
    lines = "\n".join(f"  {a['offer_id']}: {a['quantity_pieces']} pcs" for a in plan["allocations"])
    return (f"SetuForge plan {plan['plan_id']} v{plan['version']} APPROVED",
            f"Approved (not yet purchased) recovery plan for {plan['incident_id']}.\nTotal INR {v['total_cost']:,.0f}; extra vs pre-event INR {v['extra_cost_vs_pre_event']:,.0f}.\n{lines}\n"
            "Simulation/classroom exercise: fictional data, no purchase order executed.")


def process_pending(store: Store, actor: dict, provider=None, max_attempts: int = 5) -> list[dict]:
    """Send PENDING/FAILED notifications with bounded retries and a stable idempotency key. Never re-approves."""
    workflow.require(store, actor, "analyst", "process notifications")
    provider = provider or default_provider()
    with store.tx() as t:
        todo = t.q("SELECT * FROM notifications WHERE status IN ('PENDING','FAILED') AND attempts<?", (max_attempts,))
    out = []
    for n in todo:
        with store.tx() as t:
            plan = workflow.get_plan_tx(t, n["plan_id"])
        subject, body = message_for(plan)
        try:
            res = provider.send(n["recipient_alias"], subject, body, n["idempotency_key"])
            status, err, rid = "ACCEPTED", None, res.get("request_id")
        except NotifyError as e:
            status, err, rid = ("FAILED" if e.retryable else "FAILED_FINAL"), str(e), None
        attempts = n["attempts"] + 1
        if status == "FAILED" and attempts >= max_attempts:
            status = "FAILED_FINAL"
        with store.tx(write=True) as t:
            t.x("UPDATE notifications SET status=?,attempts=?,last_error=?,provider=?,provider_mode=?,provider_request_id=?,updated_at=? WHERE notif_id=?",
                (status, attempts, err, provider.name, provider.mode, rid, now(), n["notif_id"]))
            t.trace(actor["id"], "TOOL", "notify_send", dict(notif_id=n["notif_id"], attempt=attempts, provider=provider.name, mode=provider.mode),
                    dict(status=status, request_id=rid, error=err), "OK" if status == "ACCEPTED" else "ERROR")
        out.append(dict(notif_id=n["notif_id"], status=status, attempts=attempts, error=err, provider_mode=provider.mode))
    return out

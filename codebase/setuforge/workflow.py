"""Plan lifecycle with durable state: propose -> validate -> approve/reject -> notify.

Rules enforced here (backend), never by the assistant or the browser:
 * role checks from the verified actor;  * validator runs on every plan;
 * approval revalidates against live data + existing reservations inside one locked transaction;
 * approval is idempotent;  * a rejected/stale plan reserves nothing.
"""
from __future__ import annotations

import json
import time

from . import calc, planner, service, validator
from .store import Store, now, uid

RANK = {"viewer": 0, "analyst": 1, "approver": 2}
DEFAULT_LIMIT = calc.DEFAULT_AUTHORITY_LIMIT_INR
EVENT = "EVT001"


class Forbidden(Exception):
    pass


def require(store: Store, actor: dict, minimum: str, action: str):
    if RANK.get(actor.get("role"), -1) < RANK[minimum]:
        with store.tx(write=True) as t:
            t.trace(actor.get("id"), "AUTHZ", action, dict(role=actor.get("role"), needs=minimum), None, "BLOCKED")
        raise Forbidden(f"role '{actor.get('role')}' may not {action} (requires {minimum})")


def _limit(t) -> float:
    return float(t.setting("authority_limit_inr", DEFAULT_LIMIT))


def set_authority_limit(store: Store, actor: dict, value: float):
    require(store, actor, "approver", "change authority limit")
    with store.tx(write=True) as t:
        t.x("DELETE FROM settings WHERE key='authority_limit_inr'")
        t.x("INSERT INTO settings(key,value) VALUES('authority_limit_inr',?)", (str(value),))
        t.trace(actor["id"], "WRITE", "set_authority_limit", dict(value=value))
    return value


def claim_exclusions(t, snap) -> tuple[list[str], list[str], list[dict]]:
    """User-reported unavailability constrains proposals immediately (recorded as pending confirmation)."""
    claims = t.q("SELECT * FROM evidence_claims WHERE kind='SUPPLIER_UNAVAILABLE' AND status<>'RETRACTED'")
    offers = []
    for c in claims:
        for o in snap.t["supplier_offers"]:
            if o["supplier_id"] == c["supplier_id"] and c["component_id"] in (None, "", o["component_id"]) and c["plant_id"] in (None, "", o["plant_id"]):
                offers.append(o["offer_id"])
    return [], sorted(set(offers)), claims


def _store_plan(t, actor, event_id, plan, ev, params, source, snap, limit) -> dict:
    version = (t.one("SELECT MAX(version) AS v FROM plans WHERE incident_id=?", (event_id,))["v"] or 0) + 1
    outcome = service.outcome(plan, ev)
    status = {"VALID": "PROPOSED", "INVALID": "REJECTED"}.get(ev["status"], ev["status"])
    if outcome == "NO_FEASIBLE_PLAN":
        status = "NO_FEASIBLE_PLAN"
    if status != "REJECTED":  # a rejected (invalid) proposal must not displace a usable plan
        t.x("UPDATE plans SET status='SUPERSEDED' WHERE incident_id=? AND status IN ('PROPOSED','PARTIAL','ESCALATE','NO_FEASIBLE_PLAN')", (event_id,))
    pid = uid()
    t.x("INSERT INTO plans(plan_id,incident_id,version,status,planner,source,allocations_json,validation_json,params_json,snapshot_version,authority_limit,created_by,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, event_id, version, status, plan.get("planner"), source, json.dumps(plan["allocations"]),
         json.dumps(dict(ev, planner_status=plan.get("status"), planner_note=plan.get("note"), excluded_offers=plan.get("excluded_offers", []), outcome=outcome), default=str),
         json.dumps(params), ev["snapshot_version"], limit, actor["id"], now()))
    t.trace(actor["id"], "WRITE", "plan_stored", dict(plan_id=pid, version=version, source=source), dict(status=status, outcome=outcome, cost=ev["total_cost"]), "OK")
    return get_plan_tx(t, pid)


def get_plan_tx(t, plan_id):
    r = t.one("SELECT * FROM plans WHERE plan_id=?", (plan_id,))
    if not r:
        return None
    r["allocations"] = json.loads(r.pop("allocations_json"))
    r["validation"] = json.loads(r.pop("validation_json"))
    r["params"] = json.loads(r.pop("params_json") or "{}")
    return r


def propose(store: Store, actor: dict, event_id: str = EVENT, method: str = "cp_sat", exclude_suppliers=(), exclude_offers=(), what_if: bool = False) -> dict:
    require(store, actor, "analyst", "propose a plan")
    t0 = time.time()
    with store.tx(write=not what_if) as t:
        snap, reserved, limit = t.snapshot(), t.reserved(), _limit(t)
        _, claim_off, claims = claim_exclusions(t, snap)
        ex_off = sorted(set(exclude_offers) | set(claim_off))
        fn = planner.plan_optimal if method == "cp_sat" else planner.plan_greedy
        plan = fn(snap, event_id, reserved, tuple(exclude_suppliers), tuple(ex_off))
        ev = validator.evaluate(snap, event_id, plan["allocations"], reserved, limit)
        params = dict(method=method, exclude_suppliers=list(exclude_suppliers), exclude_offers=list(exclude_offers), applied_claim_exclusions=claim_off, what_if=what_if)
        if what_if:  # hypothetical: evaluated, never persisted
            return dict(what_if=True, plan=plan, validation=ev, outcome=service.outcome(plan, ev), params=params)
        rec = _store_plan(t, actor, event_id, plan, ev, params, "PLANNER", snap, limit)
        t.trace(actor["id"], "TOOL", "propose_plan", params, dict(plan_id=rec["plan_id"], status=rec["status"]), "OK", int((time.time() - t0) * 1000))
        return rec


def evaluate_manual(store: Store, actor: dict, allocations: list[dict], event_id: str = EVENT) -> dict:
    """Validate a hand-made allocation (e.g. a deliberately invalid one) and record the outcome."""
    require(store, actor, "analyst", "evaluate a plan")
    with store.tx(write=True) as t:
        snap, reserved, limit = t.snapshot(), t.reserved(), _limit(t)
        ev = validator.evaluate(snap, event_id, allocations, reserved, limit)
        plan = dict(planner="manual", status="MANUAL", allocations=allocations)
        return _store_plan(t, actor, event_id, plan, ev, dict(manual=True), "MANUAL", snap, limit)


def approve(store: Store, actor: dict, plan_id: str, plan_version: int, idempotency_key: str) -> dict:
    require(store, actor, "approver", "approve a plan")
    if not idempotency_key:
        return dict(ok=False, error="IDEMPOTENCY_KEY_REQUIRED")
    with store.tx(write=True, lock=True) as t:
        prior = t.one("SELECT * FROM approvals WHERE idempotency_key=?", (idempotency_key,))
        if prior:
            if prior["plan_id"] != plan_id:
                return dict(ok=False, error="IDEMPOTENCY_KEY_REUSED_FOR_DIFFERENT_PLAN")
            t.trace(actor["id"], "WRITE", "approve_replay", dict(plan_id=plan_id, key=idempotency_key), None, "REPLAY")
            return dict(json.loads(prior["result_json"]), replayed=True)
        plan = get_plan_tx(t, plan_id)
        if not plan:
            return dict(ok=False, error="PLAN_NOT_FOUND")
        if plan["version"] != plan_version:
            return dict(ok=False, error="VERSION_MISMATCH", detail=f"plan is version {plan['version']}, request named {plan_version}")
        if plan["status"] == "APPROVED":
            return dict(ok=True, plan_id=plan_id, status="APPROVED", replayed=True, note="already approved; no duplicate reservations created")
        other = t.one("SELECT plan_id FROM plans WHERE incident_id=? AND status='APPROVED'", (plan["incident_id"],))
        if other:
            return dict(ok=False, error="INCIDENT_ALREADY_HAS_APPROVED_PLAN", plan_id=other["plan_id"])
        if plan["status"] != "PROPOSED":
            return dict(ok=False, error="NOT_APPROVABLE", status=plan["status"], detail="only a fully validated PROPOSED plan can be approved")
        snap, reserved, limit = t.snapshot(), t.reserved(), _limit(t)
        ev = validator.evaluate(snap, plan["incident_id"], plan["allocations"], reserved, limit)
        if ev["snapshot_version"] != plan["snapshot_version"] or ev["status"] != "VALID":
            reason = "data changed since proposal" if ev["snapshot_version"] != plan["snapshot_version"] else f"revalidation returned {ev['status']}"
            t.x("UPDATE plans SET status='STALE', reason=? WHERE plan_id=?", (reason, plan_id))
            t.trace(actor["id"], "WRITE", "approve_blocked_stale", dict(plan_id=plan_id), dict(reason=reason, failed=[c for c in ev["checks"] if not c["ok"]]), "BLOCKED")
            return dict(ok=False, error="STALE_PLAN", reason=reason, revalidation=ev, action="re-propose a new plan version")
        per_supplier: dict[str, int] = {}
        for l in ev["lines"]:
            per_supplier[l["supplier_id"]] = per_supplier.get(l["supplier_id"], 0) + l["qty"]
        for sid, q in per_supplier.items():
            t.x("INSERT INTO reservations(res_id,plan_id,resource_type,resource_id,qty,created_at) VALUES(?,?,?,?,?,?)", (uid(), plan_id, "SUPPLIER_CAPACITY", sid, q, now()))
        t.x("UPDATE plans SET status='APPROVED', decided_by=?, decided_at=? WHERE plan_id=?", (actor["id"], now(), plan_id))
        result = dict(ok=True, plan_id=plan_id, version=plan_version, status="APPROVED", reservations=per_supplier,
                      note="approved is not purchased: no purchase order or payment is executed")
        t.x("INSERT INTO approvals(approval_id,plan_id,plan_version,actor_id,idempotency_key,decision,result_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (uid(), plan_id, plan_version, actor["id"], idempotency_key, "APPROVED", json.dumps(result), now()))
        t.trace(actor["id"], "WRITE", "approve_plan", dict(plan_id=plan_id, key=idempotency_key), result, "OK")
        return result


def reject(store: Store, actor: dict, plan_id: str, reason: str) -> dict:
    require(store, actor, "approver", "reject a plan")
    with store.tx(write=True, lock=True) as t:
        plan = get_plan_tx(t, plan_id)
        if not plan or plan["status"] == "APPROVED":
            return dict(ok=False, error="NOT_REJECTABLE")
        t.x("UPDATE plans SET status='REJECTED', decided_by=?, decided_at=?, reason=? WHERE plan_id=?", (actor["id"], now(), reason, plan_id))
        t.trace(actor["id"], "WRITE", "reject_plan", dict(plan_id=plan_id, reason=reason))
        return dict(ok=True, plan_id=plan_id, status="REJECTED")


def record_claim(store: Store, actor: dict, kind: str, text: str, supplier_id=None, component_id=None, plant_id=None, doc=None) -> dict:
    """New operational evidence from a user: recorded with who/when/scope; pending confirmation; never edits master data."""
    require(store, actor, "analyst", "record evidence")
    with store.tx(write=True) as t:
        cid = uid()
        t.x("INSERT INTO evidence_claims(claim_id,kind,text,supplier_id,component_id,plant_id,status,reported_by,created_at,supporting_doc) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (cid, kind, text, supplier_id, component_id, plant_id, "USER_REPORTED_PENDING_CONFIRMATION", actor["id"], now(), doc))
        t.trace(actor["id"], "WRITE", "record_claim", dict(kind=kind, supplier=supplier_id, component=component_id, plant=plant_id))
        return dict(claim_id=cid, status="USER_REPORTED_PENDING_CONFIRMATION", supplier_id=supplier_id, component_id=component_id, plant_id=plant_id)


def enqueue_notification(store: Store, actor: dict, plan_id: str, recipient_alias: str, idempotency_key: str) -> dict:
    require(store, actor, "approver", "notify about a plan")
    with store.tx(write=True, lock=True) as t:
        plan = get_plan_tx(t, plan_id)
        if not plan or plan["status"] != "APPROVED":
            return dict(ok=False, error="PLAN_NOT_APPROVED", detail="notifications communicate only approved decisions")
        ex = t.one("SELECT * FROM notifications WHERE idempotency_key=?", (idempotency_key,))
        if ex:
            return dict(ok=True, replayed=True, notif_id=ex["notif_id"], status=ex["status"])
        nid = uid()
        t.x("INSERT INTO notifications(notif_id,plan_id,recipient_alias,idempotency_key,status,attempts,created_by,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (nid, plan_id, recipient_alias, idempotency_key, "PENDING", 0, actor["id"], now(), now()))
        t.trace(actor["id"], "WRITE", "enqueue_notification", dict(plan_id=plan_id, recipient=recipient_alias))
        return dict(ok=True, notif_id=nid, status="PENDING")

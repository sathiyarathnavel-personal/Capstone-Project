"""propose -> validate pipeline used by API, assistant and harness."""
from __future__ import annotations
from . import calc, planner, validator

def propose(snap, event_id, reserved=None, authority_limit=calc.DEFAULT_AUTHORITY_LIMIT_INR,
            exclude_suppliers=(), exclude_offers=(), method="cp_sat"):
    fn = planner.plan_optimal if method == "cp_sat" else planner.plan_greedy
    plan = fn(snap, event_id, reserved, exclude_suppliers, exclude_offers)
    ev = validator.evaluate(snap, event_id, plan["allocations"], reserved, authority_limit)
    return dict(plan=plan, validation=ev)


def outcome(plan: dict, validation: dict) -> str:
    """Human-facing result label."""
    st = validation["status"]
    if not plan["allocations"] and sum(validation["uncovered"].values()) > 0:
        return "NO_FEASIBLE_PLAN"
    return st

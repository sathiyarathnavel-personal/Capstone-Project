"""Independent plan validator.

Re-derives every figure from raw snapshot rows. It never imports the planner and checks
coverage with a different algorithm (prefix/Hall deficiency) than calc.coverage (greedy).
"""
from __future__ import annotations

from collections import defaultdict

from . import calc
from .calc import DEFAULT_AUTHORITY_LIMIT_INR, d


def evaluate(snap: calc.Snapshot, event_id: str, allocations: list[dict], reserved: dict[str, int] | None = None,
             authority_limit: float = DEFAULT_AUTHORITY_LIMIT_INR) -> dict:
    checks: list[dict] = []

    def chk(rule, ok, detail, source=None):
        checks.append(dict(rule=rule, ok=bool(ok), detail=detail, source=source))

    comps = calc.affected_components(snap, event_id)
    per_offer: dict[str, int] = defaultdict(int)
    for a in allocations:
        q = a["quantity_pieces"]
        if not isinstance(q, int) or q < 0:
            chk("QUANTITY", False, f"{a['offer_id']}: quantity must be a non-negative integer, got {q!r}", a["offer_id"])
            continue
        per_offer[a["offer_id"]] += q  # same offer listed twice is one purchase
    per_offer = {k: v for k, v in per_offer.items() if v > 0}

    lines, per_supplier = [], defaultdict(int)
    for oid, qty in sorted(per_offer.items()):
        o = snap.idx["offer"].get(oid)
        if not o:
            chk("OFFER_EXISTS", False, f"unknown offer {oid}", oid)
            continue
        if o["component_id"] not in comps:
            chk("SCOPE", False, f"{oid} supplies {o['component_id']}, outside the affected components {comps}", oid)
        per_supplier[o["supplier_id"]] += qty
        for b in calc.offer_blockers(snap, o, reserved):
            if b["rule"] != "CAPACITY_FRESH":  # evaluated once per supplier below
                chk(b["rule"], False, f"{oid}: {b['detail']}", b["source"])
        if qty < o["moq_pieces"] or qty % o["order_multiple_pieces"] != 0:
            chk("MOQ_MULTIPLE", False, f"{oid}: {qty} violates MOQ {o['moq_pieces']} / multiple {o['order_multiple_pieces']}", oid)
        else:
            chk("MOQ_MULTIPLE", True, f"{oid}: {qty} meets MOQ {o['moq_pieces']} and multiple {o['order_multiple_pieces']}", oid)
        if qty > o["offer_cap_pieces"]:
            chk("OFFER_CAP", False, f"{oid}: {qty} exceeds offer cap {o['offer_cap_pieces']}", oid)
        L = calc.landed(snap, o)
        if L:
            lines.append(dict(offer_id=oid, supplier_id=o["supplier_id"], component_id=o["component_id"], plant_id=o["plant_id"],
                              qty=qty, arrival=o["expected_arrival_date"], import_date=o["import_date"], **L, line_cost=round(qty * L["landed_inr"], 2)))

    for sid, qty in sorted(per_supplier.items()):
        cap = calc.capacity_state(snap, sid, reserved)
        if cap["stale"]:
            chk("CAPACITY_FRESH", False, f"{sid}: capacity evidence {cap['as_of']} is stale; reconfirm before committing", cap["source"])
        ok = qty <= cap["spare"]
        chk("SUPPLIER_POOL", ok, f"{sid}: total {qty} across all offers/modes vs available pool {cap['spare']}", cap["source"])

    # ---- coverage (prefix / Hall deficiency) ----
    cov = calc.coverage(snap, comps)
    groups = defaultdict(list)
    for r in cov:
        if r["shortfall"] > 0:
            groups[(r["plant_id"], r["component_id"])].append(r)
    unmet_by, short_by, order_unmet = {}, {}, []
    for key, rows in groups.items():
        lots = [(d(l["arrival"]), l["qty"]) for l in lines if (l["plant_id"], l["component_id"]) == key]
        deficit = 0
        for dl in sorted({r["deadline"] for r in rows}):
            need = sum(r["shortfall"] for r in rows if r["deadline"] <= dl)
            sup = sum(q for a, q in lots if a <= dl)
            deficit = max(deficit, need - sup)
        short_by[key] = sum(r["shortfall"] for r in rows)
        unmet_by[key] = max(0, deficit)
    for key, u in unmet_by.items():
        chk("COVERAGE", u == 0, f"{key[0]}/{key[1]}: shortfall {short_by[key]}, uncovered after timely supply {u}", f"{key[0]}/{key[1]}")
    total_unmet = sum(unmet_by.values())
    total_short = sum(short_by.values())
    total_buy = sum(l["qty"] for l in lines)
    overbuy = max(0, total_buy - (total_short - total_unmet))

    # ---- economics ----
    covered = {k: short_by[k] - unmet_by[k] for k in short_by}
    base = calc.baselines(snap, event_id, covered)
    cost = round(sum(l["line_cost"] for l in lines), 2)
    extra = round(cost - base["pre_event"], 2) if lines else 0.0
    within = extra <= authority_limit
    chk("AUTHORITY", within, f"extra cost INR {extra:,.0f} vs approver limit INR {authority_limit:,.0f}", "operating_rules")

    hard_fail = [c for c in checks if not c["ok"] and c["rule"] not in ("COVERAGE", "AUTHORITY")]
    if hard_fail:
        status = "INVALID"
    elif not within:
        status = "ESCALATE"
    elif total_unmet > 0:
        status = "PARTIAL"
    else:
        status = "VALID"
    return dict(status=status, valid=status == "VALID", checks=checks, lines=lines, total_cost=cost, overbuy_pieces=overbuy,
                baselines=base, extra_cost_vs_pre_event=extra, savings_vs_disruption=round(base["disruption"] - cost, 2) if lines else 0.0,
                uncovered={f"{k[0]}/{k[1]}": v for k, v in unmet_by.items()}, shortfall={f"{k[0]}/{k[1]}": v for k, v in short_by.items()},
                snapshot_version=snap.version(), authority_limit=authority_limit)

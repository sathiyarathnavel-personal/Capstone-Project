"""Planners: a cheapest-first greedy heuristic and an OR-Tools CP-SAT optimiser.

Output is a proposal only. It must pass validator.evaluate before it is shown as valid.
Solver status is reported honestly: OPTIMAL / FEASIBLE / INFEASIBLE / TIMEOUT.
"""
from __future__ import annotations

from collections import defaultdict
from math import ceil

from ortools.sat.python import cp_model

from . import calc
from .calc import d

BIG_PENALTY_PAISE = 10_000_00  # INR 10,000 per uncovered piece: only used when full cover is impossible


def _groups(snap, event_id):
    comps = calc.affected_components(snap, event_id)
    cov = calc.coverage(snap, comps)
    g = defaultdict(list)
    for r in cov:
        if r["shortfall"] > 0:
            g[(r["plant_id"], r["component_id"])].append(r)
    return g


def eligible_offers(snap, event_id, groups, reserved=None, exclude_suppliers=(), exclude_offers=()):
    usable, excluded = [], []
    for o in snap.t["supplier_offers"]:
        if (o["plant_id"], o["component_id"]) not in groups:
            continue
        reasons = [] if True else []
        if o["supplier_id"] in exclude_suppliers:
            reasons.append(dict(rule="USER_PREFERENCE", detail=f"supplier {o['supplier_id']} excluded by request", source=o["supplier_id"]))
        if o["offer_id"] in exclude_offers:
            reasons.append(dict(rule="USER_PREFERENCE", detail=f"offer {o['offer_id']} excluded by request", source=o["offer_id"]))
        reasons += calc.offer_blockers(snap, o, reserved)
        (excluded if reasons else usable).append((o, reasons))
    return [o for o, _ in usable], [dict(offer_id=o["offer_id"], reasons=r) for o, r in excluded]


def plan_greedy(snap, event_id, reserved=None, exclude_suppliers=(), exclude_offers=()) -> dict:
    groups = _groups(snap, event_id)
    offers, excluded = eligible_offers(snap, event_id, groups, reserved, exclude_suppliers, exclude_offers)
    pool = {sid: calc.capacity_state(snap, sid, reserved)["spare"] for sid in {o["supplier_id"] for o in offers}}
    alloc = []
    for key, rows in groups.items():
        remaining = {r["order_id"]: r["shortfall"] for r in rows}
        dl = {r["order_id"]: r["deadline"] for r in rows}
        cands = sorted([o for o in offers if (o["plant_id"], o["component_id"]) == key], key=lambda o: calc.landed(snap, o)["landed_inr"])
        for o in cands:
            elig = sorted([i for i in remaining if remaining[i] > 0 and dl[i] >= d(o["expected_arrival_date"])], key=lambda i: dl[i], reverse=True)
            want = sum(remaining[i] for i in elig)
            if want == 0:
                continue
            m = o["order_multiple_pieces"]
            limit = min(o["offer_cap_pieces"], pool[o["supplier_id"]])
            qty = min(ceil(want / m) * m, limit // m * m)
            if qty < o["moq_pieces"]:
                continue
            left = qty
            for i in elig:
                t = min(left, remaining[i]); remaining[i] -= t; left -= t
            pool[o["supplier_id"]] -= qty
            alloc.append(dict(offer_id=o["offer_id"], quantity_pieces=qty))
    return dict(planner="greedy_cheapest_first", status="FEASIBLE_HEURISTIC", allocations=alloc, excluded_offers=excluded,
                note="heuristic; optimality not claimed")


def plan_optimal(snap, event_id, reserved=None, exclude_suppliers=(), exclude_offers=(), time_limit_s: float = 10.0) -> dict:
    groups = _groups(snap, event_id)
    if not groups:
        return dict(planner="cp_sat", status="OPTIMAL", allocations=[], excluded_offers=[], note="no shortfall to cover")
    offers, excluded = eligible_offers(snap, event_id, groups, reserved, exclude_suppliers, exclude_offers)
    m = cp_model.CpModel()
    q, y, x = {}, {}, {}
    for o in offers:
        mult = o["order_multiple_pieces"]
        maxu = o["offer_cap_pieces"] // mult
        q[o["offer_id"]] = m.NewIntVar(0, maxu, f"q_{o['offer_id']}")
        y[o["offer_id"]] = m.NewBoolVar(f"y_{o['offer_id']}")
        x[o["offer_id"]] = q[o["offer_id"]] * mult
        m.Add(x[o["offer_id"]] >= o["moq_pieces"] * y[o["offer_id"]])
        m.Add(q[o["offer_id"]] <= maxu * y[o["offer_id"]])
    for sid in {o["supplier_id"] for o in offers}:  # one supplier-wide pool across rows, comps, plants, modes
        m.Add(sum(x[o["offer_id"]] for o in offers if o["supplier_id"] == sid) <= calc.capacity_state(snap, sid, reserved)["spare"])
    unmet = []
    for key, rows in groups.items():
        u = {r["order_id"]: m.NewIntVar(0, r["shortfall"], f"u_{r['order_id']}_{key[1]}") for r in rows}
        unmet += list(u.values())
        for dl in sorted({r["deadline"] for r in rows}):  # Hall condition for nested deadlines
            need = sum(r["shortfall"] for r in rows if r["deadline"] <= dl)
            m.Add(sum(x[o["offer_id"]] for o in offers if (o["plant_id"], o["component_id"]) == key and d(o["expected_arrival_date"]) <= dl)
                  + sum(u[r["order_id"]] for r in rows if r["deadline"] <= dl) >= need)
    cost = sum(round(calc.landed(snap, o)["landed_inr"] * 100) * x[o["offer_id"]] for o in offers)
    m.Minimize(cost + BIG_PENALTY_PAISE * sum(unmet))
    s = cp_model.CpSolver()
    s.parameters.max_time_in_seconds = time_limit_s
    s.parameters.num_workers = 1  # deterministic
    s.parameters.random_seed = 42
    st = s.Solve(m)
    name = {cp_model.OPTIMAL: "OPTIMAL", cp_model.FEASIBLE: "FEASIBLE", cp_model.INFEASIBLE: "INFEASIBLE"}.get(st, "TIMEOUT")
    out = dict(planner="cp_sat", status=name, allocations=[], excluded_offers=excluded, wall_time_s=round(s.WallTime(), 3))
    if st in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        out["allocations"] = [dict(offer_id=k, quantity_pieces=int(s.Value(v)) * snap.idx["offer"][k]["order_multiple_pieces"])
                              for k, v in q.items() if s.Value(v) > 0]
        out["uncovered_pieces"] = int(sum(s.Value(u) for u in unmet))
        out["objective_inr"] = round(s.ObjectiveValue() / 100, 2)
        if out["uncovered_pieces"]:
            out["note"] = "full coverage impossible under current constraints; shortage reported"
    return out

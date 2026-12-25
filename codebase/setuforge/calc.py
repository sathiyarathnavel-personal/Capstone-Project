"""Deterministic core: demand, deadlines, coverage, units/FX, tariff, landed cost, baselines.

No LLM and no wall-clock use: the business clock is metadata.snapshot.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from math import ceil

STALE_CAPACITY_DAYS = 7
DEFAULT_AUTHORITY_LIMIT_INR = 600_000
TABLES = [
    "countries", "plants", "suppliers", "components", "products", "bom", "customers",
    "sales_orders", "sales_order_lines", "inventory", "inbound_shipments",
    "supplier_capacity", "supplier_offers", "qualifications", "fx_rates",
    "tariff_policies", "disruptions", "supplier_messages", "documents", "metadata",
]


def d(s: str | None) -> date | None:
    return date.fromisoformat(s[:10]) if s else None


@dataclass
class Snapshot:
    t: dict[str, list[dict]]
    today: date
    snapshot_ts: str
    idx: dict = field(default_factory=dict)

    @classmethod
    def from_tables(cls, t: dict[str, list[dict]]) -> "Snapshot":
        meta = {r["key"]: r["value"] for r in t["metadata"]}
        s = cls(t, d(meta["snapshot"]), meta["snapshot"])
        s._index()
        return s

    @classmethod
    def from_db(cls, path: str) -> "Snapshot":
        con = sqlite3.connect(path)
        con.row_factory = sqlite3.Row
        t = {n: [dict(r) for r in con.execute(f"SELECT * FROM {n}")] for n in TABLES}
        con.close()
        return cls.from_tables(t)

    def _index(self):
        k = lambda n, c: {r[c]: r for r in self.t[n]}
        self.idx = {
            "plant": k("plants", "plant_id"), "supplier": k("suppliers", "supplier_id"),
            "component": k("components", "component_id"), "offer": k("supplier_offers", "offer_id"),
            "capacity": k("supplier_capacity", "supplier_id"), "order": k("sales_orders", "order_id"),
            "policy": k("tariff_policies", "policy_id"), "event": k("disruptions", "event_id"),
        }

    def version(self) -> str:
        """Hash of every row a plan can depend on (used for commit-time revalidation)."""
        import hashlib, json
        keys = ["sales_orders", "sales_order_lines", "inventory", "inbound_shipments",
                "supplier_capacity", "supplier_offers", "qualifications", "suppliers", "fx_rates", "tariff_policies"]
        blob = json.dumps({k: sorted(self.t[k], key=lambda r: json.dumps(r, sort_keys=True)) for k in keys}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


# ---------- event scope ----------
def event_policy(snap: Snapshot, event_id: str) -> dict:
    return snap.idx["policy"][snap.idx["event"][event_id]["policy_id"]]


def affected_components(snap: Snapshot, event_id: str) -> list[str]:
    hs = event_policy(snap, event_id)["hs_code"]
    return sorted(c["component_id"] for c in snap.t["components"] if c["hs_code"] == hs)


# ---------- demand / coverage ----------
def demand_lines(snap: Snapshot, comps: list[str] | None = None) -> list[dict]:
    """One row per OPEN order x component. Aggregation happens BEFORE any offer join."""
    lines = {l["order_id"]: l for l in snap.t["sales_order_lines"]}
    bom = defaultdict(list)
    for b in snap.t["bom"]:
        bom[b["product_id"]].append(b)
    out = []
    for o in snap.t["sales_orders"]:
        if o["status"] != "OPEN":
            continue
        l = lines.get(o["order_id"])
        if not l:
            continue
        pdays = snap.idx["plant"][o["plant_id"]]["production_days"]
        due = d(o["due_date"])
        for b in bom[l["product_id"]]:
            if comps is not None and b["component_id"] not in comps:
                continue
            out.append(dict(order_id=o["order_id"], customer_id=o["customer_id"], plant_id=o["plant_id"],
                            component_id=b["component_id"], product_id=l["product_id"], order_qty=l["quantity"],
                            need=l["quantity"] * b["pieces_per_product"], due=due,
                            deadline=due - timedelta(days=pdays)))
    return sorted(out, key=lambda r: (r["plant_id"], r["component_id"], r["deadline"], r["order_id"]))


def free_stock(snap: Snapshot, plant: str, comp: str) -> int:
    return sum(max(0, r["on_hand_pieces"] - r["reserved_elsewhere_pieces"] - r["quarantine_pieces"])
               for r in snap.t["inventory"] if r["plant_id"] == plant and r["component_id"] == comp)


def supply_lots(snap: Snapshot, plant: str, comp: str) -> list[dict]:
    lots = [dict(lot="STOCK", available=snap.today, qty=free_stock(snap, plant, comp), kind="STOCK")]
    for s in snap.t["inbound_shipments"]:
        if s["plant_id"] == plant and s["component_id"] == comp and s["status"] == "CONFIRMED":
            lots.append(dict(lot=s["inbound_id"], available=d(s["expected_arrival_date"]), qty=s["quantity_pieces"], kind="INBOUND"))
    return sorted(lots, key=lambda l: (l["available"], l["lot"]))


def coverage(snap: Snapshot, comps: list[str] | None = None) -> list[dict]:
    """Allocate each stock/inbound lot once, earliest deadline first. Lots only serve
    orders whose production deadline is on/after the lot's availability date."""
    rows = demand_lines(snap, comps)
    by = defaultdict(list)
    for r in rows:
        by[(r["plant_id"], r["component_id"])].append(r)
    out = []
    for (plant, comp), orders in by.items():
        lots = [dict(l) for l in supply_lots(snap, plant, comp)]
        for o in sorted(orders, key=lambda r: (r["deadline"], r["order_id"])):
            need, used = o["need"], []
            for l in lots:
                if need == 0:
                    break
                if l["available"] <= o["deadline"] and l["qty"] > 0:
                    take = min(need, l["qty"])
                    l["qty"] -= take
                    need -= take
                    used.append((l["lot"], take))
            out.append({**o, "covered_by_existing": o["need"] - need, "shortfall": need, "used": used})
    return sorted(out, key=lambda r: (r["plant_id"], r["component_id"], r["deadline"], r["order_id"]))


# ---------- money ----------
def fx_rate(snap: Snapshot, currency: str) -> tuple[float | None, str | None]:
    if currency == "INR":
        return 1.0, None
    for r in snap.t["fx_rates"]:
        if r["from_currency"] == currency and r["to_currency"] == "INR" and d(r["valid_on"]) == snap.today:
            return r["rate"], r["rate_id"]
    return None, None


def tariff_rate(snap: Snapshot, origin: str, dest: str, hs: str, import_date: date) -> tuple[float, str | None]:
    for p in snap.t["tariff_policies"]:
        if p["origin_country"] == origin and p["destination_country"] == dest and p["hs_code"] == hs \
                and d(p["effective_from"]) <= import_date and (p["effective_until"] is None or import_date <= d(p["effective_until"])):
            return p["rate"], p["policy_id"]
    return 0.0, None  # explicit operating rule: no matching policy => zero


def landed(snap: Snapshot, offer: dict) -> dict | None:
    """Normalized INR/PC, freight, tariff (freight excluded from customs value). None if FX unknown."""
    rate, fx_id = fx_rate(snap, offer["currency"])
    if rate is None or not offer["pieces_per_quote_unit"]:
        return None
    price = offer["price_per_quote_unit"] / offer["pieces_per_quote_unit"] * rate
    sup = snap.idx["supplier"][offer["supplier_id"]]
    plant = snap.idx["plant"][offer["plant_id"]]
    hs = snap.idx["component"][offer["component_id"]]["hs_code"]
    trate, pol = tariff_rate(snap, sup["country_code"], plant["country_code"], hs, d(offer["import_date"]))
    tariff = price * trate
    return dict(price_inr=round(price, 4), freight_inr=offer["freight_per_piece_inr"], tariff_rate=trate, policy_id=pol,
                tariff_inr=round(tariff, 4), landed_inr=round(price + offer["freight_per_piece_inr"] + tariff, 4), fx_id=fx_id)


def capacity_state(snap: Snapshot, supplier_id: str, reserved: dict[str, int] | None = None) -> dict:
    c = snap.idx["capacity"].get(supplier_id)
    if not c:
        return dict(spare=0, as_of=None, stale=True, source=None)
    age = (snap.today - d(c["as_of"])).days
    return dict(spare=max(0, c["spare_pieces"] - (reserved or {}).get(supplier_id, 0)), as_of=c["as_of"],
                stale=age > STALE_CAPACITY_DAYS, source=c["capacity_id"], age_days=age)


def qualification_ok(snap: Snapshot, offer: dict) -> tuple[bool, str | None]:
    arrival = d(offer["expected_arrival_date"])
    found = [q for q in snap.t["qualifications"]
             if q["supplier_id"] == offer["supplier_id"] and q["component_id"] == offer["component_id"] and q["plant_id"] == offer["plant_id"]]
    for q in found:  # existence check - duplicate rows must not multiply anything
        if q["status"] == "APPROVED" and d(q["valid_from"]) <= arrival <= d(q["valid_until"]):
            return True, q["qualification_id"]
    return False, (found[0]["qualification_id"] if found else None)


def offer_blockers(snap: Snapshot, offer: dict, reserved: dict[str, int] | None = None) -> list[dict]:
    """Reasons an offer cannot be used at all (empty list = usable)."""
    b = []
    sup = snap.idx["supplier"][offer["supplier_id"]]
    if not sup["active"]:
        b.append(dict(rule="SUPPLIER_ACTIVE", detail=f"{sup['supplier_id']} inactive", source=sup["supplier_id"]))
    if d(offer["valid_until"]) < snap.today:
        b.append(dict(rule="QUOTE_VALID", detail=f"quote expired {offer['valid_until']}", source=offer["offer_id"]))
    ok, qid = qualification_ok(snap, offer)
    if not ok:
        b.append(dict(rule="QUALIFICATION", detail=f"no APPROVED qualification covering arrival {offer['expected_arrival_date']}", source=qid or offer["offer_id"]))
    if landed(snap, offer) is None:
        b.append(dict(rule="FX_UNIT", detail=f"no valid {offer['currency']}->INR rate on {snap.today}; clarification required", source=offer["offer_id"]))
    cap = capacity_state(snap, offer["supplier_id"], reserved)
    if cap["stale"]:
        b.append(dict(rule="CAPACITY_FRESH", detail=f"capacity evidence {cap['as_of']} older than {STALE_CAPACITY_DAYS} days; reconfirm", source=cap["source"]))
    return b


# ---------- baselines ----------
def incumbent_offer(snap: Snapshot, event_id: str, plant: str, comp: str) -> dict | None:
    pol = event_policy(snap, event_id)
    cands = [o for o in snap.t["supplier_offers"] if o["plant_id"] == plant and o["component_id"] == comp and o["mode"] == "REGULAR"
             and snap.idx["supplier"][o["supplier_id"]]["country_code"] == pol["origin_country"]]
    return sorted(cands, key=lambda o: o["offer_id"])[0] if cands else None


def round_up_order(qty: int, offer: dict) -> int:
    if qty <= 0:
        return 0
    q = ceil(qty / offer["order_multiple_pieces"]) * offer["order_multiple_pieces"]
    return max(q, offer["moq_pieces"])


def baselines(snap: Snapshot, event_id: str, shortages: dict[tuple[str, str], int]) -> dict:
    """pre_event = incumbent regular offer at zero tariff; disruption = identical buy at the new rate."""
    pre = dis = 0.0
    detail = []
    for (plant, comp), qty in sorted(shortages.items()):
        o = incumbent_offer(snap, event_id, plant, comp)
        if not o or qty <= 0:
            continue
        L = landed(snap, o)
        buy = round_up_order(qty, o)
        p0 = buy * (L["price_inr"] + L["freight_inr"])
        p1 = buy * L["landed_inr"]
        pre += p0
        dis += p1
        detail.append(dict(plant_id=plant, component_id=comp, offer_id=o["offer_id"], qty=buy, pre_event=round(p0, 2), disruption=round(p1, 2)))
    return dict(pre_event=round(pre, 2), disruption=round(dis, 2), detail=detail)


def shortages_by_comp(cov: list[dict]) -> dict[tuple[str, str], int]:
    s: dict = defaultdict(int)
    for r in cov:
        s[(r["plant_id"], r["component_id"])] += r["shortfall"]
    return dict(s)


def impact(snap: Snapshot, event_id: str) -> dict:
    """Trace policy -> components -> products -> open orders, with exposure."""
    comps = affected_components(snap, event_id)
    cov = coverage(snap, comps)
    orders = sorted({r["order_id"] for r in cov})
    prods = sorted({r["product_id"] for r in cov})
    sh = shortages_by_comp(cov)
    return dict(event_id=event_id, policy=event_policy(snap, event_id), components=comps, products=prods,
                open_orders=len(orders), orders=orders, gross_demand={f"{p}/{c}": sum(r["need"] for r in cov if (r["plant_id"], r["component_id"]) == (p, c)) for (p, c) in sh},
                shortages={f"{p}/{c}": q for (p, c), q in sh.items()}, coverage=cov)

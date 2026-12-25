import random, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pytest
from setuforge import calc, service, validator
from harness import scenarios as H

BASE = str(ROOT / "seed" / "setuforge_operations.db")
E = "EVT001"


@pytest.fixture(scope="module")
def snap():
    return calc.Snapshot.from_db(BASE)


def test_business_clock(snap):
    assert str(snap.today) == "2026-11-02"


def test_demand_matches_supplied_view(snap):
    import sqlite3
    view = {(r[0], r[1]): r[2] for r in sqlite3.connect(BASE).execute("select * from v_open_component_demand")}
    mine = {}
    for r in calc.demand_lines(snap):
        mine[(r["plant_id"], r["component_id"])] = mine.get((r["plant_id"], r["component_id"]), 0) + r["need"]
    assert mine == view


def test_worked_example_from_brief():
    offer = dict(currency="INR", price_per_quote_unit=12000, pieces_per_quote_unit=100, freight_per_piece_inr=8,
                 supplier_id="S01", plant_id="PL01", component_id="C01", import_date="2026-11-20")
    s = calc.Snapshot.from_db(BASE)
    L = calc.landed(s, offer)
    assert (L["price_inr"], L["tariff_inr"], L["landed_inr"]) == (120.0, 24.0, 152.0)


def test_tariff_uses_import_date_not_label(snap):
    assert calc.tariff_rate(snap, "CN", "IN", "8542", calc.d("2026-11-14"))[0] == 0.0
    assert calc.tariff_rate(snap, "CN", "IN", "8542", calc.d("2026-11-15"))[0] == 0.2
    assert calc.tariff_rate(snap, "IN", "IN", "8542", calc.d("2026-11-20"))[0] == 0.0


def test_base_plan_is_valid_and_optimal_not_worse_than_greedy(snap):
    a = service.propose(snap, E); g = service.propose(snap, E, method="greedy")
    assert a["plan"]["status"] == "OPTIMAL" and a["validation"]["status"] == "VALID"
    assert a["validation"]["total_cost"] <= g["validation"]["total_cost"]
    assert a["validation"]["extra_cost_vs_pre_event"] == 533000.0


def test_validator_rejects_hand_made_bad_plans(snap):
    cap = validator.evaluate(snap, E, [dict(offer_id="OF003", quantity_pieces=2600)])
    assert not cap["valid"] and "OFFER_CAP" in H.failed(cap)
    moq = validator.evaluate(snap, E, [dict(offer_id="OF001", quantity_pieces=150)])
    assert "MOQ_MULTIPLE" in H.failed(moq)
    neg = validator.evaluate(snap, E, [dict(offer_id="OF001", quantity_pieces=-100)])
    assert "QUANTITY" in H.failed(neg)


def test_same_offer_split_in_two_rows_is_one_purchase(snap):
    v = validator.evaluate(snap, E, [dict(offer_id="OF003", quantity_pieces=1500), dict(offer_id="OF003", quantity_pieces=1500)])
    assert "OFFER_CAP" in H.failed(v)  # 3000 > 2500


def test_reserved_capacity_is_respected(snap):
    r = service.propose(snap, E, reserved={"S02": 2500})
    assert all(a["offer_id"] != "OF003" for a in r["plan"]["allocations"])
    assert validator.evaluate(snap, E, r["plan"]["allocations"], {"S02": 2500})["status"] in ("VALID", "PARTIAL", "ESCALATE")


def test_exclude_supplier_preference(snap):
    r = service.propose(snap, E, exclude_suppliers=("S01",))
    assert all(snap.idx["offer"][a["offer_id"]]["supplier_id"] != "S01" for a in r["plan"]["allocations"])
    assert sum(r["validation"]["uncovered"].values()) > 0  # without S01, C01 cannot be fully covered
    assert r["validation"]["status"] == "PARTIAL"


@pytest.mark.parametrize("seed", range(8))
def test_planner_output_always_passes_validator_hard_rules(seed):
    """Invariant under random perturbation: whatever the solver returns has no hard-rule violation."""
    rnd = random.Random(seed)
    s = calc.Snapshot.from_db(BASE)
    for c in s.t["supplier_capacity"]:
        c["spare_pieces"] = int(c["spare_pieces"] * rnd.choice([0, 0.3, 0.6, 1.0]))
    for o in s.t["supplier_offers"]:
        o["order_multiple_pieces"] = rnd.choice([1, 50, 100, 250]); o["moq_pieces"] = rnd.choice([0, 100, 500])
    s._index()
    for method in ("cp_sat", "greedy"):
        r = service.propose(s, E, authority_limit=1e12, method=method)
        hard = [c for c in r["validation"]["checks"] if not c["ok"] and c["rule"] != "COVERAGE"]
        assert hard == [], (method, hard)


def test_cancelled_order_removed(snap):
    s, _ = H.load("SC19")
    assert "SO0001" not in {r["order_id"] for r in calc.demand_lines(s)}


@pytest.mark.parametrize("sc", sorted(H.CHECKS))
def test_scenario(sc):
    ok, actual, _ = H.CHECKS[sc]()
    assert ok, actual

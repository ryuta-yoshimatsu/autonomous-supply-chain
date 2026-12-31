import hashlib
import sys
import types

import pandas as pd
import pytest
from example import BAG, BEANS, WEEKS, order, planning_data, setup_matrix, supplier, work_centre

from supply_chain import inventory_policy, issues, mrp, purchasing
from supply_chain.late_production import LateProduction
from supply_chain.run import num, schema_of, to_rows
from supply_chain.scheduling import Scheduler


# --- basics ---
def test_values_are_cast_and_missing_ones_become_null():
    schema = schema_of(a="string", b="double", c="int", d="date")
    assert to_rows([{"a": 1, "b": "2", "c": 3.0, "d": "2026-01-05"}, {"b": float("nan"), "d": pd.NaT}], schema) == [
        ("1", 2.0, 3, WEEKS[0].date()), (None, None, None, None)]
    assert num(None, None) is None and num("x") == 0.0 and num("1.5") == 1.5


def test_issue_ids_stay_the_same():             # planner notes hang on them
    assert issues.issue_id("STOCKOUT", "M1", "1000") == hashlib.sha256(b"STOCKOUT|M1|1000|").hexdigest()
    assert issues.issue_id("LOW_FILL", "M1", None, "10") == hashlib.sha256(b"LOW_FILL|M1||10").hexdigest()


def test_alert_goes_to_the_role_even_if_a_person_took_over():
    issue = {"owner": "Buyer", "issue_type": "PO_MISMATCH", "title": "t", "detail": "d", "recommended_action": None}
    rows = issues.report_rows({"A": issue, "B": issue, "C": issue}, {"A": "Production Planner", "B": "Anna"})
    assert [r[:2] for r in rows] == [("A", "Production Planner"), ("B", "Buyer")]


def test_units():
    assert mrp.convert(2, "KG", "G") == (2000, False)
    assert mrp.convert(2, "KG", "L") == (2, True)


# --- material plan ---
def column(rows, item, name):
    return [r[name] for r in mrp.by_item(rows)[item]]


def test_plan_without_limits():
    rows, purchases = mrp.plan(planning_data())
    assert column(rows, BAG, "planned_order_receipt") == [0, 0, 100, 100, 100, 100]
    assert column(rows, BAG, "planned_order_release") == [0, 100, 100, 100, 100, 0]          # one week earlier
    assert column(rows, BEANS, "gross_requirement") == [0, 50, 50, 50, 50, 0]
    assert not purchases and not any(column(rows, BAG, "past_due"))


def test_policy_and_late_start():
    rows, _ = mrp.plan(planning_data(on_hand={BAG: 50.0, BEANS: 1000.0}, safety={BAG: 20.0}, order_up_to={BAG: 250.0}))
    assert column(rows, BAG, "planned_order_receipt")[0] == 300                               # 50 - 100 -> up to 250
    assert column(rows, BAG, "planned_order_release")[0] == 300 and all(column(rows, BAG, "past_due"))


def test_open_orders_count_from_their_due_week():
    rows, _ = mrp.plan(planning_data(on_hand={BAG: 200.0}, receipts={BEANS: [0, 0, 120.0, 0, 0, 0]}, receipt_uom={BEANS: "KG"}))
    assert column(rows, BEANS, "planned_order_receipt") == [0, 50, 0, 0, 30, 0]


FIXED = {BAG: {"start": [0, 100.0, 0, 0, 0, 0], "receipt": [0, 0, 100.0, 0, 0, 0]}}


def test_scheduled_production_is_not_planned_again():
    rows, _ = mrp.plan(planning_data(), fixed=FIXED, suppliers={})
    assert column(rows, BAG, "planned_order_receipt") == [0, 0, 100, 0, 0, 0]
    assert column(rows, BAG, "shortage_qty") == [0, 0, 0, 100, 200, 300]


def test_purchases_are_split_when_the_cheapest_supplier_is_full():
    data = planning_data(on_hand={BAG: 200.0})
    _, purchases = mrp.plan(data, fixed=FIXED, suppliers={BEANS: [supplier("CHEAP", price=1, capacity=30), supplier("OTHER", price=2)]})
    assert [(p["s"]["supplier"], p["qty"], p["arrival"], p["action"], p["split"]) for p in purchases] == [
        ("CHEAP", 30, 1, "RELEASE_NOW", True), ("OTHER", 20, 1, "RELEASE_NOW", True)]


def test_purchase_that_cannot_arrive_in_time_is_late():
    _, purchases = mrp.plan(planning_data(on_hand={BAG: 200.0}), fixed=FIXED, suppliers={BEANS: [supplier("SLOW", lead_weeks=3, moq=80)]})
    assert [(p["qty"], p["need"], p["arrival"], p["action"]) for p in purchases] == [(80, 1, 3, "LATE_SUPPLY")]


# --- inventory policy ---
def test_backtest_totals_for_safety_stock(monkeypatch):
    monkeypatch.setitem(sys.modules, "mmf_sa", types.SimpleNamespace(calibrate_intervals=None))
    from supply_chain.safety_stock import _backtest_totals
    rows = [("M1", "2026-01-05", [9, 1, 2], [9, 2, 2]), ("M1", "2026-01-05", [9, 3, 4], [9, 3, 6]),
            ("M1", "2026-01-12", [9, 1, 2], [9, 2, 2])]             # the second window has only one of the two channels
    backtest = pd.DataFrame(rows, columns=["item", "window", "forecast", "actual"])
    [(item, _, forecast, actual, *_)] = _backtest_totals(backtest, {"M1": 2}, skip=1, forecast_run="r")
    assert (item, forecast, actual) == ("M1", [4, 10], [5, 13])     # channels added up, first week skipped, running total


def test_order_up_to_level():
    inventory = pd.DataFrame([dict(material="M1", plant="1000", material_text="Beans", material_group="G", uom="KG", on_hand_qty=10.0,
                                   days_of_cover_actual=None, days_of_cover_effective=1.0, is_low_cover=True, is_stockout=False,
                                   is_overstock=False, as_of_date=None)])
    purchasing_twin = pd.DataFrame([dict(material="M1", plant="1000", supplier="V1", supplier_name="Farm", po_qty=5.0, open_po_qty=20.0,
                                         avg_lead_time_days=8.0)])
    production = pd.DataFrame(columns=["material", "plant", "avg_actual_lead_time_hours", "open_production_qty"])
    forecast = pd.DataFrame([dict(material="M1", plant="1000", period_start=w, forecast_qty=100.0) for w in WEEKS])
    (row,) = inventory_policy.build(inventory, purchasing_twin, production, forecast, {"M1|1000": [10.0, 20.0, 30.0]}, {"M1|1000": 52},
                                    service_level=0.95, review_weeks=1, moq=0.0, multiple=1.0)
    assert row["protection_weeks"] == 3                                                       # 2 weeks lead time + 1 review
    assert row["order_up_to_level"] == 330 and row["suggested_order_qty"] == 300              # 330 - 10 - 20
    (issue,) = inventory_policy.issues(inventory, [row])
    assert issue["issue_type"] == "LOW_COVER" and "PO of 300 KG to Farm" in issue["recommended_action"]


# --- schedule ---
def scheduler(pull_forward=1):
    return Scheduler(work_centre(), setup_matrix(), {i + 1: w.date() for i, w in enumerate(WEEKS)}, 5, 1.0, pull_forward)


def week_of(placed):
    return {o["schedule_order_id"]: (o["scheduled_week_index"], o["status"]) for o in placed}


def test_overload_is_pulled_forward_or_late():
    orders = [order(f"O{i}", due=2) for i in range(6)]                                         # 600 minutes, 500 per week
    placed, load = scheduler().run(orders)
    assert sorted(week_of(placed).values()) == [(1, "EARLY")] + [(2, "ON_TIME")] * 5
    assert load[1]["overload_minutes"] == 100
    placed, _ = scheduler(pull_forward=0).run([dict(o, release_week_index=2) for o in orders])
    assert sorted(week_of(placed).values()) == [(2, "ON_TIME")] * 5 + [(3, "LATE")]


def test_groups_follow_the_shortest_changeover():
    placed, _ = scheduler().run([order("O1", 1, 50, "A"), order("O2", 1, 50, "C"), order("O3", 1, 50, "B")])
    assert [o["setup_group"] for o in placed] == ["A", "B", "C"] and sum(o["setup_minutes_before"] for o in placed) == 20


LATE = [order(f"O{i}", due=2, release=2) for i in range(6)]                                    # one of them does not fit in week 2


def decision(**changes):
    return dict(dict(decision_id="7", option="EXPEDITE", label="Make them earlier", decided_by="someone", material=BAG[0], plant=BAG[1],
                     due_week_start="2026-01-12", accepted_week_start=None, qty=100.0,
                     moves=[dict(match="LATE", material=BAG[0], plant=BAG[1], week_start="2026-01-12", to_week_start="2026-01-05")]), **changes)


def test_planner_decision_is_applied():
    placed, _ = scheduler(0).run(LATE, [decision()])
    assert sorted(week_of(placed).values()) == [(1, "EARLY")] + [(2, "ON_TIME")] * 5
    assert [o["planner_decision_id"] for o in placed if o["planner_option"]] == ["7"]
    placed, _ = scheduler(0).run(LATE, [decision(option="DELAY", accepted_week_start="2026-01-19", moves=[])])
    assert [o["planner_option"] for o in placed if o["is_late"]] == ["DELAY"]


@pytest.mark.parametrize("changes", [dict(qty=50.0), dict(due_week_start="2026-01-19"),
                                     dict(option="DELAY", accepted_week_start="2026-01-12", moves=[])])
def test_planner_decision_that_no_longer_fits_is_ignored(changes):
    placed, _ = scheduler(0).run(LATE, [decision(**changes)])
    assert not any(o["planner_option"] for o in placed) and sum(o["is_late"] for o in placed) == 1


def test_planner_decision_for_a_full_week_is_ignored():
    placed, _ = scheduler(0).run(LATE + [order(f"F{i}", due=1) for i in range(5)], [decision()])
    assert not any(o["planner_option"] for o in placed)


# --- purchase orders and late production ---
def test_when_open_orders_are_needed():
    assert purchasing.weeks_needed(100, 0, [60, 60, 60, 60], [50, 200, 10]) == [1, 2, None]
    assert [purchasing.order_action(need, 2, 1) for need in (None, 1, 2, 3, 4)] == ["CANCEL_REVIEW", "EXPEDITE", "OK", "OK", "DEFER"]


@pytest.mark.parametrize("needed_in_week, delay", [(3, "not possible: Still short: Bag"), (4, "possible")])
def test_options_for_a_late_order(needed_in_week, delay):
    placed, _ = scheduler(0).run(LATE)
    schedule = pd.DataFrame(placed)
    fixed = mrp.fixed_from(schedule, 6)
    demand = [600.0 if w == needed_in_week else 0.0 for w in range(1, 7)]
    data = planning_data(demand={BAG: demand}, on_hand={BEANS: 1000.0})
    rows, purchases = mrp.plan(data, fixed=fixed, suppliers={})
    late = LateProduction(data, rows, purchases, schedule, fixed, {}, 0.0, 1.0, 5, "schedule")
    (issue,), accepted = late.issues()
    assert issue["title"] == "Decision needed: 1 of 6 Bag order(s) late on PACK" and not accepted
    assert f"1) Make them in week 1 (2026-01-05) (possible). 2) Accept week 3 (2026-01-19) ({delay})." in issue["recommended_action"]

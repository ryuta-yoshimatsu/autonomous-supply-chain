import hashlib
import json

import numpy as np
import pandas as pd
import pytest
from example import BAG, BEANS, WEEKS, order, planning_data, setup_matrix, supplier, work_centre

from supply_chain import inventory_policy, issues, mrp, plan_versions, purchasing, safety_stock, scheduling, what_if
from supply_chain.late_production import LateProduction
from supply_chain.run import most_specific, num, schema_of, to_rows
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
def test_backtest_totals_for_safety_stock():
    rows = [("M1", "2026-01-05", [9, 1, 2], [9, 2, 2]), ("M1", "2026-01-05", [9, 3, 4], [9, 3, 6]),
            ("M1", "2026-01-12", [9, 1, 2], [9, 2, 2])]             # the second window has only one of the two channels
    backtest = pd.DataFrame(rows, columns=["item", "window", "forecast", "actual"])
    forecast, actual = safety_stock.running_totals(backtest, {"M1": 2}, skip=1).totals["M1"]
    assert (forecast.tolist(), actual.tolist()) == ([[4, 10]], [[5, 13]])     # channels added up, first week skipped, running total


def past(errors, weeks=3):
    """A backtest with a forecast of 100 per week; the errors fall into the last week."""
    forecast = np.tile(np.arange(1, weeks + 1) * 100.0, (len(errors), 1))
    actual = forecast.copy()
    actual[:, -1] += errors
    return forecast, actual


def test_fill_rate_is_a_share_of_the_quantity():
    backtest = safety_stock.Backtest({"M1": past([0.0] * 18 + [50.0, 150.0])})                  # 200 too much on 2,200 demanded
    assert backtest.fill_rate("M1", 3, 1, 0.0) == pytest.approx(1 - 200 / 2200)
    assert backtest.fill_rate("M1", 3, 1, 50.0) == pytest.approx(1 - 100 / 2200)
    assert [backtest.windows_short("M1", 3, s) for s in (0.0, 50.0, 150.0)] == [2, 1, 0]


def test_what_was_short_before_is_not_counted_twice():
    forecast, actual = past([0.0] * 20)
    backtest = safety_stock.Backtest({"M1": (forecast - 150.0, actual)})                       # short by 150 after 3 weeks, by 50 after 2
    assert backtest.fill_rate("M1", 3, 1, 0.0) == pytest.approx(0.0)                            # nothing left for the third week
    assert backtest.fill_rate("M1", 3, 2, 0.0) == pytest.approx(1 - 150 / 200)


def test_safety_stock_is_the_smallest_that_reaches_the_target():
    backtest = safety_stock.Backtest({"M1": past([0.0] * 18 + [50.0, 150.0]), "NEW": past([500.0])})
    stock, own = backtest.needed("M1", 3, 1, 0.97, expected=300.0)
    assert own and stock == pytest.approx(84) and backtest.fill_rate("M1", 3, 1, stock) == pytest.approx(0.97)    # 66 of 2,200 short
    assert backtest.needed("M1", 3, 1, 0.90, 300.0) == (0.0, True)                              # the forecast alone is good enough
    assert backtest.needed("NEW", 3, 1, 0.97, 600.0) == (pytest.approx(168), False)             # 28% of demand, like the others
    with pytest.raises(AssertionError, match="longer than the backtest"):
        backtest.needed("M1", 4, 1, 0.97, 300.0)


def test_most_specific_value_wins():
    items = pd.DataFrame([dict(material=m, plant="1000", material_group=g) for m, g in (("M1", "COFFEE"), ("M2", "COFFEE"), ("M3", "CAKE"))])
    values = [("GLOBAL", None, 0.9), ("PLANT", "2000", 0.5), ("MATERIAL_GROUP", "COFFEE", 0.98), ("MATERIAL_GROUP", "COFFEE", 0.99), ("MATERIAL", "M2", 0.95)]
    assert list(most_specific(values, items, 0.8).values()) == [0.99, 0.95, 0.9]
    assert set(most_specific([], items, 0.8).values()) == {0.8}


def test_order_up_to_level():
    inventory = pd.DataFrame([dict(material="M1", plant="1000", material_text="Beans", material_group="G", uom="KG", on_hand_qty=10.0,
                                   days_of_cover_actual=None, days_of_cover_effective=1.0, is_low_cover=True, is_stockout=False,
                                   is_overstock=False, as_of_date=None)])
    purchasing_twin = pd.DataFrame([dict(material="M1", plant="1000", supplier="V1", supplier_name="Farm", po_qty=5.0, open_po_qty=20.0,
                                         avg_lead_time_days=8.0)])
    production = pd.DataFrame(columns=["material", "plant", "avg_actual_lead_time_hours", "open_production_qty"])
    forecast = pd.DataFrame([dict(material="M1", plant="1000", period_start=w, forecast_qty=100.0) for w in WEEKS])
    (row,) = inventory_policy.build(inventory, purchasing_twin, production, forecast, safety_stock.Backtest({"M1|1000": past([30.0] * 20)}),
                                    targets={("M1", "1000"): 0.999999}, review_weeks=1, moq=0.0, multiple=1.0)
    assert row["protection_weeks"] == 3                                                       # 2 weeks lead time + 1 review
    assert row["order_up_to_level"] == pytest.approx(330, abs=0.01) and round(row["suggested_order_qty"]) == 300              # 330 - 10 - 20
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


# --- what-if ---
SHUTDOWN = '[{"type": "supplier_shutdown", "supplier": "FARM", "from_week": 2, "to_week": 3}]'
MACHINE = '[{"type": "machine_down", "work_centre": "PACK", "from_week": 2, "to_week": 2}]'


def test_a_closed_supplier_delivers_nothing_in_those_weeks():
    data = planning_data(demand={BAG: [0.0] * 6}, on_hand={}, receipts={BEANS: [0.0, 40.0, 0.0, 0.0, 0.0, 0.0]},
                         po_lines={BEANS: [dict(po_number="1", po_item="1", supplier="FARM", due_idx=1, qty=40.0, uom="KG")]})
    moved = mrp.close_suppliers(data, what_if.closed_suppliers(what_if.parse(SHUTDOWN, 6)))
    assert moved == [(BEANS, "FARM", 2, 4, 40.0, "KG")]                                        # the open order comes after the shutdown
    assert data.receipts[BEANS] == [0.0, 0.0, 0.0, 40.0, 0.0, 0.0]
    fixed = {BAG: {"start": [0.0, 0.0, 200.0, 0.0, 0.0, 0.0], "receipt": [0.0] * 6}}           # needs 100 kg in week 3
    _, purchases = mrp.plan(data, 0, 1, fixed, {BEANS: [supplier("FARM", 0)]})
    assert [(p["arrival"] + 1, p["qty"]) for p in purchases] == [(1, 100.0)]                   # bought before it closes
    _, purchases = mrp.plan(data, 0, 1, fixed, {BEANS: [supplier("FARM", 0, price=1.0), supplier("OTHER", 2, price=9.0)]})
    assert [(p["s"]["supplier"], p["arrival"] + 1) for p in purchases] == [("OTHER", 3)]       # or from someone else, in time


def test_an_open_order_can_fall_out_of_the_plan():
    data = planning_data(receipts={BEANS: [0.0] * 5 + [40.0]},
                         po_lines={BEANS: [dict(po_number="1", po_item="1", supplier="FARM", due_idx=5, qty=40.0, uom="KG")]})
    assert mrp.close_suppliers(data, {"FARM": {6}}) == [(BEANS, "FARM", 6, None, 40.0, "KG")]
    assert data.receipts[BEANS] == [0.0] * 6 and data.po_lines[BEANS] == []


def test_nothing_runs_while_a_machine_is_down():
    orders = [order(f"O{i}", due=2) for i in range(6)]
    down = what_if.machines_down(what_if.parse(MACHINE, 6))
    s = Scheduler(work_centre(), setup_matrix(), {i + 1: w.date() for i, w in enumerate(WEEKS)}, 5, 1.0, 1, down)
    placed, load = s.run(orders)
    assert sorted(week_of(placed).values()) == [(1, "EARLY")] * 5 + [(3, "LATE")]               # week 1 takes 5 orders, week 2 none
    assert load[1]["available_minutes"] == 0 and load[1]["scheduled_minutes"] == 0
    (issue,) = scheduling.overload_issues(placed, load, 1.0, "t", None)
    assert issue["severity"] == "HIGH" and "W2 no capacity" in issue["detail"] and issue["metric_value"] is None


def test_late_orders_are_not_offered_a_week_when_the_machine_is_down():
    placed, _ = scheduler(0).run(LATE)
    schedule = pd.DataFrame(placed)
    data = planning_data(demand={BAG: [0.0] * 5 + [600.0]}, on_hand={BEANS: 1000.0})
    fixed = mrp.fixed_from(schedule, 6)
    rows, purchases = mrp.plan(data, 0, 1, fixed, {})
    options = lambda down: json.loads(LateProduction(data, rows, purchases, schedule, fixed, {}, 0, 1, 5, "t", down).issues()[0][0]["attrs_json"])["options"]
    assert options(())[0]["possible"] and not options({("PACK", 1)})[0]["possible"]


@pytest.mark.parametrize("text, message", [
    ('[{"type": "earthquake"}]', "unknown change"),
    ('{"type": "service_level", "value": 0.9}', "must be a list"),
    ('[{"type": "service_level", "value": 98}]', "between 0.5 and 1"),
    ('[{"type": "service_level", "value": 0.9}, {"type": "service_level", "value": 0.8}]', "only one"),
    ('[{"type": "service_level", "value": 0.9, "item": "TEA"}]', "unknown item"),
    ('[{"type": "machine_down", "work_centre": "PACK", "from_week": 3, "to_week": 2}]', "weeks must be"),
    ('[{"type": "machine_down", "work_centre": "PACK", "from_week": 1, "to_week": 7}]', "from 1 to 6"),
    ('[{"type": "machine_down", "work_centre": "OVEN", "from_week": 1, "to_week": 1}]', "Known: PACK"),
    ('[{"type": "supplier_shutdown", "supplier": "FARM", "from_week": 1}]', "exactly these fields")])
def test_wrong_changes_are_refused(text, message):
    with pytest.raises(ValueError, match=message):
        what_if.parse(text, 6, {"FARM"}, {"PACK"}, {"COFFEE", "M1"})


def test_new_targets_for_all_a_group_or_one_material():
    changes = what_if.parse('[{"type": "service_level", "value": 0.9, "item": "M1"}, {"type": "service_level", "value": 0.8},'
                            ' {"type": "service_level", "value": 0.85, "item": "COFFEE"}]', 6, items={"COFFEE", "M1"})
    groups = {"M1": "COFFEE", "M2": "COFFEE", "M3": "CAKE"}
    targets = {(m, "1000"): 0.99 for m in groups}
    assert list(what_if.new_targets(changes, targets, groups).values()) == [0.9, 0.85, 0.8]
    assert what_if.new_targets([], targets, groups) == targets


def test_a_supplier_without_deliveries_is_reported():
    plan = pd.DataFrame([dict(week_index=2, supplier_allocations=[dict(supplier="FARM")]), dict(week_index=3, supplier_allocations=None)])
    orders = pd.DataFrame([dict(supplier="MILL", due_date="2026-01-20"), dict(supplier="OLD", due_date="2025-12-01")])
    close = lambda s, week: [dict(type="supplier_shutdown", supplier=s, from_week=week, to_week=week)]
    weeks = [str(w.date()) for w in WEEKS]
    found = {(s, w) for s in ("FARM", "MILL", "OLD") for w in range(1, 5) if not what_if.without_deliveries(close(s, w), plan, orders, weeks)}
    assert found == {("FARM", 2), ("MILL", 3), ("OLD", 1)}


def test_a_machine_without_orders_is_reported():
    schedule = pd.DataFrame([dict(work_centre="PACK", scheduled_week_index=2), dict(work_centre="ROASTER", scheduled_week_index=3)])
    down = lambda machine, first, last: [dict(type="machine_down", work_centre=machine, from_week=first, to_week=last)]
    assert what_if.without_orders(down("PACK", 3, 4), schedule) == ["PACK"]
    assert what_if.without_orders(down("PACK", 1, 2) + [dict(type="service_level", value=0.9)], schedule) == []


def test_a_supplier_that_steps_in_without_a_known_limit_is_reported():
    twin = pd.DataFrame([dict(supplier_name="Farm", material_text="Milk", weekly_capacity=None),
                         dict(supplier_name="Mill", material_text="Milk", weekly_capacity=50.0)])
    bought = lambda supplier, before, after: dict(supplier=supplier, item="Milk", qty_before=before, qty_after=after)
    found = lambda *purchases: what_if.without_limit(dict(purchases=list(purchases)), twin)
    assert found(bought("Farm", 0.0, 10.0), bought("Mill", 0.0, 10.0)) == ["Farm"]
    assert found(bought("Farm", 10.0, 0.0)) == []                      # it delivers less, so its limit does not matter


def test_new_and_solved_shortages_are_told_apart():
    before, after = dict(snapshot(), short={("Beans", "G"): {1: 50.0, 2: 80.0}}), dict(snapshot(), short={("Beans", "G"): {1: 50.0, 4: 20.0}})
    assert what_if.report(before, after, what_if.compare(before, after))[1:] == [
        "Beans: short in week 4, up to 20 G (current plan: short in weeks 1, 2)", "Beans: less or no longer short in week 2"]


def test_a_purchase_that_only_moves_is_a_difference():
    bought = lambda weeks: {("Lids", "Farm", "EA"): {"qty": 30.0, "value": 3.0, "late": 0.0, "weeks": weeks}}
    before, after = dict(snapshot(), bought=bought({3: 10.0, 4: 20.0})), dict(snapshot(), bought=bought({2: 20.0, 3: 10.0}))
    assert what_if.report(before, after, what_if.compare(before, after))[1:] == [
        "Lids from Farm: 30 EA in total (+0); more arrives in week 2, less arrives in week 4"]


def test_late_purchases_are_only_mentioned_when_that_changed():
    bought = lambda qty, late: dict(snapshot(), bought={("Milk", "Farm", "ML"): {"qty": qty, "value": 3.0, "late": late, "weeks": {2: qty}}})
    lines = lambda before, after: what_if.report(before, after, what_if.compare(before, after))[1]
    assert "too late" not in lines(bought(50.0, 40.0), bought(90.0, 40.0))
    assert lines(bought(50.0, 0.0), bought(90.0, 40.0)).endswith("; 40 arrives too late (current plan 0)")


def snapshot(shortage=0.0, qty=10.0, safety=5.0, late=False):
    plan = pd.DataFrame([dict(material="B", plant="1000", material_text="Beans", planning_uom="G", week_index=2, shortage_qty=shortage,
                              supplier_allocations=[dict(supplier="S", supplier_name="Farm", qty=qty * 1000, uom="G", is_late=False)])])
    schedule = pd.DataFrame([dict(material_text="Bag", work_centre="PACK", is_late=late, status="LATE", days_late=2.0)])
    policy = pd.DataFrame([dict(material_text="Bag", in_scope=True, safety_stock=safety)])
    return what_if.snapshot(plan, schedule, policy, {("S", "B", "1000"): (3.0, "KG")})


def test_comparison_shows_what_changed_and_only_that():
    same = what_if.compare(snapshot(), snapshot())
    assert not any(same.values()) and what_if.report(snapshot(), snapshot(), same) == ["No difference to the current plan."]
    before, after = snapshot(), snapshot(shortage=700.0, qty=20.0, safety=8.0, late=True)
    assert what_if.report(before, after, what_if.compare(before, after), "GBP") == [
        "Items short: 1 (current plan 0). Late orders: 1 (current plan 0). Planned purchases: 60 GBP (+30).",   # 20 kg at 3 per kg
        "Beans: short in week 2, up to 700 G (not short in the current plan)",
        "Bag on PACK: 1 late order(s), 0 in the current plan, up to 2.0 days",
        "Beans from Farm: 20,000 G in total (+10,000); more arrives in week 2",
        "Safety stock Bag: 8 (+3)"]


# --- plan versions ---
def plan_tables(base="u1"):
    row = lambda kind, run_id, week, **more: {**dict.fromkeys(["base_mrp_refresh_id", "schedule_refresh_id", "supplier_allocations"]),
        "pass": kind, "refresh_id": run_id, "material": "B", "plant": "1000", "material_text": "Beans", "material_type": "ROH",
        "order_type": "PURCHASE", "week_index": week, "week_start": WEEKS[week - 1].date(), "gross_requirement": 5.0, "projected_on_hand": None,
        "planned_order_receipt": 5.0, "planned_order_release": 5.0, "planning_uom": "KG", "primary_supplier": "S", "past_due": False,
        "uom_mismatch": False, "shortage_qty": 0.0, "generated_at": WEEKS[0], **more}
    plans = pd.DataFrame([row("unconstrained", "u1", 1), row("unconstrained", "u1", 2),
                          row("feasible", "f1", 1, base_mrp_refresh_id=base, schedule_refresh_id="s1", shortage_qty=2.0,
                              supplier_allocations=[{"action": "NEW_PO"}])])
    order = lambda due, placed, late: dict(material="BAG", plant="1000", material_text="Bag", material_type="FERT", uom="EA", work_centre="PACK",
                                          order_qty=100.0, due_week_index=due, scheduled_week_index=placed, is_late=late, setup_minutes_before=0.0,
                                          planner_decision_id=None, mrp_refresh_id="u1", refresh_id="s1", generated_at=WEEKS[0])
    schedule = pd.DataFrame([order(1, 1.0, False), order(1, 2.0, True), order(2, None, True)])
    problems = pd.DataFrame([dict(issue_type="CAPACITY_OVERLOAD", entity_id="PACK", attrs_json=json.dumps(
        {"weeks": [dict(required_load_pct=120.0, overload_minutes=20.0), dict(required_load_pct=None, overload_minutes=5.0)]}))])
    return plans, schedule, problems


def test_a_run_becomes_a_supply_and_a_production_version():
    versions = plan_versions.versions(*plan_tables())
    supply, production = versions["SUPPLY"], versions["PRODUCTION"]
    assert (supply["engine"], supply["run_id"], len(supply["lines"])) == ("mrp_capacity_pass", "f1", 1)
    assert supply["summary"]["shortage_items"] == 1 and supply["summary"]["planned_purchases_by_action"] == {"NEW_PO": 1}
    assert [(x["week_index"], x["gross_requirement"], x["planned_receipt"], x["past_due"]) for x in production["lines"]] == [
        (1, 200.0, 100.0, False), (2, 100.0, 100.0, True)]
    assert production["summary"]["unscheduled_orders"] == 1
    assert production["summary"]["by_work_centre"]["PACK"]["peak_required_load_pct"] == 120.0


def test_an_outdated_feasible_plan_is_not_used():
    supply = plan_versions.versions(*plan_tables(base="older"))["SUPPLY"]
    assert (supply["engine"], supply["run_id"], len(supply["lines"])) == ("mrp", "u1", 2)

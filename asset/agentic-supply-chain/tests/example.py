"""A small roastery: coffee bags (finished good) made from beans, planned over 6 weeks."""

import pandas as pd

from supply_chain.mrp import PlanningData

BAG, BEANS = ("BAG", "1000"), ("BEANS", "1000")
WEEKS = [pd.Timestamp("2026-01-05") + pd.Timedelta(weeks=i) for i in range(6)]
MINUTES_PER_DAY = 100


def planning_data(**changes):
    values = dict(
        weeks=WEEKS,
        nodes={BAG: dict(type="FERT", text="Bag", group=None, uom="EA"), BEANS: dict(type="ROH", text="Beans", group=None, uom="KG")},
        edges=[(BAG, BEANS, 0.5, 0.0)],
        demand={BAG: [100.0] * 6}, on_hand={BAG: 200.0, BEANS: 1000.0}, stock_uom={BAG: "EA", BEANS: "KG"})
    return PlanningData(**{**values, **changes})


def work_centre():
    return pd.DataFrame([dict(wc="PACK", wc_name="Packing", plant="1000", eff_daily_min=float(MINUTES_PER_DAY), shift_start_s=8 * 3600,
                              shift_end_s=16 * 3600, break_s=0, aznor=1)])


def setup_matrix():
    return pd.DataFrame([dict(wc="PACK", f=a, t=b, m=m) for a, b, m in
                         [("A", "B", 10.0), ("B", "A", 10.0), ("A", "C", 50.0), ("C", "A", 50.0), ("B", "C", 10.0), ("C", "B", 10.0)]])


def order(name, due, minutes=100.0, group="A", release=1, item=BAG, qty=100.0):
    return dict(schedule_order_id=name, work_centre="PACK", material=item[0], plant=item[1], material_text="Bag", material_type="FERT",
                setup_group=group, order_qty=qty, uom="EA", base_qty=100.0, run_minutes=minutes, mrp_receipt_week_index=due + 1,
                mrp_past_due=False, due_week_index=due, release_week_index=release)


def supplier(name, lead_weeks=1, price=1.0, capacity=None, moq=0.0, multiple=0.0):
    return dict(supplier=name, name=name, lead_weeks=lead_weeks, price=price, capacity=capacity, moq=moq, multiple=multiple, uom="KG")

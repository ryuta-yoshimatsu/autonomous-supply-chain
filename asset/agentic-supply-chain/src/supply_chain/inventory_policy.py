"""Inventory policy: how much stock each item with its own sales demand needs, and what to order now.

order-up-to level = forecast demand + safety stock, both over the lead time plus the time until the next review.
The safety stock follows from the fill rate target of the item (`safety_stock.py`).
"""

import math

import pandas as pd

from .mrp import round_mult
from .run import num, schema_of, to_rows

DEPENDENT_NOTE = ("Dependent demand - planned by MRP (net requirements from a BOM explosion of the "
                  "finished-goods plan), not a reorder point. Pending the MRP engine.")


def _messages(name, uom, mode, supplier, position, demand, safety, target, weeks, order_qty, days_cover, goal, own_backtest):
    """The three texts of a policy row: reorder, overstock and a neutral one."""
    order, to = ("production order", "") if mode == "PRODUCTION" else ("PO", f" to {supplier}")
    if order_qty > 0:
        note = "" if own_backtest else "insufficient calibration; "
        reorder = (f"Below target: position {position:,.0f} < order-up-to S*={target:,.0f} "
                   f"(forecast demand {demand:,.0f} + safety {safety:,.0f} over P={weeks}w). "
                   f"Suggest {order} of {order_qty:,.0f} {uom}" + (to or " (production/MRP scheduling)") + f" [{note}fill rate target {goal}].")
    else:
        reorder = (f"OK: position {position:,.0f} >= order-up-to S*={target:,.0f} (P={weeks}w, fill rate target {goal}); no {order} needed.")
    overstock = (f"Overstock: position {position:,.0f} exceeds order-up-to S*={target:,.0f} by {position - target:,.0f} {uom}"
                 + (f" ({days_cover:,.0f}d cover)" if days_cover is not None else "") + f". Defer/reduce {order}{to}.")
    generic = (f"Inventory policy for {name}: S*={target:,.0f} {uom} (P={weeks}w, fill rate target {goal}, "
               f"position {position:,.0f}); suggested {order} {order_qty:,.0f}.")
    return dict(action_reorder=reorder, action_overstock=overstock, action_generic=generic)


def build(inventory, purchasing, production, forecast, backtest, targets, review_weeks, moq, multiple):
    """One policy row per stocked item. The first four arguments are pandas frames of the twins, `backtest` comes from
    `safety_stock.load`, `targets` is (material, plant) -> fill rate target."""
    # Main supplier = largest purchase volume (strong assumption: one source per item). Open orders count for all suppliers.
    main = purchasing.sort_values("po_qty", ascending=False).groupby(["material", "plant"], as_index=False).first()
    main = {(r.material, r.plant): r for r in main.itertuples()}
    open_po = purchasing.groupby(["material", "plant"])["open_po_qty"].sum().to_dict()
    produced = {(r.material, r.plant): r for r in production.itertuples()}
    per_week = forecast.groupby(["material", "plant", "period_start"], as_index=False)["forecast_qty"].sum()
    demand = {k: g.sort_values("period_start")["forecast_qty"].tolist() for k, g in per_week.groupby(["material", "plant"])}

    rows = []
    for r in inventory.itertuples():
        k, on_hand, days_cover = (r.material, r.plant), num(r.on_hand_qty), num(r.days_of_cover_actual, None)
        row = dict(material=r.material, plant=r.plant, material_text=r.material_text, material_group=r.material_group, uom=r.uom,
                   on_hand_qty=on_hand, days_of_cover_actual=days_cover, is_low_cover=bool(r.is_low_cover),
                   is_stockout=bool(r.is_stockout), is_overstock=bool(r.is_overstock))
        if k not in demand:                                           # only used in production: planned by MRP
            rows.append(dict(row, in_scope=False, replenishment_mode="MRP_DEPENDENT", demand_source="DEPENDENT", on_order_qty=0.0,
                             inventory_position=on_hand, calibration_method="NA_DEPENDENT", n_calibration=0,
                             action_reorder=DEPENDENT_NOTE, action_overstock=DEPENDENT_NOTE, action_generic=DEPENDENT_NOTE))
            continue

        mode, source, days, on_order, supplier, supplier_name = "PO", "DEFAULT", None, 0.0, None, None
        if k in produced:
            mode = source = "PRODUCTION"
            hours = num(produced[k].avg_actual_lead_time_hours, None)
            days, on_order = None if hours is None else hours / 24.0, num(produced[k].open_production_qty)
        elif k in main:
            source, days, on_order = "SUPPLIER", num(main[k].avg_lead_time_days, None), num(open_po.get(k))
            supplier, supplier_name = main[k].supplier, main[k].supplier_name

        weeks = max(1, math.ceil((days if days is not None else 7.0) / 7.0)) + review_weeks
        item = f"{r.material}|{r.plant}"
        expected, goal = float(sum(demand[k][:weeks])), targets[k]
        safety, own_backtest = backtest.needed(item, weeks, review_weeks, goal, expected)
        position, target = on_hand + on_order, expected + safety
        missing = target - position
        order_qty = max(round_mult(missing, multiple), moq) if missing > 0 else 0.0
        rows.append(dict(
            row, in_scope=True, replenishment_mode=mode, demand_source="INDEPENDENT_FORECAST",
            primary_supplier=supplier, primary_supplier_name=supplier_name, lead_time_days=days, lead_time_source=source,
            protection_weeks=weeks, mu_lead_time_demand=expected, on_order_qty=on_order, inventory_position=position,
            safety_stock=safety, order_up_to_level=target, suggested_order_qty=order_qty,
            fill_rate_target=goal, backtest_windows_short=backtest.windows_short(item, weeks, safety) if own_backtest else None,
            calibration_method="BACKTEST_FILL_RATE" if own_backtest else "MEDIAN_OF_OTHERS",
            n_calibration=backtest.windows(item), insufficient_calibration=not own_backtest,
            **_messages(r.material_text, r.uom, mode, supplier_name or supplier, position, expected, safety, target, weeks,
                        order_qty, days_cover, f"{goal * 100:g}%", own_backtest)))
    return rows


SCHEMA = schema_of(
    material="string", plant="string", material_text="string", material_group="string", uom="string", in_scope="boolean",
    replenishment_mode="string", primary_supplier="string", primary_supplier_name="string", lead_time_days="double",
    lead_time_source="string", protection_weeks="int", mu_lead_time_demand="double", demand_source="string", on_hand_qty="double",
    on_order_qty="double", inventory_position="double", safety_stock="double", order_up_to_level="double",
    suggested_order_qty="double", fill_rate_target="double", backtest_windows_short="int", calibration_method="string", n_calibration="int",
    insufficient_calibration="boolean", days_of_cover_actual="double", is_low_cover="boolean", is_stockout="boolean",
    is_overstock="boolean", action_reorder="string", action_overstock="string", action_generic="string")
COMMENT = ("Inventory order-up-to policy per material x plant, scoped to independent (sales) demand. Safety stock = smallest "
           "stock that reached the fill rate target of the item in the forecast backtest; dependent-demand items flagged MRP_DEPENDENT.")
COLUMNS = {
    "safety_stock": "Smallest extra stock that reached fill_rate_target in the backtest",
    "order_up_to_level": "Forecast demand until the next delivery (mu_lead_time_demand) plus safety_stock",
    "protection_weeks": "Weeks the stock has to last: lead time plus the time until the next review",
    "fill_rate_target": "Share of the demanded quantity to deliver from stock (planning_config, most specific value). NULL: no own sales demand",
    "backtest_windows_short": "In how many of the n_calibration backtest windows the safety stock would not have been enough",
    "n_calibration": "Number of backtest windows, one per week",
    "calibration_method": "BACKTEST_FILL_RATE | MEDIAN_OF_OTHERS (too few windows of its own) | NA_DEPENDENT",
}


def save(run, rows):
    run.save(run.spark.createDataFrame(to_rows(rows, SCHEMA), SCHEMA), "inventory_policy", COMMENT, COLUMNS)


def issues(inventory, rows):
    """STOCKOUT, LOW_COVER and OVERSTOCK as flagged by the inventory twin, with the policy's message as recommended action."""
    policy, found = {(r["material"], r["plant"]): r for r in rows}, []
    flag = lambda v: not pd.isna(v) and bool(v)
    for r in inventory.itertuples():
        days = num(r.days_of_cover_effective, None)
        cover, stock = "n/a" if days is None else f"{days:.1f}", f"on_hand={num(r.on_hand_qty):.0f}, "
        texts = policy.get((r.material, r.plant), {})

        def add(issue_type, severity, label, detail, action, threshold=None):
            found.append(dict(
                issue_type=issue_type, function="INVENTORY", severity=severity, entity_type="MATERIAL", entity_id=r.material,
                entity_label=r.material_text, plant=r.plant, title=f"{label}: {r.material_text} @ plant {r.plant}", detail=detail,
                metric_value=days, threshold_value=threshold, recommended_action=texts.get(action), owner="Inventory Planner",
                source_table="inventory_twin_current", as_of_date=r.as_of_date))
        if flag(r.is_stockout):
            add("STOCKOUT", "HIGH", "Stockout", f"{stock}days_cover={cover}", "action_reorder", 0.0)
        elif flag(r.is_low_cover):
            add("LOW_COVER", "MEDIUM", "Low cover", f"days_cover={cover}", "action_reorder")
        if flag(r.is_overstock):
            add("OVERSTOCK", "LOW", "Overstock", f"{stock}days_cover={cover}", "action_overstock")
    return found

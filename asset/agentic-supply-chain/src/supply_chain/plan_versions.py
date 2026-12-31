"""Turns the planning tables into plan versions for the plan store: one `SUPPLY` and one `PRODUCTION` version per run (15 and 19)."""

import json

import pandas as pd

KEY = ["material", "plant"]


def _number(x):
    return None if pd.isna(x) else float(x)


def _attrs(issues, issue_type):
    """[(entity_id, details)] of one issue type: purchase order messages, or the weekly load of a work centre."""
    rows = issues[(issues["issue_type"] == issue_type) & issues["attrs_json"].notna()]
    return [(r.entity_id, json.loads(r.attrs_json)) for r in rows.itertuples()]


def supply(plans, issues):
    """The feasible plan (14) if it is built on the current plan of 12, else the plan without limits."""
    unconstrained, feasible = plans[plans["pass"] == "unconstrained"], plans[plans["pass"] == "feasible"]
    assert len(unconstrained), "mrp_plan is empty: run 12 first"
    use_feasible = len(feasible) > 0 and (feasible["base_mrp_refresh_id"] == unconstrained["refresh_id"].iloc[0]).all()
    if len(feasible) and not use_feasible:
        print("the feasible plan is outdated (built on another plan of 12): loading the plan without limits")
    mrp = feasible if use_feasible else unconstrained
    assert mrp["refresh_id"].nunique() == 1, "expected one run in mrp_plan"
    summary = {
        "source": f"mrp_plan ({mrp['pass'].iloc[0]})",
        "items": int(mrp[KEY].drop_duplicates().shape[0]),
        "rows": int(len(mrp)),
        "planned_release_by_order_type": {k: round(float(v), 2) for k, v in mrp.groupby("order_type")["planned_order_release"].sum().items()},
        "past_due_items": int(mrp.loc[mrp["past_due"].fillna(False).astype(bool), KEY].drop_duplicates().shape[0]),
        "uom_mismatch_items": int(mrp.loc[mrp["uom_mismatch"].fillna(False).astype(bool), "material"].nunique()),
        "mrp_generated_at": str(mrp["generated_at"].max()),
    }
    if use_feasible:
        messages = pd.DataFrame([a for _, a in _attrs(issues, "PO_MISMATCH")], columns=["order_kind", "action", "changed_by_capacity"])
        planned = {}
        for allocations in mrp["supplier_allocations"].dropna():
            for a in allocations:
                planned[a["action"]] = planned.get(a["action"], 0) + 1
        summary.update({
            "shortage_items": int(mrp.loc[mrp["shortage_qty"] > 0, "material"].nunique()),
            "po_mismatches": {f"{k[0]}:{k[1]}": int(v) for k, v in messages.groupby(["order_kind", "action"]).size().items()},
            "po_mismatches_changed_by_capacity": int(messages["changed_by_capacity"].fillna(False).astype(bool).sum()),
            "planned_purchases_by_action": planned,
            "base_mrp_refresh_id": str(mrp["base_mrp_refresh_id"].iloc[0]),
            "schedule_refresh_id": str(mrp["schedule_refresh_id"].iloc[0]),
        })
    lines = [dict(
        material=r.material, plant=r.plant, material_text=r.material_text, material_type=r.material_type, order_type=r.order_type,
        week_index=int(r.week_index), week_start=r.week_start, gross_requirement=_number(r.gross_requirement),
        projected_on_hand=_number(r.projected_on_hand), planned_receipt=_number(r.planned_order_receipt) or 0.0,
        planned_release=_number(r.planned_order_release) or 0.0, planning_uom=r.planning_uom, primary_supplier=r.primary_supplier,
        past_due=bool(r.past_due)) for r in mrp.itertuples()]
    return dict(engine="mrp_capacity_pass" if use_feasible else "mrp", run_id=mrp["refresh_id"].iloc[0], summary=summary, lines=lines,
                label=f"{'Capacity-feasible MRP' if use_feasible else 'MRP baseline'} {mrp['generated_at'].max():%Y-%m-%d}",
                horizon_start=mrp["week_start"].min(), horizon_weeks=int(mrp["week_index"].max()), source=summary["source"])


def production(schedule, plans, issues):
    """The schedule (13): one line per item and week with the quantity due and the quantity scheduled."""
    ps, load = schedule, dict(_attrs(issues, "CAPACITY_OVERLOAD"))
    week_start = plans.groupby("week_index")["week_start"].first().to_dict()
    due = ps.groupby(KEY + ["due_week_index"])["order_qty"].sum()
    placed = ps.dropna(subset=["scheduled_week_index"]).groupby(KEY + ["scheduled_week_index"]).agg(qty=("order_qty", "sum"), late=("is_late", "max"))
    item = ps.groupby(KEY).agg(text=("material_text", "first"), type=("material_type", "first"), uom=("uom", "first"))
    lines = []
    for m, p, week in sorted({(m, p, int(w)) for m, p, w in [*due.index, *placed.index]}):
        qty, late = placed.loc[(m, p, week)] if (m, p, week) in placed.index else (0.0, False)
        lines.append(dict(
            material=m, plant=p, material_text=item.loc[(m, p), "text"], material_type=item.loc[(m, p), "type"], order_type="PRODUCTION",
            week_index=week, week_start=week_start[week], gross_requirement=float(due.get((m, p, week), 0.0)), projected_on_hand=None,
            planned_receipt=float(qty), planned_release=float(qty), planning_uom=item.loc[(m, p), "uom"], primary_supplier=None,
            past_due=bool(late)))
    centres = {}
    for wc, g in ps.groupby("work_centre"):
        weeks = load[wc]["weeks"] if wc in load else []
        centres[wc] = {"orders": int(len(g)), "late_orders": int(g["is_late"].sum()),
                       "changeovers": int((g["setup_minutes_before"].fillna(0) > 0).sum()),
                       "peak_required_load_pct": max((w["required_load_pct"] for w in weeks if w["required_load_pct"] is not None), default=None),
                       "overload_weeks": sum(w["overload_minutes"] > 0 for w in weeks)}
    summary = {"orders": int(len(ps)), "late_orders": int(ps["is_late"].sum()),
               "planner_decisions": sorted(ps["planner_decision_id"].dropna().unique().tolist()),
               "unscheduled_orders": int(ps["scheduled_week_index"].isna().sum()), "by_work_centre": centres,
               "mrp_refresh_id": str(ps["mrp_refresh_id"].iloc[0]), "schedule_generated_at": str(ps["generated_at"].max())}
    return dict(engine="production_scheduler", run_id=ps["refresh_id"].iloc[0], summary=summary, lines=lines,
                label=f"Finite schedule {ps['generated_at'].max():%Y-%m-%d}", horizon_start=plans["week_start"].min(),
                horizon_weeks=int(plans["week_index"].max()), source="production_schedule")


def versions(plans, schedule, issues):
    """plan_type -> arguments for `PlanStore.load_version`, from `mrp_plan`, `production_schedule` and `issues` as pandas tables."""
    return {"SUPPLY": supply(plans, issues), "PRODUCTION": production(schedule, plans, issues)}

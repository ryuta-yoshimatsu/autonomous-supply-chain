"""What the buyer has to do: compares open purchase orders and planned purchases with the feasible plan (notebook 14)."""

import hashlib
import itertools
import json
import math

from .mrp import by_item, convert

SEVERITY = {"EXPEDITE": "HIGH", "LATE_SUPPLY": "HIGH", "DEFER": "MEDIUM", "CANCEL_REVIEW": "MEDIUM", "RELEASE_NOW": "MEDIUM"}


def weeks_needed(stock, safety, requirement, quantities):
    """For each open order (in due-date order) the first week that needs it: stock covers the requirement first, then the orders
    before it. None = not needed in the horizon."""
    total, covered, weeks = list(itertools.accumulate(requirement)), stock, []
    for qty in quantities:
        weeks.append(next((t for t, needed in enumerate(total) if needed + safety > covered + 1e-9), None))
        covered += qty
    return weeks


def order_action(need, due, tolerance):
    if need is None:
        return "CANCEL_REVIEW"
    if need < due:
        return "EXPEDITE"
    return "DEFER" if need > due + tolerance else "OK"


def _open_order_messages(data, rows, before, tolerance):
    messages, plan = [], by_item(rows)
    for k, lines in data.po_lines.items():
        if k not in plan:
            continue
        item = plan[k]
        uom = item[0]["planning_uom"]
        stock, safety = convert(data.on_hand.get(k, 0.0), data.stock_uom.get(k, uom), uom)[0], item[0]["safety_stock"]
        lines = sorted(lines, key=lambda x: (x["due_idx"], x["po_number"], x["po_item"]))
        quantities = [convert(ln["qty"], ln["uom"], uom)[0] for ln in lines]
        now = weeks_needed(stock, safety, [r["gross_requirement"] for r in item], quantities)
        then = weeks_needed(stock, safety, before["gross"].get(k, [0.0] * data.horizon), quantities)
        for ln, qty, need, need_before in zip(lines, quantities, now, then):
            due = ln["due_idx"]
            action, action_before = order_action(need, due, tolerance), order_action(need_before, due, tolerance)
            messages.append(dict(
                order_kind="OPEN_PO", action=action, unconstrained_action=action_before, changed_by_capacity=action != action_before,
                material=k[0], plant=k[1], material_text=item[0]["material_text"], supplier=ln["supplier"],
                supplier_name=ln["supplier_name"], po_number=ln["po_number"], po_item=ln["po_item"], qty=qty, uom=uom,
                current_week_index=due + 1, current_date=ln["due_date"], need_week_index=None if need is None else need + 1,
                recommended_week_index=None if need is None or action == "OK" else need + 1,
                shift_weeks=None if need is None else need - due, release_week_index=None, is_split=False))
    return messages


def _planned_purchase_messages(data, purchases, before):
    messages = []
    for p in purchases:
        released = before["release"].get((p["material"], p["plant"]), [0.0] * data.horizon)[p["release"]]
        messages.append(dict(
            order_kind="PLANNED", action=p["action"], unconstrained_action=None,
            changed_by_capacity=bool(abs(released - p["qty"]) > max(1.0, 0.01 * p["qty"])),
            material=p["material"], plant=p["plant"], material_text=p["material_text"], supplier=p["s"]["supplier"],
            supplier_name=p["s"]["name"], po_number=None, po_item=None, qty=p["qty"], uom=p["uom"], current_week_index=None,
            current_date=None, need_week_index=p["need"] + 1, recommended_week_index=p["arrival"] + 1,
            shift_weeks=p["arrival"] - p["need"], release_week_index=p["release"] + 1, is_split=p["split"], unit_price=p["s"]["price"]))
    return messages


def _reason(m):
    if m["order_kind"] == "OPEN_PO":
        text = {"EXPEDITE": f"Needed in week {m['need_week_index']}, due week {m['current_week_index']}",
                "DEFER": f"Not needed until week {m['need_week_index']}, due week {m['current_week_index']}",
                "CANCEL_REVIEW": "Not needed within the planning horizon", "OK": "Due date matches the requirement"}[m["action"]]
        return text + (" (changed by the finite schedule / supplier limits)" if m["changed_by_capacity"] else "")
    text = {"RELEASE_NOW": "Order this week", "NEW_PO": f"Order in week {m['release_week_index']}",
            "LATE_SUPPLY": f"No supplier can deliver by week {m['need_week_index']}; "
                           f"earliest arrival week {m['recommended_week_index']}"}[m["action"]]
    return f"{text} with {m['supplier_name']}" + (" (split across suppliers: capacity)" if m["is_split"] else "")


def messages(data, rows, purchases, before, tolerance):
    """One message per open purchase order line and planned purchase. `before` holds the unconstrained plan per item
    (`gross` and `release` per week), to show which messages the schedule and the supplier limits caused."""
    out = _open_order_messages(data, rows, before, tolerance) + _planned_purchase_messages(data, purchases, before)
    for m in out:
        week = m["recommended_week_index"]
        m["reason"] = _reason(m)
        m["recommended_date"] = data.weeks[week - 1].date() if week and week <= data.horizon else None
        m["action_id"] = hashlib.sha256("|".join(str(m[c]) for c in (
            "order_kind", "material", "plant", "supplier", "po_number", "po_item", "need_week_index", "release_week_index"))
            .encode()).hexdigest()[:16]
    return out


def _todo(m, supplier, week):
    po = f"PO {m['po_number']}/{m['po_item']}"
    return {"EXPEDITE": f"Ask {supplier} to deliver {po} by {week(m['need_week_index'])} instead of week {m['current_week_index']}.",
            "DEFER": f"Ask {supplier} to move {po} to {week(m['need_week_index'])}; it is not needed earlier.",
            "CANCEL_REVIEW": f"Review cancelling {po} with {supplier}: not needed within the planning horizon.",
            "RELEASE_NOW": f"Place a PO with {supplier} this week for {m['qty']:,.0f} {m['uom']} "
                           f"(arrives {week(m['recommended_week_index'])}).",
            "LATE_SUPPLY": f"No supplier can deliver by {week(m['need_week_index'])}: expedite with {supplier}, add an alternative "
                           "source or re-sequence the consuming production."}[m["action"]]


def mismatch_issues(data, messages, open_orders_table, plan_table):
    """One PO_MISMATCH per message that needs a buyer. OK lines and orders for later weeks need nothing yet."""
    plain = lambda v: None if isinstance(v, float) and math.isnan(v) else v
    issues = []
    for m in messages:
        if m["action"] not in SEVERITY:
            continue
        supplier, is_open = m["supplier_name"] or m["supplier"], m["order_kind"] == "OPEN_PO"
        issues.append(dict(
            issue_type="PO_MISMATCH", function="PROCUREMENT", severity=SEVERITY[m["action"]], entity_type="SUPPLIER",
            entity_id=str(m["supplier"]), entity_label=m["supplier_name"], plant=m["plant"],
            title=(f"{m['action']} PO {m['po_number']}/{m['po_item']}: " if is_open else f"{m['action']}: ")
                  + f"{m['material_text']} {m['qty']:,.0f} {m['uom']} ({supplier})",
            detail=m["reason"], metric_value=float(m["qty"]), owner="Buyer", key=m["action_id"],
            recommended_action=_todo(m, supplier, data.week_label),
            attrs_json=json.dumps({k: plain(v) for k, v in m.items() if k != "reason"}, default=str),
            source_table=open_orders_table if is_open else plan_table))
    return issues


def shortage_issues(rows, accepted, late_items, plan_table):
    """One MATERIAL_SHORTAGE per item whose stock goes below zero. `accepted` are the (material, plant, week) of accepted delays."""
    short = [r for r in rows if r["shortage_qty"] > 0 and (r["material"], r["plant"], r["week_index"]) not in accepted]
    issues = []
    for k, weeks in sorted(by_item(short).items()):
        first, worst = weeks[0], max(r["shortage_qty"] for r in weeks)
        purchased = first["material_type"] == "ROH"
        at_start = [r["week_index"] for r in weeks] == [1]            # already short before planning starts
        if purchased:
            action = ("No supplier can deliver in time within its capacity: expedite with the supplier, add an "
                      "alternative source or re-sequence the consuming production.")
        elif k in late_items:
            action = "Caused by late production: decide in the LATE_PRODUCTION issue of this item."
        else:
            action = ("Late production on the finite schedule leaves this item short: add capacity, "
                      "re-sequence, or move the dependent orders.")
        issues.append(dict(
            issue_type="MATERIAL_SHORTAGE", function="PROCUREMENT" if purchased else "PRODUCTION",
            severity="MEDIUM" if at_start else "HIGH", entity_type="MATERIAL", entity_id=k[0], entity_label=first["material_text"],
            plant=k[1], title=f"{first['material_text']}: " + (
                "short at plan start (past-due requirement)" if at_start else
                f"projected stock below zero from week {first['week_index']}"),
            detail=f"Short {worst:,.0f} {first['planning_uom']} at worst in the capacity-feasible plan "
                   f"(weeks {', '.join(str(r['week_index']) for r in weeks)}).",
            metric_value=worst, threshold_value=0.0, owner="Buyer" if purchased else "Production Planner",
            recommended_action=action, source_table=plan_table))
    return issues

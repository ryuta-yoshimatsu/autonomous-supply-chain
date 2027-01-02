"""What-if runs: describe one or two changes, plan again with them, and compare with the current plan (notebook 19).

Changes are a list of dictionaries, weeks are the numbers of the current plan (1 = first planned week):
- {"type": "supplier_shutdown", "supplier": "V001", "from_week": 2, "to_week": 4}    nothing is delivered in these weeks
- {"type": "machine_down", "work_centre": "ROASTER", "from_week": 3, "to_week": 3}   nothing can run in these weeks
- {"type": "service_level", "value": 0.98}                                           another fill rate target for all products
- {"type": "service_level", "value": 0.98, "item": "BAKERY_CAKE"}                    the same for one material group or material number
"""

import json

from .mrp import convert

FIELDS = {"supplier_shutdown": {"supplier", "from_week", "to_week"}, "machine_down": {"work_centre", "from_week", "to_week"},
          "service_level": {"value"}}
OPTIONAL = {"service_level": {"item"}}
MAX_CHANGES = 3                                                       # more than that is hard to explain


def _weeks(change):
    return range(change["from_week"], change["to_week"] + 1)


def parse(text, horizon, suppliers=None, work_centres=None, items=None):
    """Read and check the changes. `suppliers`, `work_centres` and `items` (material numbers and groups) are the known ids; without
    them they are not checked."""
    changes = json.loads(text or "[]")
    if not isinstance(changes, list) or len(changes) > MAX_CHANGES:
        raise ValueError(f"changes must be a list with at most {MAX_CHANGES} entries")
    for c in changes:
        kind = c.get("type") if isinstance(c, dict) else None
        if kind not in FIELDS:
            raise ValueError(f"unknown change {c}: type must be one of {', '.join(FIELDS)}")
        if set(c) - OPTIONAL.get(kind, set()) != FIELDS[kind] | {"type"}:
            raise ValueError(f"{kind} needs exactly these fields: {', '.join(sorted(FIELDS[kind]))}"
                             + (f" (optional: {', '.join(OPTIONAL[kind])})" if kind in OPTIONAL else ""))
        if kind == "service_level":
            if isinstance(c["value"], bool) or not isinstance(c["value"], (int, float)) or not 0.5 < c["value"] < 1:
                raise ValueError("service_level must be between 0.5 and 1, for example 0.98")
            if items is not None and "item" in c and c["item"] not in items:
                raise ValueError(f"unknown item {c['item']!r}. Known: {', '.join(sorted(items))}")
            continue
        if any(type(c[f]) is not int for f in ("from_week", "to_week")) or not 1 <= c["from_week"] <= c["to_week"] <= horizon:
            raise ValueError(f"{kind}: weeks must be whole numbers from 1 to {horizon}, from_week not after to_week")
        field, known = ("supplier", suppliers) if kind == "supplier_shutdown" else ("work_centre", work_centres)
        if known is not None and c[field] not in known:
            raise ValueError(f"unknown {field} {c[field]!r}. Known: {', '.join(sorted(known))}")
    targets = [c.get("item") for c in changes if c["type"] == "service_level"]
    if len(targets) != len(set(targets)):
        raise ValueError("only one service_level per item")
    return changes


def closed_suppliers(changes):
    """supplier -> weeks without deliveries, for `mrp.close_suppliers`."""
    closed = {}
    for c in changes:
        if c["type"] == "supplier_shutdown":
            closed.setdefault(c["supplier"], set()).update(_weeks(c))
    return closed


def machines_down(changes):
    """(work centre, week) pairs in which nothing can run, for the scheduler."""
    return {(c["work_centre"], w) for c in changes if c["type"] == "machine_down" for w in _weeks(c)}


def new_targets(changes, targets, groups):
    """Fill rate targets with the changes: first those for all products, then groups, then single materials.
    `targets` is (material, plant) -> target, `groups` is material -> group."""
    changed = dict(targets)
    levels = [c for c in changes if c["type"] == "service_level"]
    for c in sorted(levels, key=lambda c: 0 if "item" not in c else 1 if c["item"] in groups.values() else 2):
        for k in changed:
            if c.get("item") in (None, k[0], groups.get(k[0])):
                changed[k] = float(c["value"])
    return changed


# --- comparing two plans ---
def snapshot(plan, schedule, policy, prices):
    """What matters of one plan. `plan` holds the feasible rows of `mrp_plan`, `prices` is (supplier, material, plant) -> (price, unit)."""
    plan, schedule, policy = (df.to_dict("records") for df in (plan, schedule, policy))
    short, bought, late, safety, unpriced = {}, {}, {}, {}, set()
    for r in plan:
        if r["shortage_qty"] > 0:
            short.setdefault((r["material_text"], r["planning_uom"]), {})[int(r["week_index"])] = float(r["shortage_qty"])
        for a in r["supplier_allocations"] if r["supplier_allocations"] is not None else []:
            b = bought.setdefault((r["material_text"], a["supplier_name"] or a["supplier"], a["uom"]), {"qty": 0.0, "value": 0.0, "late": 0.0, "weeks": {}})
            price, unit = prices.get((a["supplier"], r["material"], r["plant"]), (None, None))
            qty, mismatch = convert(a["qty"], a["uom"], unit or a["uom"])
            b["qty"] += a["qty"]
            b["weeks"][int(r["week_index"])] = b["weeks"].get(int(r["week_index"]), 0.0) + a["qty"]
            b["late"] += a["qty"] if a["is_late"] else 0.0
            if price is None or price != price or mismatch:
                unpriced.add(r["material_text"])
            else:
                b["value"] += qty * price
    for o in schedule:
        if o["is_late"]:
            x = late.setdefault((o["material_text"], o["work_centre"]), {"orders": 0, "days": 0.0, "not_scheduled": 0})
            x["orders"] += 1
            if o["status"] == "UNSCHEDULED":
                x["not_scheduled"] += 1
            else:
                x["days"] = max(x["days"], float(o["days_late"]))
    for p in policy:
        if p["in_scope"]:
            safety[p["material_text"]] = float(p["safety_stock"])
    decisions = {o["planner_decision_id"] for o in schedule if o.get("planner_decision_id")}
    return dict(short=short, bought=bought, late=late, safety=safety, unpriced=unpriced, decisions=decisions)


def _span(weeks):
    weeks = sorted(weeks)
    return f"week {weeks[0]}" if len(weeks) == 1 else f"weeks {', '.join(map(str, weeks))}"


def differs(a, b):
    return abs(a - b) > max(0.5, 0.01 * max(abs(a), abs(b)))


def compare(before, after):
    """Differences between two snapshots: a dictionary of lists, empty where nothing changed. Differences below 1% are ignored."""
    out = dict(shortages=[], late_orders=[], purchases=[], safety_stock=[])
    for item, uom in sorted(set(before["short"]) | set(after["short"])):
        old, new = before["short"].get((item, uom), {}), after["short"].get((item, uom), {})
        changed = [w for w in sorted(set(old) | set(new)) if differs(old.get(w, 0.0), new.get(w, 0.0))]
        if changed:
            worse = {w: new[w] for w in changed if new.get(w, 0.0) > old.get(w, 0.0)}
            out["shortages"].append(dict(item=item, uom=uom, weeks_before=sorted(old), weeks_after=sorted(new), worse=worse,
                                         better=[w for w in changed if w not in worse]))
    nothing = {"orders": 0, "days": 0.0, "not_scheduled": 0}
    for item, wc in sorted(set(before["late"]) | set(after["late"])):
        old, new = before["late"].get((item, wc), nothing), after["late"].get((item, wc), nothing)
        if old != new:
            out["late_orders"].append(dict(item=item, work_centre=wc, orders_before=old["orders"], orders_after=new["orders"],
                                           max_days_late_after=new["days"], not_scheduled_after=new["not_scheduled"]))
    nothing = {"qty": 0.0, "value": 0.0, "late": 0.0, "weeks": {}}
    for item, supplier, uom in sorted(set(before["bought"]) | set(after["bought"])):
        old, new = (s["bought"].get((item, supplier, uom), nothing) for s in (before, after))
        change = {w: new["weeks"].get(w, 0.0) - old["weeks"].get(w, 0.0) for w in sorted(set(old["weeks"]) | set(new["weeks"]))
                  if differs(old["weeks"].get(w, 0.0), new["weeks"].get(w, 0.0))}
        if change or differs(old["late"], new["late"]):
            out["purchases"].append(dict(item=item, supplier=supplier, uom=uom, qty_before=old["qty"], qty_after=new["qty"],
                                         late_before=old["late"], late_after=new["late"], change_per_arrival_week=change))
    for item in sorted(set(before["safety"]) | set(after["safety"])):
        old, new = before["safety"].get(item, 0.0), after["safety"].get(item, 0.0)
        if differs(old, new):
            out["safety_stock"].append(dict(item=item, before=old, after=new))
    return out


def without_orders(changes, schedule):
    """Machines that have no orders in the weeks they are down, so stopping them changes nothing."""
    return [c["work_centre"] for c in changes if c["type"] == "machine_down"
            and not ((schedule["work_centre"] == c["work_centre"]) & schedule["scheduled_week_index"].isin(list(_weeks(c)))).any()]


def without_limit(difference, twin):
    """Suppliers that would deliver more, although no weekly limit is known for them: the plan takes any amount from them."""
    limited = {(r.supplier_name, r.material_text) for r in twin[twin["weekly_capacity"].notna()].itertuples()}
    return sorted({d["supplier"] for d in difference["purchases"] if d["qty_after"] > d["qty_before"]
                   and (d["supplier"], d["item"]) not in limited})


def without_deliveries(changes, plan, open_orders, weeks):
    """Suppliers in `changes` that deliver nothing in the closed weeks of the current plan anyway: closing them has no effect."""
    arrivals = {(a["supplier"], int(r["week_index"])) for r in plan.to_dict("records")
                for a in (r["supplier_allocations"] if r["supplier_allocations"] is not None else [])}
    for o in open_orders.to_dict("records"):                          # overdue orders arrive in the first week
        arrivals.add((o["supplier"], max(1, sum(str(o["due_date"]) >= w for w in weeks))))
    return [s for s, closed in closed_suppliers(changes).items() if not any((s, w) in arrivals for w in closed)]


def totals(snapshot):
    return dict(items_short=len(snapshot["short"]), late_orders=sum(x["orders"] for x in snapshot["late"].values()),
                orders_not_scheduled=sum(x["not_scheduled"] for x in snapshot["late"].values()),
                purchase_value=round(sum(b["value"] for b in snapshot["bought"].values()), 2),
                purchases_too_late=sum(b["late"] > 0 for b in snapshot["bought"].values()))


def describe(changes, weeks, names):
    """The changes in words. `weeks` are the start dates of the plan, `names` maps supplier ids and material numbers to names."""
    def dates(c):
        return f"{_span(_weeks(c))} (from {weeks[c['from_week'] - 1]})"
    text = {"supplier_shutdown": lambda c: f"{names.get(c['supplier']) or c['supplier']} delivers nothing in {dates(c)}",
            "machine_down": lambda c: f"{c['work_centre']} cannot run in {dates(c)}",
            "service_level": lambda c: f"fill rate target {c['value'] * 100:g}% for {names.get(c.get('item')) or c.get('item') or 'all products'}"}
    return "; ".join(text[c["type"]](c) for c in changes) or "no change"


def report(before, after, difference, currency=""):
    """The comparison as short lines of text, most important first."""
    old, new, lines = totals(before), totals(after), []
    for s in difference["shortages"]:
        was = f" (current plan: short in {_span(s['weeks_before'])})" if s["weeks_before"] else " (not short in the current plan)"
        if s["worse"]:
            lines.append(f"{s['item']}: short in {_span(s['worse'])}, up to {max(s['worse'].values()):,.0f} {s['uom']}{was}")
        if s["better"]:
            lines.append(f"{s['item']}: less or no longer short in {_span(s['better'])}")
    for o in difference["late_orders"]:
        lines.append(f"{o['item']} on {o['work_centre']}: {o['orders_after']} late order(s), {o['orders_before']} in the current plan"
                     + (f", up to {o['max_days_late_after']:.1f} days" if o["max_days_late_after"] else "")
                     + (f"; {o['not_scheduled_after']} do not fit in the plan at all" if o["not_scheduled_after"] else ""))
    for p in difference["purchases"]:
        change = p["qty_after"] - p["qty_before"]
        more, less = ([w for w, q in p["change_per_arrival_week"].items() if q * sign > 0] for sign in (1, -1))
        moved = ", ".join(f"{word} arrives in {_span(w)}" for word, w in (("more", more), ("less", less)) if w)
        lines.append(f"{p['item']} from {p['supplier']}: {p['qty_after']:,.0f} {p['uom']} in total ({change:+,.0f})" + (f"; {moved}" if moved else "")
                     + (f"; {p['late_after']:,.0f} arrives too late (current plan {p['late_before']:,.0f})" if differs(p["late_before"], p["late_after"]) else ""))
    for s in difference["safety_stock"]:
        lines.append(f"Safety stock {s['item']}: {s['after']:,.0f} ({s['after'] - s['before']:+,.0f})")
    if not lines:
        return ["No difference to the current plan."]
    value = new["purchase_value"] - old["purchase_value"]
    return [f"Items short: {new['items_short']} (current plan {old['items_short']}). Late orders: {new['late_orders']} (current plan {old['late_orders']}). "
            f"Planned purchases: {new['purchase_value']:,.0f} {currency} ({value:+,.0f}).".replace("  ", " ")] + lines

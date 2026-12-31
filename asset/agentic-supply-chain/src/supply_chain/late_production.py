"""Late production: the options a planner can choose from (notebook 14).

Orders that finish late are a planner's decision. Each late item gets two options, and each is checked by planning everything
again with that change:
- EXPEDITE: make the late orders in the latest earlier week with enough free time on the work centre;
- DELAY: keep the late date; orders that use the item run after it in the same week if they fit, else one week later.
"""

import copy
import json

import pandas as pd

from .mrp import plan


def _check(name, ok, detail):
    return {"check": name, "ok": ok, "detail": detail}


def _shortages(rows):
    return {(r["material"], r["plant"], r["week_index"]): r["shortage_qty"] for r in rows if r["shortage_qty"] > 0}


def _purchase_totals(purchases):
    """(item, supplier, order week, arrival week) -> quantity and a description."""
    totals = {}
    for p in purchases:
        key = (p["material"], p["plant"], p["s"]["supplier"], p["release"], p["arrival"])
        entry = totals.setdefault(key, dict(text=p["material_text"], supplier=p["s"]["name"] or p["s"]["supplier"], uom=p["uom"],
                                            release=p["release"] + 1, arrival=p["arrival"] + 1, qty=0.0))
        entry["qty"] += p["qty"]
        entry["late"] = p["late"]
    return totals


class LateProduction:
    """Finds the options for late orders. `rows` and `purchases` are the current feasible plan, `schedule` is the table
    `production_schedule`, and `fixed`, `suppliers`, `moq` and `multiple` are the inputs that plan was made with."""

    def __init__(self, data, rows, purchases, schedule, fixed, suppliers, moq, multiple, days_per_week, source_table, down=()):
        self.down = set(down)                                        # (work centre, week) where nothing can run (what-if)
        self.data, self.rows, self.fixed, self.suppliers = data, rows, fixed, suppliers
        self.moq, self.multiple, self.days, self.source_table = moq, multiple, days_per_week, source_table
        self.short, self.bought = _shortages(rows), _purchase_totals(purchases)
        s = self.schedule = schedule.copy()
        s["minutes"] = s["run_minutes"].fillna(0) + s["setup_minutes_before"].fillna(0)
        self.used = s.dropna(subset=["scheduled_week_index"]).groupby(["work_centre", "scheduled_week_index"])["minutes"].sum().to_dict()
        self.capacity = s.groupby("work_centre")["week_capacity_minutes"].first().to_dict()

    # --- helpers ---
    def _text(self, k):
        return self.data.nodes[k]["text"]

    def _start(self, week):
        return str(self.data.weeks[week - 1].date())

    def _orders(self, k, week):
        s = self.schedule
        return s[(s["material"] == k[0]) & (s["plant"] == k[1]) & (s["scheduled_week_index"] == week)]

    def _free(self, wc, week):
        return (0.0 if (wc, week) in self.down else self.capacity[wc]) - self.used.get((wc, week), 0.0)

    def _replan(self, moves):
        """Plan again with orders moved: (item, from week or None, to week, quantity)."""
        fixed, H = copy.deepcopy(self.fixed), self.data.horizon
        for k, start, to, qty in moves:
            for week, change in ((start, -qty), (to, qty)):
                if week is not None:
                    fixed[k]["start"][week - 1] += change
                    if week < H:
                        fixed[k]["receipt"][week] += change
        return plan(self.data, self.moq, self.multiple, fixed, self.suppliers)

    def _new_shortages(self, rows, ignore=None):
        worse = [(self._text((m, p)), w, qty - self.short.get((m, p, w), 0.0)) for (m, p, w), qty in _shortages(rows).items()
                 if qty > self.short.get((m, p, w), 0.0) + 1.0]
        worse = [x for x in worse if x[0] != ignore]
        return _check("New shortages", not worse, "; ".join(f"{t}: {qty:,.0f} in week {w}" for t, w, qty in worse) or "None")

    def _new_purchases(self, purchases):
        more = [dict(p, qty=p["qty"] - self.bought.get(k, {"qty": 0.0})["qty"]) for k, p in _purchase_totals(purchases).items()
                if p["qty"] > self.bought.get(k, {"qty": 0.0})["qty"] + 1.0]
        return _check("Suppliers", not any(p["late"] for p in more), "; ".join(
            f"{p['text']}: order {p['qty']:,.0f} {p['uom']} from {p['supplier']} in {self.data.week_label(p['release'])}, "
            f"arrives week {p['arrival']}" + (" (too late)" if p["late"] else "")
            for p in sorted(more, key=lambda p: p["release"])) or "No purchase has to be placed earlier")

    def _waiting(self, k, placed, due):
        """Orders that use the late item: all (item, week) pairs, and those that still fit in the same week after it is finished.
        Also the week and time it is finished, and the working days left in that week."""
        last, finished = int(placed["scheduled_week_index"].max()), pd.Timestamp(placed["scheduled_finish"].max())
        short_weeks = [w for (m, p, w) in self.short if (m, p) == k and w > due]
        users = [(parent, w) for parent, comp, *_ in self.data.edges if comp == k and parent in self.fixed
                 for w in short_weeks if self.fixed[parent]["start"][w - 1] > 0]
        days_left, same_week = max(0, self.days - 1 - finished.weekday()), []
        for parent, w in users:
            orders = self._orders(parent, w)
            if w == last and orders["minutes"].sum() <= self.capacity[orders["work_centre"].iloc[0]] / self.days * days_left:
                same_week.append((parent, w))
        return last, finished, users, same_week, days_left

    # --- option 1 ---
    def _expedite(self, k, late, wc, due, qty):
        s, week = self.schedule, self.data.week_label
        same_setup = set(s.loc[(s["work_centre"] == wc) & (s["setup_group"] == late["setup_group"].iloc[0]), "scheduled_week_index"].dropna())
        changeover = 2 * float(s.loc[s["work_centre"] == wc, "setup_minutes_before"].max() or 0)
        need = lambda w: float(late["run_minutes"].sum()) + (0.0 if w in same_setup else changeover)
        early = next((w for w in range(due - 1, 0, -1) if self._free(wc, w) >= need(w)), None)
        if early is None:
            return dict(option="EXPEDITE", label=f"Make them before {week(due)}", possible=False, checks=[
                _check(f"Time on {wc}", False, f"No earlier week has {need(0):,.0f} free minutes")])

        rows, purchases = self._replan([(k, None if pd.isna(o.scheduled_week_index) else int(o.scheduled_week_index), early,
                                         float(o.order_qty)) for o in late.itertuples()])
        checks = [_check(f"Time on {wc}", True, f"Needs {need(early):,.0f} of {self._free(wc, early):,.0f} free minutes in {week(early)}")]
        for parent, comp, per_unit, scrap in self.data.edges:
            if parent == k:
                low = min((r for r in rows if (r["material"], r["plant"]) == comp and early <= r["week_index"] <= due),
                          key=lambda r: r["projected_on_hand"])
                checks.append(_check(
                    f"Component: {self._text(comp)}", low["shortage_qty"] <= 0,
                    f"Needs {qty * per_unit * (1 + scrap):,.0f} {low['planning_uom']} in week {early}; lowest stock after that "
                    f"{low['projected_on_hand']:,.0f} in week {low['week_index']} (safety stock {low['safety_stock']:,.0f})"))
        checks += [self._new_purchases(purchases), self._new_shortages(rows)]
        return dict(option="EXPEDITE", label=f"Make them in {week(early)}", possible=all(c["ok"] for c in checks), week_index=early,
                    week_start=self._start(early), checks=checks,
                    moves=[dict(match="LATE", material=k[0], plant=k[1], week_start=self._start(due), to_week_start=self._start(early))],
                    effect=f"Finished before {week(due)} ends, {due - early} week(s) earlier than needed")

    # --- option 2 ---
    def _delay(self, k, late, due):
        H, placed = self.data.horizon, late.dropna(subset=["scheduled_week_index"])
        if len(placed) < len(late):
            return dict(option="DELAY", label="Accept the late date", possible=False, checks=[
                _check("Horizon", False, f"{len(late) - len(placed)} order(s) do not fit in the {H} planned weeks")])

        last, finished, users, same_week, days_left = self._waiting(k, placed, due)
        later = [u for u in users if u not in same_week]
        in_horizon = all(w < H for _, w in later)
        rows, _ = self._replan([(parent, w, w + 1, self.fixed[parent]["start"][w - 1]) for parent, w in later if w < H])
        checks = [_check("Finished", True, f"{finished:%a %Y-%m-%d}, up to {float(placed['days_late'].max()):.1f} days late")]
        for parent, w in users:
            orders = self._orders(parent, w)
            wc, minutes = orders["work_centre"].iloc[0], orders["minutes"].sum()
            quantity = f"{orders['order_qty'].sum():,.0f} {orders['uom'].iloc[0]}"
            if (parent, w) in same_week:
                checks.append(_check(f"Must wait: {self._text(parent)}", True,
                                     f"{quantity} run after {finished:%A} in week {w} on {wc}: {minutes:,.0f} of "
                                     f"{self.capacity[wc] / self.days * days_left:,.0f} minutes left that week"))
            else:
                checks.append(_check(f"Must wait: {self._text(parent)}", minutes <= self._free(wc, w + 1),
                                     f"{quantity} move from week {w} to week {w + 1} on {wc}: "
                                     f"{minutes:,.0f} of {self._free(wc, w + 1):,.0f} free minutes"))
            low = min((r for r in rows if (r["material"], r["plant"]) == parent and r["week_index"] >= w),
                      key=lambda r: r["projected_on_hand"])
            checks.append(_check(f"Stock: {self._text(parent)}", low["shortage_qty"] <= 0,
                                 f"Lowest {low['projected_on_hand']:,.0f} {low['planning_uom']} in week {low['week_index']} "
                                 f"(safety stock {low['safety_stock']:,.0f})"))
        still_short = [r for r in rows if (r["material"], r["plant"]) == k and r["shortage_qty"] > 0 and r["week_index"] > due
                       and not (r["week_index"] == last and same_week)]
        if still_short:
            checks.append(_check(f"Still short: {self._text(k)}", False, "; ".join(
                f"{r['shortage_qty']:,.0f} {r['planning_uom']} in week {r['week_index']}" for r in still_short)))
        checks.append(self._new_shortages(rows, ignore=self._text(k)))
        effect = ("No other order has to move" if not users else "Orders that use this item move one week later" if later else
                  "Orders that use this item start later in the same week")
        return dict(option="DELAY", label=f"Accept {self.data.week_label(last)}", possible=in_horizon and all(c["ok"] for c in checks),
                    week_index=last, week_start=self._start(last), checks=checks,
                    moves=[dict(match="WEEK", material=parent[0], plant=parent[1], week_start=self._start(w),
                                to_week_start=self._start(w + 1)) for parent, w in later if w < H], effect=effect)

    # --- issues ---
    def _issue(self, k, **values):
        return dict(issue_type="LATE_PRODUCTION", function="PRODUCTION", entity_type="MATERIAL", entity_id=k[0],
                    entity_label=self._text(k), plant=k[1], threshold_value=0.0, owner="Production Planner",
                    source_table=self.source_table, **values)

    def _decision_issue(self, k, late):
        """Asks for a decision on the earliest due week; other late weeks of the item are asked afterwards."""
        due = int(late["due_week_index"].min())
        other = sorted(set(late["due_week_index"]) - {due})
        late = late[late["due_week_index"] == due]
        wc, qty, uom = late["work_centre"].iloc[0], float(late["order_qty"].sum()), self.data.nodes[k]["uom"]
        options = [self._expedite(k, late, wc, due, qty), self._delay(k, late, due)]

        def tell(o):
            failed = ", ".join(c["check"] for c in o["checks"] if not c["ok"])
            return o["label"] + (" (possible)" if o["possible"] else f" (not possible: {failed})")
        s = self.schedule
        n_all = int(((s["material"] == k[0]) & (s["plant"] == k[1])).sum())
        n_open = int(late["scheduled_week_index"].isna().sum())
        days_late = float(late["days_late"].max()) if late["days_late"].notna().any() else 0.0
        return self._issue(
            k, severity="HIGH" if n_open or days_late > 7 else "MEDIUM",
            title=f"Decision needed: {len(late)} of {n_all} {self._text(k)} order(s) late on {wc}",
            detail=f"Up to {days_late:.1f} days late" + (f"; {n_open} order(s) do not fit in the horizon" if n_open else "")
                   + f". Due in week {due}, {qty:,.0f} {uom}."
                   + (f" Also late: due in week {', '.join(map(str, other))}; decide this one first." if other else ""),
            metric_value=days_late, recommended_action=f"Choose one. 1) {tell(options[0])}. 2) {tell(options[1])}.",
            attrs_json=json.dumps({"decision_needed": True, "work_centre": wc, "orders": late["schedule_order_id"].tolist(),
                                   "material": k[0], "plant": k[1], "due_week_index": due, "due_week_start": self._start(due),
                                   "qty": qty, "uom": uom, "options": options}, default=str))

    def _accepted_issue(self, k, late, last, finished):
        days_late = float(late["days_late"].max())
        return self._issue(
            k, severity="LOW", title=f"Delay accepted: {len(late)} {self._text(k)} order(s) finish in {self.data.week_label(last)}",
            detail=f"Finished {finished:%a %Y-%m-%d}, up to {days_late:.1f} days late.", metric_value=days_late,
            recommended_action="Accepted by the planner. Start the orders that use it after it is finished.",
            attrs_json=json.dumps({"decision_needed": False, "planner_decision_id": late["planner_decision_id"].iloc[0]}))

    def issues(self):
        """(LATE_PRODUCTION issues, accepted): one issue per late item. `accepted` holds (material, plant, week) where an accepted
        delay looks like a shortage but is none: the item is used later in the same week."""
        issues, accepted, s = [], set(), self.schedule
        is_accepted = s["is_late"] & (s["planner_option"] == "DELAY")
        open_items = {k: g for k, g in s[s["is_late"] & ~is_accepted].groupby(["material", "plant"])}
        for k, g in s[is_accepted].groupby(["material", "plant"]):
            last, finished, users, same_week, _ = self._waiting(k, g, int(g["due_week_index"].min()))
            if all(u in same_week for u in users if u[1] == last):
                accepted.add((*k, last))
            if k not in open_items:
                issues.append(self._accepted_issue(k, g, last, finished))
        return issues + [self._decision_issue(k, g) for k, g in open_items.items()], accepted

"""Production schedule: which order runs in which week on which work centre, within the available minutes.

Week by week, a work centre first gets the orders due (earliest first). If one of the next weeks would be overloaded, orders
are pulled forward from it. What does not fit rolls on and becomes late. Within a week, orders with the same setup run together
and the groups follow the sequence with the least changeover time.
"""

import itertools
import json
import math

import pandas as pd

from .run import schema_of, to_rows


def build_orders(requirements, pull_forward):
    """Split each weekly requirement into orders of the typical size. An order for week t has to be finished in week t - 1."""
    orders = []
    for r in requirements.itertuples():
        qty, week = float(r.planned_order_receipt), int(r.week_index)
        typical = float(r.base_qty) if pd.notna(r.base_qty) and r.base_qty > 0 else None
        n = max(1, math.ceil(qty / typical - 1e-9)) if typical else 1
        for i in range(n):
            orders.append(dict(
                schedule_order_id=f"{r.wc}-{r.material.lstrip('0')}-W{week:02d}-{i + 1:02d}",
                work_centre=r.wc, material=r.material, plant=r.plant, material_text=r.material_text, material_type=r.material_type,
                setup_group=r.setup_group, order_qty=qty / n, uom=r.planning_uom,
                base_qty=None if pd.isna(r.base_qty) else float(r.base_qty), run_minutes=float(r.run_min),
                mrp_receipt_week_index=week, mrp_past_due=week <= 1, due_week_index=max(1, week - 1),
                release_week_index=max(1, min(week - int(r.lead_time_weeks or 0), week - 1 - pull_forward))))
    return orders


class Scheduler:
    """Schedules orders on work centres. `weeks` maps the week number (from 1) to its start date. `down` holds (work centre, week)
    pairs in which nothing can run (what-if)."""

    def __init__(self, work_centres, setup_matrix, weeks, days_per_week, max_utilisation, pull_forward, down=()):
        self.down = set(down)
        self.work_centres = {w.wc: w for w in work_centres.itertuples()}
        self.setup = {(r.wc, r.f, r.t): r.m for r in setup_matrix.itertuples()}
        self.longest_setup = setup_matrix.groupby("wc")["m"].max().to_dict()
        self.weeks, self.days, self.utilisation, self.pull = weeks, days_per_week, max_utilisation, pull_forward

    # --- changeovers ---
    def _changeover(self, wc, a, b):
        if a is None or a == b:
            return 0.0
        return self.setup.get((wc.wc, a, b), self.longest_setup.get(wc.wc, 0.0)) * int(wc.aznor)

    def _best_sequence(self, wc, groups, previous):
        """(order of the setup groups with the least changeover time, minutes)."""
        groups = sorted(set(groups))
        if len(groups) > 7:                                           # too many permutations: always take the nearest next group
            sequence, current, cost = [], previous, 0.0
            while groups:
                g = min(groups, key=lambda x: (self._changeover(wc, current, x), x))
                cost += self._changeover(wc, current, g)
                sequence.append(g)
                groups.remove(g)
                current = g
            return sequence, cost
        best = ([], 0.0) if not groups else None
        for sequence in itertools.permutations(groups) if groups else []:
            cost = 0.0
            for a, b in zip((previous, *sequence), sequence):
                cost += self._changeover(wc, a, b)
            if best is None or cost < best[1]:
                best = (list(sequence), cost)
        return best

    def _load(self, wc, orders, previous):
        """(minutes including changeovers, sequence of the setup groups, changeover minutes)."""
        sequence, setup = self._best_sequence(wc, [o["setup_group"] for o in orders], previous)
        return sum(o["run_minutes"] for o in orders) + setup, sequence, setup

    def _available(self, wc, w):
        """Minutes the work centre can run in week `w`."""
        return 0.0 if (wc.wc, w) in self.down else wc.eff_daily_min * self.utilisation * self.days

    # --- choosing the week ---
    def _choose(self, wc, waiting, w, previous):
        capacity = self._available(wc, w)
        if not capacity:
            return []
        fits = lambda orders: self._load(wc, orders, previous)[0] <= capacity + 1e-9
        chosen = []
        for o in waiting:                                             # due now or overdue
            if o["release_week_index"] <= w and o["due_week_index"] <= w and fits(chosen + [o]):
                chosen.append(o)
        for ahead in range(w + 1, min(w + self.pull, max(self.weeks)) + 1):
            due = [o for o in waiting if o["due_week_index"] == ahead]
            excess = self._load(wc, due, None)[0] - self._available(wc, ahead) if due else 0.0
            if excess <= 0:
                continue
            running, pulled = {o["setup_group"] for o in chosen}, 0.0
            for o in sorted((o for o in due if o["release_week_index"] <= w),
                            key=lambda o: (o["setup_group"] not in running, o["setup_group"], o["schedule_order_id"])):
                if pulled >= excess:
                    break
                if fits(chosen + [o]):
                    chosen.append(o)
                    pulled += o["run_minutes"]
        return chosen

    def _clock(self, wc, w, minutes, day_capacity, finish):
        """Position in the week's working minutes -> date and time, spread evenly over each day's shift."""
        shift = (wc.shift_end_s - wc.shift_start_s - wc.break_s) / 60.0
        day = math.ceil(minutes / day_capacity - 1e-9) - 1 if finish and minutes > 0 else int(minutes // day_capacity)
        day = min(day, self.days - 1)
        return (pd.Timestamp(self.weeks[w]) + pd.Timedelta(days=day) + pd.Timedelta(seconds=wc.shift_start_s)
                + pd.Timedelta(minutes=(minutes - day * day_capacity) / day_capacity * shift))

    # --- one work centre ---
    def schedule(self, code, orders, assigned=None):
        """Returns (scheduled orders, load per week). With `assigned` (order id -> week) the weeks are given: only sequence and
        times are calculated."""
        wc = self.work_centres[code]
        day_capacity = wc.eff_daily_min * self.utilisation
        capacity = day_capacity * self.days
        waiting = sorted((o for o in orders if o["work_centre"] == code),
                         key=lambda o: (o["due_week_index"], o["setup_group"], o["schedule_order_id"]))
        everything, previous, placed, load = list(waiting), None, [], []
        for w in sorted(self.weeks):
            available = self._available(wc, w)
            if assigned is None:
                chosen = self._choose(wc, waiting, w, previous)
            else:
                chosen = [o for o in waiting if assigned.get(o["schedule_order_id"]) == w]
            _, sequence, _ = self._load(wc, chosen, previous)
            chosen.sort(key=lambda o: (sequence.index(o["setup_group"]), o["due_week_index"], o["schedule_order_id"]))

            used, current, changeovers, run_minutes, setup_minutes, late_orders = 0.0, previous, 0, 0.0, 0.0, 0
            for i, o in enumerate(chosen):
                setup = self._changeover(wc, current, o["setup_group"])
                start = used + setup
                used = start + o["run_minutes"]
                current = o["setup_group"]
                changeovers += setup > 0
                run_minutes += o["run_minutes"]
                setup_minutes += setup
                finish = self._clock(wc, w, used, day_capacity, True)
                due = (pd.Timestamp(self.weeks[o["due_week_index"]]) + pd.Timedelta(days=self.days - 1)
                       + pd.Timedelta(seconds=int(wc.shift_end_s)))
                late = max(0.0, (finish - due) / pd.Timedelta(days=1))
                late_orders += late > 0
                placed.append(dict(
                    o, week_capacity_minutes=capacity, setup_minutes_before=setup, scheduled_week_index=w, sequence_in_week=i + 1,
                    scheduled_start=self._clock(wc, w, start, day_capacity, False), scheduled_finish=finish,
                    days_late=round(late, 2), is_late=late > 0,
                    status="LATE" if late > 0 else "EARLY" if w < o["due_week_index"] else "ON_TIME"))
                waiting.remove(o)
            if sequence:
                previous = sequence[-1]

            due_now = [o for o in everything if o["due_week_index"] == w]
            required, _, required_setup = self._load(wc, due_now, None)
            percent = lambda minutes: round(100 * minutes / available, 1) if available else None
            load.append(dict(
                work_centre=code, work_centre_name=wc.wc_name, plant=wc.plant, week_index=w, week_start=self.weeks[w],
                available_minutes=available, required_minutes=required, required_setup_minutes=required_setup,
                scheduled_minutes=run_minutes + setup_minutes, scheduled_setup_minutes=setup_minutes,
                required_load_pct=percent(required), utilisation_pct=percent(run_minutes + setup_minutes),
                overload_minutes=max(0.0, required - available), n_changeovers=int(changeovers),
                n_orders_due=len(due_now), n_orders_scheduled=len(chosen), n_orders_late=int(late_orders)))
        placed += [dict(o, week_capacity_minutes=capacity, is_late=True, status="UNSCHEDULED", scheduled_week_index=None) for o in waiting]
        return placed, load

    # --- all work centres ---
    def run(self, orders, decisions=()):
        """Schedule all work centres, then apply the planner's decisions on late orders. All other orders keep their week."""
        result = {code: self.schedule(code, orders) for code in self.work_centres}
        applied = {}                                                  # order id -> (option, decision id)
        for d in decisions:
            placed = [o for scheduled, _ in result.values() for o in scheduled]
            weeks, marks, problem = self._decide(d, placed)
            if not problem:
                touched = {o["work_centre"] for o in placed if weeks[o["schedule_order_id"]] != o["scheduled_week_index"]}
                trial = {code: self.schedule(code, orders, weeks) for code in sorted(touched)}
                full = [code for code, (_, load) in trial.items()
                        if any(u["scheduled_minutes"] > u["available_minutes"] + 1e-6 for u in load)]
                if full:
                    problem = f"it no longer fits on {', '.join(full)}"
                else:
                    result.update(trial)
                    applied.update(marks)
            print(f"decision {d['decision_id']} ({d['label']}, {d['decided_by']}):", f"NOT applied, {problem}" if problem else "applied")
        placed = [o for scheduled, _ in result.values() for o in scheduled]
        for o in placed:
            o["planner_option"], o["planner_decision_id"] = applied.get(o["schedule_order_id"], (None, None))
            o["due_week_start"], o["scheduled_week_start"] = self.weeks[o["due_week_index"]], self.weeks.get(o["scheduled_week_index"])
        return placed, [u for _, load in result.values() for u in load]

    def _decide(self, d, placed):
        """(order id -> week, order id -> (option, decision id), why the decision does not fit any more or None)."""
        week_of = {str(date): i for i, date in self.weeks.items()}
        start_of = lambda i: str(self.weeks[i])
        weeks, marks = {o["schedule_order_id"]: o["scheduled_week_index"] for o in placed}, {}
        late = [o for o in placed if o["is_late"] and (o["material"], o["plant"]) == (d["material"], d["plant"])
                and start_of(o["due_week_index"]) == d["due_week_start"]]
        if not late:
            return weeks, marks, "nothing is late any more"
        if sum(o["order_qty"] for o in late) > 1.1 * d["qty"]:
            return weeks, marks, "more is late now than when it was decided"
        if d["option"] == "DELAY":
            if any(o["scheduled_week_index"] is None or start_of(o["scheduled_week_index"]) > d["accepted_week_start"] for o in late):
                return weeks, marks, "it is later now than the accepted week"
            marks.update({o["schedule_order_id"]: ("DELAY", d["decision_id"]) for o in late})
        for move in d["moves"]:
            to = week_of.get(move["to_week_start"])
            moved = late if move["match"] == "LATE" else [
                o for o in placed if (o["material"], o["plant"]) == (move["material"], move["plant"])
                and o["scheduled_week_index"] == week_of.get(move["week_start"])]
            if to is None or not moved:
                return weeks, marks, "the chosen week is no longer in the plan"
            for o in moved:
                weeks[o["schedule_order_id"]] = to
                marks[o["schedule_order_id"]] = (d["option"], d["decision_id"])
        return weeks, marks, None


SCHEMA = schema_of(
    schedule_order_id="string", work_centre="string", material="string", material_text="string", material_type="string",
    plant="string", setup_group="string", order_qty="double", uom="string", base_qty="double", run_minutes="double",
    setup_minutes_before="double", due_week_index="int", due_week_start="date", release_week_index="int",
    scheduled_week_index="int", scheduled_week_start="date", sequence_in_week="int", scheduled_start="timestamp",
    scheduled_finish="timestamp", days_late="double", is_late="boolean", status="string", mrp_receipt_week_index="int",
    mrp_past_due="boolean", mrp_refresh_id="string", week_capacity_minutes="double", planner_option="string",
    planner_decision_id="string")
COMMENT = "Finite-capacity schedule of MRP PRODUCTION orders on the scheduled work centres (nb 13, heuristic v1). One row per order."
COLUMNS = {
    "schedule_order_id": "Order id: work centre - material - due week - split number",
    "setup_group": "Routing setup group; changeovers between groups cost setupmatrix minutes",
    "order_qty": "Order quantity in uom (MRP weekly receipt split into typical-size orders)",
    "base_qty": "Typical order size: median historical production-order quantity",
    "run_minutes": "Run load per order: routing CapacityLoadMinutes x OccupiedCapacityCount (quantity-invariant)",
    "setup_minutes_before": "Changeover minutes consumed right before this order (setupmatrix x AZNOR)",
    "due_week_index": "Week the order must finish in: MRP receipt week - 1 (receipts are available at the start of their week)",
    "mrp_receipt_week_index": "MRP week the output is needed in (receipt available at the start of this week)",
    "mrp_past_due": "Receipt already needed in week 1: cannot be met on time, scheduled as early as possible",
    "release_week_index": "Earliest week the order may start: min(MRP receipt week - lead_time_weeks, due week - sched_max_pull_forward_weeks), at least 1",
    "scheduled_week_index": "Week the scheduler placed the order in (NULL if UNSCHEDULED)",
    "sequence_in_week": "Run position within the week on this work centre",
    "scheduled_start": "Planned start (effective minutes mapped onto the Mon-Fri shift)",
    "scheduled_finish": "Planned finish",
    "days_late": "Days the finish falls after the due week's last shift end (0 if on time)",
    "status": "EARLY (pulled forward) | ON_TIME | LATE | UNSCHEDULED (did not fit in the horizon)",
    "planner_option": "Planner decision applied to this order: EXPEDITE (moved to an earlier week) | DELAY (late date accepted)",
    "planner_decision_id": "plan_store.planner_decision.decision_id (Lakebase)",
    "week_capacity_minutes": "Minutes the work centre can run per week",
    "mrp_refresh_id": "refresh_id of the unconstrained material plan (nb 12) this schedule was built from",
}


def save(run, orders, plan_run):
    """Write `production_schedule`. `plan_run` is the refresh_id of the material plan it was built from."""
    records = [dict(o, mrp_refresh_id=plan_run) for o in orders]
    run.save(run.spark.createDataFrame(to_rows(records, SCHEMA), SCHEMA), "production_schedule", COMMENT, COLUMNS)


def overload_issues(orders, load, max_utilisation, source_table, as_of):
    """One CAPACITY_OVERLOAD issue per work centre with a week above its capacity; all its weeks go into `attrs_json`."""
    issues = []
    for code, g in pd.DataFrame(load).groupby("work_centre"):
        over = g[g["overload_minutes"] > 0]
        if over.empty:
            continue
        peak = over.loc[over["overload_minutes"].idxmax()]
        ratio = peak["required_minutes"] / peak["available_minutes"] if peak["available_minutes"] else float("inf")
        late = sum(o["is_late"] for o in orders if o["work_centre"] == code)
        share = f"{ratio:.0%}" if peak["available_minutes"] else "without capacity"
        weeks = ", ".join(f"W{int(r.week_index)} " + (f"{r.required_load_pct:.0f}%" if r.available_minutes else "no capacity") for r in over.itertuples())
        keep = ("week_index", "week_start", "available_minutes", "required_minutes", "scheduled_minutes",
                "required_load_pct", "utilisation_pct", "overload_minutes", "n_changeovers", "n_orders_late")
        issues.append(dict(
            issue_type="CAPACITY_OVERLOAD", function="PRODUCTION", severity="HIGH" if ratio >= 1.25 else "MEDIUM",
            entity_type="WORK_CENTRE", entity_id=code, entity_label=peak["work_centre_name"], plant=peak["plant"],
            title=f"{code}: MRP load exceeds capacity in {len(over)} week(s)",
            detail=f"Required load vs capacity: {weeks}. Peak {share} in week {int(peak['week_index'])} "
                   f"({peak['required_minutes']:.0f} of {peak['available_minutes']:.0f} min).",
            metric_value=float(ratio) if peak["available_minutes"] else None, threshold_value=max_utilisation, owner="Production Planner",
            recommended_action=(f"The finite schedule pulls work forward where release dates allow; "
                                f"{late} order(s) still finish late or don't fit. Add a shift or overtime in the "
                                f"overloaded week(s), or move the late orders and re-run MRP for their components."),
            attrs_json=json.dumps({"work_centre": code, "weeks": [{k: u[k] for k in keep} for u in load if u["work_centre"] == code]},
                                  default=str),
            source_table=source_table, as_of_date=as_of))
    return issues

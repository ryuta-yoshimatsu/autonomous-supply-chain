"""Material requirements: what to make and buy per week. Used twice, before and after the production schedule.

`plan()` nets every item week by week, from finished goods down to components:
- without a schedule: production is unlimited and purchases ignore supplier limits (notebook 12);
- with a schedule: scheduled items are fixed to it, and purchases are placed within the supplier limits (notebook 14).

Weeks count from 0 in here and from 1 in the tables.
"""

import math
from dataclasses import dataclass, field

import pandas as pd
from pyspark.sql import functions as F
from pyspark.sql import types as T

from .run import num, schema_of, to_rows

UNIT = {"G": ("mass", 1.0), "KG": ("mass", 1000.0), "MG": ("mass", 0.001), "T": ("mass", 1e6),
        "ML": ("vol", 1.0), "L": ("vol", 1000.0), "CL": ("vol", 10.0),
        "EA": ("cnt", 1.0), "PC": ("cnt", 1.0), "ST": ("cnt", 1.0), "PAK": ("cnt", 1.0), "ROL": ("cnt", 1.0)}


def convert(qty, frm, to):
    """(quantity in the other unit, mismatch). Units of different families cannot be converted: quantity unchanged, True."""
    if frm == to:
        return qty, False
    a, b = UNIT.get((frm or "").upper()), UNIT.get((to or "").upper())
    if a and b and a[0] == b[0]:
        return qty * a[1] / b[1], False
    return qty, True


def round_mult(q, multiple):
    return round(q / multiple) * multiple if multiple and multiple > 0 else q


@dataclass
class PlanningData:
    """Everything `plan()` needs. An item is a (material, plant) pair."""
    weeks: list                                        # start date of each planned week
    nodes: dict                                        # item -> type, text, group, uom
    edges: list                                        # (parent, component, quantity per unit, scrap share)
    demand: dict = field(default_factory=dict)         # finished item -> quantity per week
    on_hand: dict = field(default_factory=dict)
    stock_uom: dict = field(default_factory=dict)
    safety: dict = field(default_factory=dict)         # item -> safety stock (inventory policy)
    order_up_to: dict = field(default_factory=dict)    # item -> order-up-to level (inventory policy)
    supplier_days: dict = field(default_factory=dict)  # item -> lead time of the main supplier
    main_supplier: dict = field(default_factory=dict)
    production_hours: dict = field(default_factory=dict)
    open_production: dict = field(default_factory=dict)
    receipts: dict = field(default_factory=dict)       # item -> open purchase orders due per week
    receipt_uom: dict = field(default_factory=dict)
    po_lines: dict = field(default_factory=dict)       # item -> open purchase order lines
    closed: dict = field(default_factory=dict)         # supplier -> weeks without deliveries (what-if)

    def __post_init__(self):
        for k, n in self.nodes.items():
            if n["uom"] is None:
                n["uom"] = self.stock_uom.get(k) or "EA"
        self.level = {k: 0 for k in self.nodes}         # finished goods 0, their components 1, ...
        for _ in range(len(self.nodes) + 1):
            changed = False
            for parent, comp, *_ in self.edges:
                if self.level[comp] < self.level[parent] + 1:
                    self.level[comp] = self.level[parent] + 1
                    changed = True
            if not changed:
                break
        self.order = sorted(self.nodes, key=lambda k: self.level[k])

    @property
    def horizon(self):
        return len(self.weeks)

    def week_label(self, i):
        """'week 3 (2026-08-24)' for week number i (from 1)."""
        return f"week {i}" + (f" ({self.weeks[i - 1].date()})" if i and i <= self.horizon else "")


def load(run, horizon):
    """Read the planning data from the twins, the bill of materials and the inventory policy."""
    bom = run.table("v_material_bom_edges").toPandas()
    forecast = (run.table("demand_twin_metrics_timeseries").where("period_type = 'FORECAST'")
                .groupBy("material", "plant", "period_start").agg(F.sum("forecast_qty").alias("qty")).toPandas())
    stock = run.table("inventory_twin_current").select("material", "plant", "on_hand_qty", "uom").toPandas()
    purchasing = run.table("procurement_twin_current").toPandas()
    production = run.table("production_twin_current").toPandas()
    policy = run.table("inventory_policy").toPandas()
    open_lines = run.table("procurement_open_receipts").toPandas()

    forecast["week"] = pd.to_datetime(forecast["period_start"])
    weeks = [pd.Timestamp(w) for w in sorted(forecast["week"].unique())[:horizon]]
    position, demand = {w: i for i, w in enumerate(weeks)}, {}
    for r in forecast.itertuples():
        if r.week in position:                                        # weeks beyond the horizon are not planned
            demand.setdefault((r.material, r.plant), [0.0] * horizon)[position[r.week]] += num(r.qty)

    nodes, edges = {}, []
    for r in bom.itertuples():
        parent, comp = (r.parent, r.plant), (r.comp, r.plant)
        nodes.setdefault(parent, {"type": r.parent_type, "text": r.parent_text, "group": None, "uom": None})
        n = nodes.setdefault(comp, {"type": r.comp_type, "text": r.comp_text, "group": r.comp_group, "uom": r.comp_uom})
        if n["uom"] is None:
            n["uom"] = r.comp_uom
        edges.append((parent, comp, num(r.qty_per), num(r.scrap)))

    receipts, receipt_uom, po_lines, beyond = {}, {}, {}, 0.0
    for r in open_lines.itertuples():                                 # due week; overdue lines arrive in the first week
        k, due = (r.material, r.plant), pd.Timestamp(r.due_date)
        t = 0 if due < weeks[0] else next((i for i, w in enumerate(weeks) if due < w + pd.Timedelta(days=7)), None)
        if t is None:
            beyond += num(r.open_qty)
            continue
        receipts.setdefault(k, [0.0] * horizon)[t] += num(r.open_qty)
        receipt_uom[k] = r.uom
        po_lines.setdefault(k, []).append(dict(po_number=r.po_number, po_item=r.po_item, supplier=r.supplier,
                                               supplier_name=r.supplier_name, due_idx=t, due_date=r.due_date,
                                               qty=num(r.open_qty), uom=r.uom))
    main = purchasing.sort_values("po_qty", ascending=False).groupby(["material", "plant"], as_index=False).first()
    by_item = lambda df, value: {(r.material, r.plant): value(r) for r in df.itertuples()}
    print(f"{len(nodes)} items, {len(edges)} BOM links, {len(weeks)} weeks, {len(demand)} items with demand, "
          f"{len(open_lines)} open PO lines ({beyond:,.0f} units due after the horizon)")
    return PlanningData(
        weeks=weeks, nodes=nodes, edges=edges, demand=demand,
        on_hand=by_item(stock, lambda r: num(r.on_hand_qty)), stock_uom=by_item(stock, lambda r: r.uom),
        safety=by_item(policy, lambda r: num(r.safety_stock)), order_up_to=by_item(policy, lambda r: num(r.order_up_to_level, None)),
        supplier_days=by_item(main, lambda r: num(r.avg_lead_time_days, None)),
        main_supplier=by_item(main, lambda r: r.supplier_name or r.supplier),
        production_hours=by_item(production, lambda r: num(r.avg_actual_lead_time_hours, None)),
        open_production=by_item(production, lambda r: num(r.open_production_qty)),
        receipts=receipts, receipt_uom=receipt_uom, po_lines=po_lines)


def close_suppliers(data, closed):
    """What-if: suppliers that deliver nothing in some weeks (`closed`: supplier -> weeks from 1). Their open orders arrive in the
    first week after that. Returns what was moved, as (item, supplier, old week, new week or None if after the horizon, quantity, unit)."""
    data.closed, moved = {s: {w - 1 for w in weeks} for s, weeks in closed.items()}, []
    for k, lines in data.po_lines.items():
        for ln in list(lines):
            weeks, old = data.closed.get(ln["supplier"], ()), ln["due_idx"]
            if old not in weeks:
                continue
            new = next((t for t in range(old, data.horizon) if t not in weeks), None)
            data.receipts[k][old] -= ln["qty"]
            if new is None:
                lines.remove(ln)
            else:
                data.receipts[k][new] += ln["qty"]
                ln["due_idx"] = new
            moved.append((k, ln["supplier"], old + 1, None if new is None else new + 1, ln["qty"], ln["uom"]))
    return moved


def suppliers_from(purchasing):
    """item -> suppliers with lead time, price and limits (`procurement_twin_current`). No limit value = no limit."""
    suppliers = {}
    for r in purchasing.itertuples():
        suppliers.setdefault((r.material, r.plant), []).append(dict(
            supplier=r.supplier, name=r.supplier_name, lead_weeks=int(r.lead_time_weeks), price=num(r.unit_price, None),
            capacity=num(r.weekly_capacity, None), moq=num(r.min_order_qty), multiple=num(r.order_multiple), uom=r.uom))
    return suppliers


def fixed_from(schedule, horizon):
    """item -> what the production schedule starts and finishes per week. An order made in week s is available in week s + 1."""
    fixed = {}
    for r in schedule.itertuples():
        f = fixed.setdefault((r.material, r.plant), {"start": [0.0] * horizon, "receipt": [0.0] * horizon})
        if pd.isna(r.scheduled_week_index):                           # does not fit in the horizon
            continue
        s = int(r.scheduled_week_index) - 1
        f["start"][s] += num(r.order_qty)
        if s + 1 < horizon:
            f["receipt"][s + 1] += num(r.order_qty)
    return fixed


class SupplierBooking:
    """Places purchases with suppliers within their weekly capacity, minimum quantity and order multiple."""

    def __init__(self, data, moq, multiple):
        self.data, self.moq, self.multiple = data, moq, multiple
        self.used = {}                                                # (supplier, material, plant, week) -> booked quantity
        for k, lines in data.po_lines.items():                        # open purchase orders already use capacity
            for ln in lines:
                self._add(ln["supplier"], k, ln["due_idx"], ln["qty"])

    def _add(self, supplier, k, week, qty):
        key = (supplier, *k, week)
        self.used[key] = self.used.get(key, 0.0) + qty

    def _free(self, s, k, week, uom):
        if week in self.data.closed.get(s["supplier"], ()):
            return 0.0
        if s["capacity"] is None:
            return float("inf")
        return convert(s["capacity"], s["uom"], uom)[0] - convert(self.used.get((s["supplier"], *k, week), 0.0), s["uom"], uom)[0]

    def _lot(self, s, qty, free, uom):
        moq = convert(s["moq"], s["uom"], uom)[0] if s["moq"] else self.moq
        multiple = convert(s["multiple"], s["uom"], uom)[0] if s["multiple"] else self.multiple
        rounded = multiple and multiple > 0
        lot = max(moq, math.ceil(qty / multiple - 1e-9) * multiple if rounded else qty)
        if lot > free:
            lot = math.floor(free / multiple) * multiple if rounded else free
            if lot < moq:
                return 0.0
        return lot

    def place(self, k, week, qty, uom, suppliers):
        """Cover `qty` needed at the start of `week`: on time first, then earlier, else late. Returns (purchases, not covered)."""
        got = []
        for arrival in [*range(week, -1, -1), *range(week + 1, self.data.horizon)]:
            for s in suppliers:                                       # cheapest first
                if qty <= 1e-9:
                    return got, max(0.0, qty)
                release = arrival - s["lead_weeks"]
                free = self._free(s, k, arrival, uom)
                if release < 0 or free <= 1e-9:
                    continue
                lot = self._lot(s, qty, free, uom)
                if lot <= 0:
                    continue
                self._add(s["supplier"], k, arrival, convert(lot, uom, s["uom"])[0])
                got.append(dict(s=s, arrival=arrival, release=release, qty=lot, need=week, late=arrival > week))
                qty -= lot
        return got, max(0.0, qty)


def plan(data, moq=0.0, multiple=1.0, fixed=None, suppliers=None):
    """Net all items. Returns (rows, purchases): one row per item and week, and the planned purchases per supplier.

    `fixed` (from `fixed_from`) and `suppliers` (from `suppliers_from`) switch on the second kind of plan: scheduled items are
    not planned again, and purchased items are placed with suppliers. An item without a supplier is planned without limits."""
    H = data.horizon
    feasible = fixed is not None
    booking = SupplierBooking(data, moq, multiple) if feasible else None
    gross = {k: list(data.demand.get(k, [0.0] * H)) if n["type"] == "FERT" else [0.0] * H for k, n in data.nodes.items()}
    rows, purchases = [], []
    for k in data.order:
        n = data.nodes[k]
        uom, kind, g, stock_uom = n["uom"], n["type"], gross[k], data.stock_uom.get(k, n["uom"])
        purchased = kind == "ROH"
        start, mismatch = convert(data.on_hand.get(k, 0.0) + (0.0 if purchased else data.open_production.get(k, 0.0)), stock_uom, uom)
        due = [convert(q, data.receipt_uom.get(k, uom), uom)[0] for q in data.receipts.get(k, [0.0] * H)]
        safety = convert(data.safety.get(k, 0.0), stock_uom, uom)[0]
        target = data.order_up_to.get(k)
        target = None if target is None else convert(target, stock_uom, uom)[0]

        days = data.supplier_days.get(k) if purchased else data.production_hours.get(k)
        if days is not None and not purchased:
            days = days / 24.0
        lead = max(1, math.ceil((days if days is not None else 7.0) / 7.0))

        receipt, release, projected, past_due = [0.0] * H, [0.0] * H, None, False
        if feasible and k in fixed:                                   # as scheduled
            receipt, release = list(fixed[k]["receipt"]), list(fixed[k]["start"])
        elif feasible and purchased and suppliers.get(k):             # within the supplier limits
            candidates = sorted(suppliers[k], key=lambda s: (s["price"] if s["price"] is not None else float("inf"), s["lead_weeks"]))
            balance = start
            for t in range(H):
                balance += due[t] + receipt[t] - g[t]
                pending = sum(receipt[t + 1:])                        # late purchases already booked for earlier needs
                if balance + pending < safety - 1e-9:
                    got, missing = booking.place(k, t, safety - balance - pending, uom, candidates)
                    for p in got:
                        receipt[p["arrival"]] += p["qty"]
                        release[p["release"]] += p["qty"]
                        if p["arrival"] <= t:
                            balance += p["qty"]
                        purchases.append(dict(p, material=k[0], plant=k[1], material_text=n["text"], uom=uom))
                    past_due = past_due or missing > 0 or any(p["late"] for p in got)
        else:                                                         # no limits
            balance, projected = start, []
            up_to = target if kind == "FERT" and target is not None else safety       # stocked finished goods: order-up-to level
            for t in range(H):
                balance = balance + due[t] - g[t]
                qty = max(0.0, up_to - balance) if balance < safety else 0.0
                if qty > 0:
                    qty = max(round_mult(qty, multiple), moq)
                if qty > 0:
                    release[max(0, t - lead)] += qty                  # what should have been ordered before week 1: now
                    past_due = past_due or t < lead
                receipt[t] = qty
                balance += qty
                projected.append(balance)
        if projected is None:
            balance, projected = start, []
            for t in range(H):
                balance = balance + due[t] + receipt[t] - g[t]
                projected.append(balance)

        for parent, comp, per_unit, scrap in data.edges:              # components are needed when production starts
            if parent == k:
                for t in range(H):
                    if release[t] > 0:
                        gross[comp][t] += release[t] * per_unit * (1.0 + scrap)

        for t in range(H):
            rows.append(dict(
                material=k[0], plant=k[1], material_text=n["text"], material_group=n["group"], material_type=kind,
                bom_level=data.level[k], planning_uom=uom, week_index=t + 1, week_start=data.weeks[t].date(),
                gross_requirement=g[t], scheduled_receipt=due[t], projected_on_hand=projected[t],
                planned_order_receipt=receipt[t], planned_order_release=release[t],
                order_type="PURCHASE" if purchased else "PRODUCTION", lead_time_weeks=lead,
                demand_source="INDEPENDENT" if kind == "FERT" else "DEPENDENT",
                order_up_to_level=target, safety_stock=safety, uom_mismatch=bool(mismatch), past_due=bool(past_due),
                primary_supplier=data.main_supplier.get(k) if purchased else None,
                fixed_by_schedule=bool(feasible and k in fixed),
                shortage_qty=-projected[t] if projected[t] < -0.5 else 0.0))      # ignore rounding dust

    used = {}
    for p in purchases:
        used.setdefault((p["material"], p["plant"], p["need"]), set()).add(p["s"]["supplier"])
    for p in purchases:
        p["split"] = len(used[(p["material"], p["plant"], p["need"])]) > 1
        p["action"] = "LATE_SUPPLY" if p["late"] else "RELEASE_NOW" if p["release"] == 0 else "NEW_PO"
    return rows, purchases


def by_item(rows):
    """Rows of a plan per item, in week order."""
    out = {}
    for r in rows:
        out.setdefault((r["material"], r["plant"]), []).append(r)
    return out


# --- the table `mrp_plan` ---
PURCHASE = schema_of(supplier="string", supplier_name="string", action="string", qty="double", uom="string", unit_price="double",
                     need_week_index="int", release_week_index="int", is_late="boolean", is_split="boolean")
SCHEMA = schema_of(
    material="string", plant="string", material_text="string", material_group="string", material_type="string", bom_level="int",
    planning_uom="string", week_index="int", week_start="date", gross_requirement="double", scheduled_receipt="double",
    projected_on_hand="double", planned_order_receipt="double", planned_order_release="double", order_type="string",
    lead_time_weeks="int", demand_source="string", order_up_to_level="double", safety_stock="double", uom_mismatch="boolean",
    past_due="boolean", primary_supplier="string", fixed_by_schedule="boolean", shortage_qty="double",
    supplier_allocations=T.ArrayType(PURCHASE), base_mrp_refresh_id="string", schedule_refresh_id="string")
SCHEMA.add("pass", T.StringType())
COMMENT = ("Weekly material plan with two sets of rows. pass = unconstrained (nb 12): the inventory policy applied week by week and "
           "exploded through the bill of materials, without limits. pass = feasible (nb 14): production fixed to the schedule of "
           "nb 13, purchases placed within supplier limits (supplier_allocations).")
COLUMNS = {
    "pass": "unconstrained (nb 12, no limits) | feasible (nb 14, after the production schedule)",
    "base_mrp_refresh_id": "feasible: refresh_id of the unconstrained plan it was built on",
    "schedule_refresh_id": "feasible: refresh_id of the production schedule it was fixed to",
    "fixed_by_schedule": "Production quantities come from the schedule (nb 13), not from this plan",
    "shortage_qty": "Projected stock below zero in this week (late production or supply)",
    "supplier_allocations": "feasible: planned purchases arriving this week - supplier, qty, action (RELEASE_NOW | NEW_PO | LATE_SUPPLY), need / release week, split across suppliers",
}


def save(run, rows, purchases=(), base_run=None, schedule_run=None):
    """Write a plan to `mrp_plan`. The unconstrained plan replaces the whole table, so an outdated feasible plan never stays."""
    arriving = {}
    for p in purchases:
        arriving.setdefault((p["material"], p["plant"], p["arrival"] + 1), []).append(dict(
            supplier=p["s"]["supplier"], supplier_name=p["s"]["name"], action=p["action"], qty=p["qty"], uom=p["uom"],
            unit_price=p["s"]["price"], need_week_index=p["need"] + 1, release_week_index=p["release"] + 1,
            is_late=p["late"], is_split=p["split"]))
    name = "feasible" if schedule_run else "unconstrained"
    records = [{**r, "pass": name, "base_mrp_refresh_id": base_run, "schedule_refresh_id": schedule_run,
                "supplier_allocations": to_rows(arriving[key], PURCHASE) if (key := (r["material"], r["plant"], r["week_index"])) in arriving else None}
               for r in rows]
    run.save(run.spark.createDataFrame(to_rows(records, SCHEMA), SCHEMA), "mrp_plan", COMMENT, COLUMNS,
             only="pass = 'feasible'" if schedule_run else None)

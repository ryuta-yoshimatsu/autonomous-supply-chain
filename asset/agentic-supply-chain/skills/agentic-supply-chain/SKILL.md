---
name: agentic-supply-chain
description: >-
  Guide a data team to build an agentic supply chain on Databricks for their own
  business — digital twins, KPI/control tower, events, planning engines, and a governed
  agent. Use when the user wants to build, scaffold, or extend a supply-chain monitoring,
  planning, or agentic-orchestration solution on Databricks, or mentions digital twins,
  control tower, demand/inventory/procurement/production/distribution twins, or
  agentic supply chain.
---

# Agentic Supply Chain (Orchestrator)

This is the entry point for building an **agentic supply chain** on Databricks. It sequences
the work, captures the key decisions, and points to the per-stage notebooks. It is a
**guided build**, not a configurable product: you keep stable interfaces and write your own
business logic at the marked extension points.

## Mental model

Closed loop: `PLAN → EXECUTE/SOURCE → MONITOR → RESPOND → ↻ re-plan`, built on five
business **digital twins**: demand, procurement, inventory/material flow, production,
distribution/fulfillment.

The twins are the **state layer**. Everything downstream (KPIs, dashboards, events,
planning engines, agent) reads from the twins, not from raw source tables.

## Core principles (do not violate)

- **Source/gold is read-only.** All derived state goes to a separate schema (default
  `monitoring`), including the demand forecast: Step 3 writes `monitoring.demandplan` by default
  (`forecast_output_table` widget in `02`; `04` reads it via its `forecast_table` widget).
- **Agentic, not autonomous.** The agent diagnoses, recommends, simulates, and asks for
  approval. Consequential actions require a human gate.
- **Stable core, pluggable logic.** Config only for enumerable variation (source/column
  mapping, thresholds, cadence). Business logic (KPIs, event rules, planning policies, agent
  tools) lives in code with extension points.
- **Gate actions on data freshness.** If the relevant twin's data is stale or incomplete,
  the agent stops at diagnosis and escalation rather than acting.

## Build order

Copy this checklist and track progress:

```
- [x] Step 1: Foundation — monitoring schema
- [x] Step 2: Data profiling & gap analysis — map sources, profile, assess readiness, find gaps
- [x] Step 3: Generate demand forecast (optional — only if a demand forecast is missing)
- [x] Step 4: Digital twin state layer (demand, inventory, procurement, production, distribution)
- [x] Step 5: KPI / control tower / twin views (AI/BI dashboard + Genie + network app)
- [~] Step 6: Events + alerts (events table DONE; alert routing next)
- [x] Step 7: Planning engines (inventory policy + MRP + finite production scheduling + capacity pass / PO messages + distribution plan / deployment DONE; scenario re-run engine with Step 8)
- [x] Step 8: Plan-of-record + scenario store (Lakebase; scenario re-run engine + approval UI next)
- [ ] Step 9: Agentic orchestration
```

### Step 1 — Foundation (do before anything else)
Create the derived schema. (The shared `events` inbox is added later, in Step 6,
alongside event detection.)
Notebook: `notebooks/00_setup_monitoring_schema.ipynb`.

### Step 2 — Data profiling & gap analysis
Map each source table to the canonical role and profile it (row counts, date span, empties,
freshness). This tells you what is ready, what is empty (e.g. an existing-but-empty forecast
table), and what must be synthesized. Do this before forecasting or building any twin.
Notebook: `notebooks/01_source_mapping_and_readiness_assessment.ipynb`.

### Step 3 — Generate demand forecast (optional)
The demand forecast is an **input** to the Demand Twin and everything downstream. **Skip this
step if a populated demand forecast already exists** (check Step 2). Run it only when the
forecast is missing or empty — e.g. a target table exists but has no rows.
Notebook: `notebooks/02_generate_demand_forecast.ipynb`.
Use a Databricks-native forecasting approach (distributed per series). **Do not** use
`ai_forecast` or AutoML — use a pluggable model function so teams can swap the model.
The rolling-origin backtest is stored on the forecast rows themselves (`BacktestWMAPE` / `BacktestBias` /
`BacktestMAE` / `BacktestPICoverage` / `BacktestPoints`, one value per series), so there is no separate accuracy table;
`04` reads them for the demand twin. The per-horizon error sets go to `monitoring.demand_forecast_error_sets` (for `11`).

### Step 4 — Digital twin state layer
Build five separate twins, **one notebook per twin**, in this order (each is independently
runnable and schedulable):

```
- [ ] 03_planning_config.ipynb     -> planning_config            (governed params + supplier / carrier limits — run BEFORE the twins)
- [ ] 04_demand_twin.ipynb         -> demand_twin_current        + demand_twin_metrics_timeseries
- [ ] 05_inventory_twin.ipynb      -> inventory_twin_current     + inventory_twin_metrics_timeseries
- [ ] 06_procurement_twin.ipynb    -> procurement_twin_current   + procurement_twin_metrics_timeseries
- [ ] 07_production_twin.ipynb     -> production_twin_current    + production_twin_metrics_timeseries
- [ ] 08_distribution_twin.ipynb   -> distribution_twin_current  + distribution_twin_metrics_timeseries
- [ ] 09_relationship_layer.ipynb  -> v_network_nodes            + v_network_edges (graph views)
```

Seed **`03_planning_config`** first (governed thresholds/params the twins read via `cfg(...)`),
then start with **demand** then **inventory** (inventory connects everything), then procurement,
production, distribution. (`03_planning_config` is described in detail under Step 6 — it is
numbered early so its parameters exist before any detection notebook consumes them.)

**Reproducible per-twin procedure** (follow for every twin notebook):
1. **Config cell** — `source_*` / `target_*` / `monitoring_schema` widgets, plus a source
   column mapping block (`COL_*`) and a `REFRESH_ID`. Only this cell changes per business.
2. **Build inputs** — read from `gold` (+ other twins/forecast where the twin *consumes*,
   never redefines, their metrics) into temp views. Exclude rejected/irrelevant rows.
3. **`<twin>_twin_current`** — one row per the twin's natural key (the series/entity grain),
   carrying that twin's owned metrics (see "Twin ownership"), context, freshness
   (`as_of_date`, `source_max_event_date`), and `refresh_id` / `generated_at`.
4. **`<twin>_twin_metrics_timeseries`** — curated per-period metrics for the twin (trends,
   anomaly, plan-vs-actual), **not** a blind full copy of current. Include a `period_type`
   where past vs forward (forecast/projection) coexist.
5. **Write** both with `mode("overwrite")` + `option("overwriteSchema","true")` — twins are
   **rebuilt deterministically from source each run (idempotent)**. Add a table `COMMENT`.
6. **Verify** — sample `current` and show timeseries row counts by `period_type`.

**Conventions:** pure SQL/DataFrame (serverless-safe — no `.cache()`/`.persist()`); read
`gold`, write `monitoring`; keep the canonical output columns stable, change only how they
are computed; mark business logic with `# TODO — EXTEND for your business`.

Status: **all five twins done** (`04_demand` / `05_inventory` / `06_procurement` /
`07_production` / `08_distribution`).

### Step 5 — KPI / control tower / twin views
Derive KPIs from the twins (not raw source). Build dashboards + Genie + **direct twin views**
so users can inspect twin state, history, dependencies, and risk — not only KPIs.

**KPI layer — DONE.** Two governed surfaces, each with a reproducible notebook (source of truth).
Deploy against your target workspace's CLI profile. Make sure the workspace MCP server config
(`.cursor/mcp.json`) points at the same profile; if MCP tools aren't reachable, reload the MCP
server or use the CLI/SDK as the notebooks do. KPIs are computed directly over the `*_twin_current`
tables in the dashboard dataset SQL and by Genie. (An earlier version also built one UC metric view per
twin; nothing read them, so they were dropped. Add metric views back only when several consumers must
share the same KPI definitions.)
1. **AI/BI dashboard** "Supply Chain Control Tower" — `notebooks/16_control_tower_dashboard.ipynb`
   (deploys via SDK `POST /api/2.0/lakeview/dashboards` then `/published`). 7 datasets (tested first),
   cross-twin KPI counters + per-domain bar charts + detail tables. Rules: **test every dataset SQL
   before deploying**; widget `fields[].name` must equal `encodings.fieldName`.
2. **Genie Space** "Supply Chain Digital Twins" — `notebooks/17_genie_space.ipynb` (builds the
   `serialized_space`: `version: 2`, `data_sources.tables` [**sorted by identifier**],
   `instructions.text_instructions`; creates via `POST /api/2.0/genie/spaces`). Points at the 10 twin
   tables (`*_twin_current` + `*_twin_metrics_timeseries`) with tailored guidance (grain per twin,
   rate 0-1 vs pct 0-100, risk flags, data caveats).

**Twin network views (interactive graph + node drilldown) — DONE (Option C).** The twins are
exposed as one typed graph and the app lets users drill into any node's operational data.
1. **Relationship layer (views-first, in `monitoring`)** — notebook `notebooks/09_relationship_layer.ipynb`:
   - `v_network_nodes` — typed nodes (`RAW_MATERIAL`/`FINISHED_GOOD` [materials split by type:
     ROH/HIBE vs FERT/HALB/HAWA-or-produced, `node_id` stays `MATERIAL:<matnr>`], `SUPPLIER`, `PLANT`,
     `WORK_CENTRE`, `CHANNEL`, `CUSTOMER`, `REGION`), each carrying its twin `status`
     (GREEN/AMBER/RED) + `metric_json`.
   - `v_network_edges` — typed edges (`SUPPLIES`, `COMPONENT_OF` [BOM], `PRODUCED_AT`, `STOCKED_AT`,
     `ROUTED_THROUGH`, `SHIPS_TO`, `SOLD_TO`), carrying `weight` (volume) + `attrs_json` (lead time / OTIF / share).
   - `v_material_bom_edges` — **planning-grade BOM** (parent→component with `qty_per`, `scrap`, `comp_uom`,
     material types, level) for active BOMs. Graph-lossy `v_network_edges` is for viz; this is what the **MRP
     engine (nb 13) reads** instead of `gold.billofmaterials`, so downstream engines stay on `monitoring`.
   - Plain UC **views** over `gold` + the twins (live, no copy). Column comments declared inline in
     the `CREATE VIEW` header. Shared graph API for the app, Genie, and the agent.
   - Current shape (21-material demo): **92 nodes / 206 edges, 0 dangling**.
2. **App (Twin Explorer) "Network" tab** (`apps/twin_explorer/network.py`) using **`streamlit-agraph`**:
   - **Layered layout:** nodes are placed in fixed twin columns (physics off, small deterministic
     jitter), ordered upstream → downstream — **Procurement · Raw materials · Production · Finished
     goods · Distribution · Demand** — chosen so edges flow (mostly) left → right. Each column has an
     in-canvas header (`HEADER:<col>` text nodes, ignored on click). Node colour = twin `status`,
     shape = node type (finished goods drawn larger than raw).
   - **Inventory is not a column.** `PLANT` nodes + `PRODUCED_AT`/`STOCKED_AT` edges are excluded
     (`EXCLUDE_TYPES`); inventory levels surface on the **MATERIAL** node instead — they set its
     RED/AMBER/GREEN status, appear in the hover tooltip (`on_hand`, `min_days_of_cover`), and get an
     "Inventory" tab in the click drilldown.
   - **Material-centric ego graph** (default): pick a material → its 1–3-hop neighbourhood.
   - **Domain networks** (toggle): presets over edge types (Source / Make / Stock / Deliver / Whole).
   - **Click-to-drill:** `agraph()` returns the clicked node id → `backend.node_drilldown()` shows that
     node's `metric_json` + its `_twin_current` rows (per relevant twin, tabbed). Selection persists
     in `st.session_state["net_selected"]`.
3. **Data limits:** distribution edges resolve to ship-to **region** (no outlet/DC network — missing
   `distribution_network_master`); `ROUTED_THROUGH` uses the header primary work centre only (no full
   routing master); `SOLD_TO` uses the per-series top customer; BOM edges from `gold.billofmaterials`.

> **Fix applied while building this (2026-07):** the production twin joined work centres on
> `productionorders.PrimaryWorkCentre_ARBID_Item`, which is **entirely NULL** in the source. The
> correct key is the header field `productionordersheader.PrimaryWorkCentre_ARBID`
> (matches `workcentres.WorkCentreObjectID_OBJID`). `07_production_twin.ipynb` now joins on the
> header field, so `primary_work_centre` / `is_bottleneck` populate and `ROUTED_THROUGH` edges exist.

### Step 6 — Events + alerts
Convert KPI/twin abnormalities into one shared `monitoring.events` table (not per-twin event
tables). Route by function, severity, owner, status.

**Thin events layer — DONE.** `notebooks/10_events.ipynb` → `monitoring.events`. Derives typed
events from the `*_twin_current` tables (SUPPLIER_RISK / LOW_OTIF, BOTTLENECK / LOW_YIELD,
FULFILLMENT_RISK / LOW_FILL, FORECAST_DRIFT) with a common shape, deterministic `event_id`
(`sha2(event_type|entity_id|plant|channel)`), default `owner`/`status='open'`; thresholds are config at the top.
**Ownership rule:** every notebook that writes events deletes and re-appends **only its own event types**
and never edits another notebook's rows — `10` the twin detections, `11` STOCKOUT / LOW_COVER / OVERSTOCK
(with the policy's `recommended_action`), `12` / `13` / `14` their planning exceptions. Any notebook can
be re-run alone without losing or duplicating anyone else's events.
Mutable status/ownership workflow moves to Lakebase in Step 8. Surfaced as an **Events tab** in the
Twin Explorer app (`apps/twin_explorer` — filter by function/severity/status; drill to the affected
entity's twin rows via `backend.node_drilldown`).

> **Threshold consolidation — DONE (Option 3).** All tunable parameters (detection thresholds +
> inventory-policy defaults) live in one governed table, **`monitoring.planning_config`**, built by
> `notebooks/03_planning_config.ipynb` (key–value with `scope_type`/`scope_value` overrides;
> `MATERIAL` > `MATERIAL_GROUP` > `PLANT` > `GLOBAL`). Twins (`05`/`06`/`08`) and events (`10`) read their thresholds through a
> `cfg(key, default)` helper (falls back to the built-in default). It is numbered **`03`** — before
> the twins — so its parameters exist before any detection notebook consumes them; the `cfg(...)`
> fallback remains only as a safety net. Data-derived params (lead time, demand stats) stay
> in the twins and are **not** duplicated here. The planning engine reads its parameters
> (`service_level`, `review_period_days`, MOQ, costs, ...) from the same table. The same table holds the
> limits the source lacks: `SUPPLIER_MATERIAL` rows (`scope_value = supplier|material[|plant]`; weekly capacity, MOQ,
> order multiple) and `CARRIER` rows (weekly kg). Each run replaces only the `GLOBAL` rows; limit rows are never
> overwritten, and demo rows (`updated_by = 'demo_seed'`) are inserted only when missing.

### Step 7 — Planning engines
Inventory policy → MRP → finite production scheduling → distribution planning → scenarios.
Heuristic/MRP-first; add targeted optimization (e.g. OR-Tools) on high-value trade-offs.

**Inventory policy engine — DONE.** `notebooks/11_inventory_policy.ipynb` → `monitoring.inventory_policy`
(per material × plant) + its own `STOCKOUT` / `LOW_COVER` / `OVERSTOCK` events (flags from the inventory twin,
policy message as `recommended_action`, same event ids as before). v1 is a **distribution-free / split-conformal reorder point**:
`S* = μ_X + SS`, where `μ_X` is the point forecast summed over the protection interval `P = L + R`
(`L = ⌈avg_lead_time_days/7⌉` weeks from the procurement twin, `R = review_period_days` from
`planning_config`) and `SS = max(0, Q̂_SL(e_P))` is the conformal quantile of the cumulative `P`-step
forecast errors. Full method + assumptions: **`inventory_policy_model.html`**. This required
**extending `02`** to emit `monitoring.demand_forecast_error_sets` (per-series cumulative error sets for
horizons `h=1..H` from the rolling-origin backtest — the conformal calibration data; `11` selects `h=P`).
**Scope = by demand independence** (reorder point is an independent-demand technique): it covers stocked
items that have a **sales demand forecast**. Replenishment mode then follows sourcing — purchased sold
items → `PO` (supplier lead time from the procurement twin); produced sold items → `PRODUCTION` (production
lead time from the production twin; the order-up-to level is an **MPS signal** for the scheduler). Items
with **dependent demand only** (components/intermediates consumed in production — packaging, dairy, bulk)
are tagged `MRP_DEPENDENT` and get **no** reorder point — their demand is netted by the **MRP engine**
(BOM explosion of the finished-goods plan, next). For an item with both independent and dependent demand
(e.g. green beans sold *and* roasted), the engine covers only the independent (sales) portion; MRP adds
the dependent portion. **Explicit assumptions** (documented in `inventory_policy_model.html`): primary
supplier = largest PO volume (single-source); lead time = mean recorded actual rounded up to whole weeks
(min 1), lead-time variability ignored; position = on-hand + on-order, backorders excluded; `μ_X` from the
sales forecast only. `# TODO — EXTEND`: time-series conformal (EnbPI/ACI), lead-time variability,
fill-rate targets, real-time feeds (`R→0`).

**MRP / supply plan — DONE (time-phased, consistent with `11`).** `notebooks/13_mrp.ipynb` →
`monitoring.mrp_plan` (weekly grain, `pass = 'unconstrained'`; this pass rewrites the whole table, so a feasible pass
built on an older run never lingers). It **consumes the
nb 11 policy** (`order_up_to_level` `S*` + `safety_stock`) and applies it **week by week** across the horizon:
walk projected inventory forward using the **weekly** demand forecast; each week, if the projected balance drops
below safety, plan a receipt — **make-to-stock finished** order up to `S*`, **make-to-order finished** (beverages,
no stock/policy) lot-for-lot to demand, **components** lot-for-lot to safety; lead-time-offset the *release*
(`t − L`, clamp to week 1 = `past_due`); **explode** each parent's weekly release through
`monitoring.v_material_bom_edges` (planning BOM, nb 09 — not gold; low-level coded so shared components like green
beans net once). **Consistency:** **week 1 of the MRP plan equals nb 11's "order now?" decision** (verified: both
0 for the overstocked roasted-500g), and the 13-week sum is the horizon requirement — so `11` and `13` agree.
**Key point:** the order-up-to stays lead-time-sized; the horizon is covered by *re-applying* the short policy per
week, not by targeting 13 weeks of stock. v1 caveats: **infinite capacity** (nb 14 then schedules the production orders
against line capacity); **open purchase orders are dated scheduled receipts** (`monitoring.procurement_open_receipts`
from nb 06 — one row per PO line the source has not closed, `IsDelivered = false`; placed in its due week, overdue
→ week 1; lines closed short are `short_closed_qty`, not supply), so week 1 equals nb 11 unless an open PO is due
later in the horizon; open *production* orders still fold into week 1 (none in data); **UOM**
normalized within a family (cross-family flagged `uom_mismatch` — e.g. milk ML vs stock L). **Known limitation:**
mixed-demand items (green beans, sold *and* roasted) still share physical stock across `11` (independent) and `13`
(dependent, lot-for-lot to nb 11 safety) — reconcile in **S&OP/IBP**. `# TODO — EXTEND`:
pegging, lot-sizing policies.

**Finite-capacity production schedule — DONE (heuristic v1).** `notebooks/14_production_schedule.ipynb` →
`monitoring.production_schedule` (one row per order) +
`CAPACITY_OVERLOAD` / `LATE_PRODUCTION` events (deterministic `event_id`, replaced each run; an overload event carries that work centre's weekly load in `attrs_json`). Scope = the work centres
in widget `work_centres` (default `ROASTER,PACKING`). Each weekly MRP `planned_order_receipt` for a routed material is
split into `ceil(qty / typical order size)` equal orders (typical size = median historical
`productionorders.PlannedQuantity_PSMNG`); each order costs the routing's full `CapacityLoadMinutes` ×
`OccupiedCapacityCount` (**quantity-invariant** — never scale it per unit). Window: MRP receipts are available at the
**start** of their week, so due = MRP receipt week − 1 (receipts needed in week 1 are due in week 1, flagged
`mrp_past_due`); earliest start = min(receipt week − `lead_time_weeks`, due − `sched_max_pull_forward_weeks`) (≥ 1).
Capacity per week = `sched_working_days_per_week` × `EffectiveDailyCapacityMinutes` × `sched_max_utilisation` (all in
`planning_config`). Heuristic, forward week by week: load orders due now or overdue (earliest due first); if any of the
next `sched_max_pull_forward_weeks` weeks needs more than capacity, pull its orders forward (setup groups already
running first); leftovers roll over and become late. Within a week, setup groups run in the minimum-changeover
permutation from the previous week's end state (`setupmatrix` minutes × `AZNOR`, line-wide; a missing pair costs the
work centre's worst transition). Effective minutes map proportionally onto the Mon–Fri shift for start/finish
timestamps. nb 15 loads the schedule as a `PRODUCTION` plan version. Current run: 411 orders; the roast due in week 9
needs 164% of capacity, the scheduler pulls 26 orders into week 8 (90% loaded) and nothing is late; packing peaks at
13%. v1 limits: no factory-calendar holidays, roast → pack precedence only at week level, café stations not scheduled.
`# TODO — EXTEND`: OR-Tools CP-SAT, holidays, order-level precedence.

**MRP capacity pass + PO messages + supplier limits — DONE (report v1).** Closes the loop from the schedule back
to purchasing. `notebooks/06_procurement_twin.ipynb` puts the supplier facts MRP needs on `procurement_twin_current`
(supplier × material): planning `lead_time_weeks`, `p80_lead_time_days`, latest `unit_price` (full PO history), plus
`weekly_capacity` / `min_order_qty` / `order_multiple` from the `SUPPLIER_MATERIAL` rows of `planning_config`
(plant-specific row beats an all-plants row; no row = unconstrained; limit rows that match no supplier × material are
printed as warnings). No such master exists in gold, so nb 03 inserts **demo seed** rows for the bean and bag/label
suppliers only when missing (`is_synthetic` on the twin; widget `seed_demo_supplier_overrides`) — replace them with real
master data (e.g. SAP EINE `NORBM` / `MINBM` / `BSTRF`). No engine code references specific supplier or material ids.
The job runs `13_mrp` a second time with widget `capacity_pass=true` (after `14`); it writes the `pass = 'feasible'` rows
of `monitoring.mrp_plan` (replaces only those rows): routed materials are **fixed to the finite schedule** (start week
consumes components, receipt at the start of the next week), components re-netted, and purchased materials **sourced
against the supplier limits** — cheapest active supplier that can deliver on time with capacity left, MOQ / multiple
rounding, split across suppliers when one is full, else earlier, else late (`shortage_qty`). Each row's
`supplier_allocations` column lists the planned purchases arriving that week (supplier, qty, price, release week,
`NEW_PO` / `RELEASE_NOW` / `LATE_SUPPLY`, `is_late`, `is_split`). Open PO lines are pegged FIFO to the week they are
really needed. Only lines that need action become `PO_ACTION` events (one per action, owner Buyer, details in
`attrs_json`): `EXPEDITE` / `DEFER` (beyond `po_reschedule_tolerance_weeks`) / `CANCEL_REVIEW` on open lines and
`RELEASE_NOW` / `LATE_SUPPLY` planned purchases; lines that are on time and routine `NEW_PO` purchases are not events.
`MATERIAL_SHORTAGE` events too. Recommendations only — nothing is sent to suppliers. nb 15 loads the feasible pass as the
`SUPPLY` version (engine `mrp_capacity_pass`) when it was built on the current unconstrained run. Current run: 7 DEFER +
1 CANCEL_REVIEW on open PO lines (bags, cups, lids, labels), 52 NEW_PO, 3 RELEASE_NOW and 2 LATE_SUPPLY (milk needed in
week 1); 5 shortages, all already past due at plan start. v1 limits: shortages are reported, not re-scheduled (no
iteration back into nb 14); supplier limits are demo seed values.
**Input-change test (2026-12-03, scratch schema `monitoring_stress`):** retail-500g demand ×3, one bag PO slipped from
week 2 to week 10, Bagworks capacity cut to 1,000/week in `planning_config`, roaster at 60% → bag POs flipped from
DEFER / CANCEL_REVIEW to EXPEDITE / OK, 22 LATE_SUPPLY planned purchases (bags limited to 1,000/week after the 6-week
lead time), roaster orders late / unscheduled, and shortages raised for roast, bags and labels.

**Distribution plan + deployment — DONE (heuristic v1).** `notebooks/12_distribution_plan.ipynb`, run twice.
`mode=plan` (before `13`): the shipped-channel forecast (widget `ship_channel`, default `20`) is split per site × service
level by historical share (`outbounddeliveries` ⋈ `transportrequirements`, last `history_days`), converted to kg (weight per
unit from the same history) and booked week by week on the site's usual carrier against weekly capacity from
the `CARRIER` rows of **`monitoring.planning_config`** (nb 03; carrier capacity is not in gold, so demo seed rows, flagged
`demo_seed`). Lanes, transit days and rates come from `freightlanes` (valid at plan start). When a carrier is full:
ship up to `dist_max_pull_forward_weeks` earlier on the same carrier → switch to a lane carrier that is as fast or
faster, cheapest first (never downgrade) → late in the next week → `UNSHIPPED` at the horizon end. Writes
`monitoring.distribution_plan` (status `ON_PLAN` / `PULLED_EARLY` / `CARRIER_SWITCH` / `LATE` / `UNSHIPPED`, freight cost),
plus `CARRIER_OVERLOAD` (weekly kg per carrier in `attrs_json`) / `LATE_DELIVERY`
events. **Propagation:** `13` reads `distribution_plan` and moves each shipped quantity from its need week to its ship
week when the plan's `demand_refresh_id` matches the current forecast (else prints "stale" and plans on the forecast),
and records `distribution_refresh_id` on `mrp_plan`; production (`14`) and PO messages (capacity pass) follow from that.
`mode=deploy` (second run, after the capacity pass; asserts it was built on this distribution run): fill rate per week = 1 − new
shortage that week ÷ planned shipments, applied fair-share to every site → `fill_rate` / `allocated_qty` / `shortfall_qty` on the same
`distribution_plan` rows (plan `refresh_id` kept, `deployment_refresh_id` added; NULL until deployed) +
`ALLOCATION_SHORTFALL` events. nb 15 loads it as a `DISTRIBUTION` plan version. Current run: the standard carrier is
needed at 104–107% of its 450 kg every week; earlier weeks are equally full, so 333 kg moves to express (£482 extra
freight); nothing late, so production and POs are unchanged; deployment fills 100%. **Input-change test (2026-12-03,
scratch):** standard 450 → 300 kg, express 220 → 180 kg → 3,574 kg late and 2,065 kg unshipped (3,835 of 19,298
units), production down from 411 to 393 orders, open PO lines to review for cancellation 1 → 4 and deferrals 7 → 4.
v1 limits: single echelon (one plant → wholesale sites), forecast-based (not order-based), constant weekly carrier
capacity, shortfalls reported not re-planned. `# TODO — EXTEND`: cost-optimal lane assignment, outlet / DC network,
order-based near-term plan.
**Planning outputs (one table per grain, 5 tables):** `inventory_policy` (item), `distribution_plan` (shipment;
deploy columns from the second run of `12`), `mrp_plan` (item × week, `pass` = unconstrained | feasible, purchases in
`supplier_allocations`), `production_schedule` (order), `events` (exception; structured details such as weekly
resource load or the PO line in `attrs_json`). Writers that share a table replace only their own slice (`pass`, event types).
There is no weekly load table: overloaded weeks are in the overload events, and the full weekly load is printed by the
notebook. Run order: `10_events → 11_inventory_policy → 12_distribution_plan → 13_mrp → 14_production_schedule →
13_mrp (capacity_pass=true) → 12_distribution_plan (mode=deploy) → 15_plan_store`, as job tasks with parameters.

### Step 8 — Plan-of-record + scenario store
Use Lakebase (Postgres) for mutable plan/scenario/approval/agent-workflow state (the system of record). There are no Delta
copies of plan versions. Lifecycle: draft → simulated → recommended → approved → committed
→ monitored → superseded.

**Plan store — DONE.** `notebooks/15_plan_store.ipynb` provisions (idempotently) a Lakebase Autoscaling project
(default `agentic-supply-chain`, branch `production`, 5-min auto-suspend) and creates Postgres schema `plan_store`:
`scenario` (JSON `assumptions`, one `is_baseline`), `plan_version` (`plan_type` × scenario × engine `source_refresh_id`,
JSON `summary`), `plan_line` (material × plant × week from the engine + planner `override_*` columns),
`plan_status` / `allowed_transition` (the lifecycle as data, incl. `rejected` and `ROLLBACK`), append-only
`plan_transition_log` (actor, `actor_type` human/agent/system, `agent_trace_id`), `event_workflow` (mutable
status/owner/note per `event_id`; new events inserted, human edits never overwritten). The agent's tool-call log is
added in Step 9 (not pre-created). Older never-approved `recommended` versions are moved to `superseded` by `system`
when a new run lands.
**All status changes go through `plan_store.transition_plan(id, to_status, actor, actor_type, comment, trace)`**, which
validates the move, **rejects APPROVE / COMMIT / REJECT / ROLLBACK unless `actor_type='human'`**, supersedes the previous
plan-of-record atomically, and logs the change; a partial unique index allows **one committed plan per `plan_type`**.
Each run loads the latest MRP run as a Baseline `SUPPLY` version (`mrp_plan` `pass = 'feasible'` from the capacity
pass when it is built on the current unconstrained run, else the unconstrained pass) and the latest
`monitoring.production_schedule` (nb 14) as a `PRODUCTION` version and the latest distribution plan (nb 12, with the
deployment columns when filled) as a `DISTRIBUTION` version → `recommended` (keyed on the engine
`refresh_id`, so re-runs add nothing), runs a guardrail check (agent approval must fail). Lakebase is the only copy of plan versions and lines: the
database is not registered in Unity Catalog (that needs `CREATE CATALOG` on the metastore), so the app and the agent
read it through Postgres; register it later to query it from SQL. Run after `12`–`14`. Current state: the 2026-11-28
MRP baseline (`SUPPLY`) and the first finite schedule (`PRODUCTION`) are the committed plans of record (approved +
committed by a planner 2026-11-28); the 2026-11-12 baseline is superseded and the 2026-10-30 one was rejected. The
2026-12-03 capacity-feasible `SUPPLY` plan, the re-run `PRODUCTION` schedule and the first `DISTRIBUTION` plan are `recommended`, awaiting a planner. `# TODO — EXTEND`: scenario re-run engine (apply `assumptions` → re-run 11/13 into a new
version), plan-vs-actual monitor (`committed → monitored`), approval UI in the Twin Explorer, register Lakebase in Unity Catalog.

### Step 9 — Agentic orchestration
Deploy a Model Serving agent with **narrow governed tools** (read state, run scenario,
draft action, request approval, commit approved action). Trace with MLflow. Enforce the
guardrails below.

## Key decisions (recommended defaults)

| Decision | Default | Why |
|----------|---------|-----|
| Twin storage | Delta in Unity Catalog | Analytical scans, history, dashboards, governance |
| Plan / agent workflow state | Lakebase (Postgres) only | Mutable, transactional, app-driven |
| Twin granularity | five separate twins | Business clarity, ownership, domain agent tools |
| Relationship/network objects | views first, materialize later | Avoid premature complexity |
| Events | one shared `events` | Single inbox for agents/alerts |
| Refresh | scheduled near-real-time (e.g. 30 min) | Check freshness before acting |
| Forecasting | pluggable Databricks-native model | No `ai_forecast`/AutoML; swappable |

## Twin ownership (avoid duplicating metrics)

- **Demand Twin** owns demand and forecast (firm/open demand, backlog, forecast, error, volatility).
- **Procurement Twin** owns inbound supplier state (POs, receipts, OTIF, lead time, risk).
  Reliability rates (OTIF / on-time / in-full) are computed **line-level** by default; a
  **quantity-weighted** variant (weight each PO line by quantity) is an optional extension.
- **Inventory Twin** owns stock position, availability, days-of-cover, projections, ATP.
- **Production Twin** owns manufacturing execution/capacity (WIP, yield/scrap, work-centre load, bottleneck).
  Caveats: quality percents (yield/scrap/first-pass) are **unweighted** item-level averages
  (qty-weighted is an optional extension); header metrics (cost variance, schedule adherence,
  on-time start, lead-time hours) are averaged across items; `open_order_count` counts an order
  open if any item is undelivered; `primary_work_centre` is representative and `is_bottleneck`
  is the OR across work centres; lead-time figures are **recorded actuals**, not a scheduler
  (finite scheduling needs the missing routing master + setup matrix). Facts filtered to
  `AUTYP='10'` / not-deleted; current = last 365 days by production date, time-series = full history.
- **Distribution Twin** owns outbound fulfillment (deliveries, OTIF, fill rate, fulfillment risk).
  Caveats: `fill_rate` is qty-weighted but on-time/in-full/OTIF/partial rates are **line-level**
  (qty-weighted OTIF is an optional extension); `otif_rate` treats NULL on-time as not-on-time
  while `on_time_rate` excludes NULLs; `avg_transit_days` is a derived estimate, not carrier data;
  current windows by delivery-creation date, time-series buckets by goods-issue date. Coverage is
  limited by delivery data (only a few materials — see readiness).

Other twins may **consume** these values but must not redefine them.

## Agent guardrails

- Check twin/source freshness before recommending or acting.
- Require human approval for: committing plans, changing schedules, expediting POs, sending
  supplier/customer messages.
- Every recommendation cites evidence: KPI deviation, impacted entities, root-cause
  hypothesis, scenario comparison, expected service/cost impact.
- Fail-safe: if data is stale, policy params are missing, or a solver fails — stop at
  diagnosis and escalation; do not invent a plan or act.

## Adapting to a new business

1. Set your source catalog/schema and table/column mapping in each notebook's Config cell.
2. Keep the canonical twin output columns stable; change only how they are computed.
3. Replace business logic at `# TODO — EXTEND for your business` markers (KPI formulas,
   event rules, planning policies, agent tools).
4. Use the CoffCoff fill-ins (`mickmickstableawscoff_catalog.gold`) as a worked example.

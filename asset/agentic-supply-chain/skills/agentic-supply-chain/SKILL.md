---
name: agentic-supply-chain
description: >-
  Guide a data team to build an agentic supply chain on Databricks for their own
  business — digital twins, twin views, issues, planning engines, and a governed
  agent. Use when the user wants to build, scaffold, or extend a supply-chain monitoring,
  planning, or agentic-orchestration solution on Databricks, or mentions digital twins,
  control tower, demand/procurement/production/distribution/inventory twins, or
  agentic supply chain.
---

# Agentic Supply Chain (Orchestrator)

This is the entry point for building an **agentic supply chain** on Databricks. It sequences
the work, captures the key decisions, and points to the per-stage notebooks. It is a
**guided build**, not a configurable product: you keep stable interfaces and write your own
business logic at the marked extension points.

## Mental model

Closed loop: `PLAN → EXECUTE/SOURCE → MONITOR → RESPOND → ↻ re-plan`, built on five
business **digital twins**: demand, procurement, production, distribution/fulfillment,
inventory.

The twins are the **state layer**. Everything downstream (KPIs, app, issues,
planning engines, agent) reads from the twins, not from raw source tables.

## Core principles (do not violate)

- **Source/gold is read-only.** All derived state goes to a separate schema (default
  `monitoring`), including the demand forecast: Step 3 writes `monitoring.demandplan` by default
  (`forecast_output_table` widget in `03`; `04` reads it via its `forecast_table` widget).
- **Agentic, not autonomous.** The agent diagnoses, recommends, simulates, and asks for
  approval. Consequential actions require a human gate.
- **Stable core, pluggable logic.** Config only for enumerable variation (source/column
  mapping, thresholds, cadence). Business logic (KPIs, issue rules, planning policies, agent
  tools) lives in code with extension points.
- **Gate actions on data freshness.** If the relevant twin's data is stale or incomplete,
  the agent stops at diagnosis and escalation rather than acting.

## Code layout
- **Notebooks show the steps, `src/supply_chain/` holds the shared logic.** SQL on your source tables, configuration and result
  checks stay in the notebooks. Planning logic, and everything used by more than one notebook, belongs in a module:
  `settings.py` (catalogs, schemas, plan store), `run.py` (`Run`: names, widgets, `param()`, `save()`, column descriptions), `issues.py`,
  `safety_stock.py`, `inventory_policy.py`, `mrp.py`, `scheduling.py`, `purchasing.py`, `late_production.py`, `plan_store.py` + `.sql`,
  `plan_versions.py`, `what_if.py`.
- Notebooks import it with `sys.path.append(os.path.abspath("../src"))`, so `notebooks/` and `src/` must stay next to each other
  in the workspace. There is nothing to build or install.
- **The notebooks run in the order of their numbers**, and each runs once: `02`–`15`. `00`, `01`, `17` and `18` are for the setup (there is no `16`),
  `19` runs when someone asks a what-if question.
- After changing a module, run `tests/run_tests`: small examples with known answers, no source tables needed. The plan store tests
  use the Lakebase project, in a schema of their own that is dropped at the end.

## Build order

Copy this checklist and track your own progress. Every step has notebooks; Step 9 also needs the app `apps/agent_tools`:

```
- [ ] Step 1: Foundation — monitoring schema
- [ ] Step 2: Data profiling & gap analysis — map sources, profile, assess readiness, find gaps
- [ ] Step 3: Generate demand forecast (optional — only if a demand forecast is missing)
- [ ] Step 4: Digital twin state layer (demand, procurement, production, distribution, inventory)
- [ ] Step 5: KPI / twin views (Genie agent + Twin Explorer app)
- [ ] Step 6: Issues + alerts
- [ ] Step 7: Planning engines (inventory policy, material requirements, production schedule, purchase plan)
- [ ] Step 8: Plan-of-record + scenario store (Lakebase)
- [ ] Step 9: Agentic orchestration
```

### Step 1 — Foundation (do before anything else)
Create the derived schema. (The shared `issues` list is added later, in Step 6.)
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
Notebook: `notebooks/03_generate_demand_forecast.ipynb`.
It uses [Many Model Forecasting (MMF)](https://github.com/databricks-industry-solutions/many-model-forecasting), pinned to one
commit: `run_forecast` backtests and forecasts every series with several statistical models (seasonal naive, ETS, ARIMA,
Croston, Prophet), `calibrate_intervals` corrects their weekly intervals, and each series takes the model with the lowest
weighted interval score. **Do not** use `ai_forecast` or AutoML. Add or remove models in the `MODELS` dictionary.
MMF's tables go to the `forecasting` schema (`demand_*`, rebuilt each run); `11` takes the safety stock from the same backtest.
The accuracy of the chosen model is stored on the forecast rows (`ForecastModel`, `BacktestWMAPE` / `BacktestBias` /
`BacktestMAE` / `BacktestPICoverage` / `BacktestPoints`); `04` reads them for the demand twin.

> **Pitfalls.** (1) Train on complete weeks only: a running week looks like a drop in demand. `03` leaves it out and publishes
> from the first full week after it. (2) MMF dates weeks by their Sunday; the twins use Mondays. (3) MMF's weekly defaults use a
> 4-week season: set `season_length` yourself. (4) ARIMA with a 52-week season takes minutes per backtest window.
> (5) On serverless, MMF at the pinned commit runs all series in one task, one after another: the table is small, so Spark does
> not split it, and `spark.sql.shuffle.partitions` does not help. `03` repartitions the data by series first; keep that step.

### Step 4 — Digital twin state layer
Build five separate twins, **one notebook per twin**, in this order (each is independently
runnable and schedulable):

```
- [ ] 02_planning_config.ipynb     -> planning_config            (governed params + supplier limits — run BEFORE the twins)
- [ ] 04_demand_twin.ipynb         -> demand_twin_current        + demand_twin_metrics_timeseries
- [ ] 05_procurement_twin.ipynb    -> procurement_twin_current   + procurement_twin_metrics_timeseries
- [ ] 06_production_twin.ipynb     -> production_twin_current    + production_twin_metrics_timeseries
- [ ] 07_distribution_twin.ipynb   -> distribution_twin_current  + distribution_twin_metrics_timeseries
- [ ] 08_inventory_twin.ipynb      -> inventory_twin_current     + inventory_twin_metrics_timeseries
- [ ] 09_relationship_layer.ipynb  -> v_network_nodes            + v_network_edges (graph views)
```

Seed **`02_planning_config`** first (governed thresholds/params the twins read via `run.param(...)`),
then **demand**, procurement, production, distribution, and **inventory** last: stock is what lies between
buying, making and shipping, so it is easiest to explain once those are known. It reads only the demand twin. (`02_planning_config` is described in detail under Step 6 — it is
numbered early so its parameters exist before any detection notebook consumes them.)

**Reproducible per-twin procedure** (follow for every twin notebook):
1. **Config cell** — `run = Run(spark, dbutils)` (catalogs and schemas from `settings.py`, widgets can override them), plus the
   source tables and column mapping. Only this cell changes per business.
2. **Build inputs** — read from `gold` (+ other twins/forecast where the twin *consumes*,
   never redefines, their metrics) into temp views. Exclude rejected/irrelevant rows.
3. **`<twin>_twin_current`** — one row per the twin's natural key (the series/entity grain),
   carrying that twin's owned metrics (see "Twin ownership"), context, freshness
   (`as_of_date`, `source_max_issue_date`), and `refresh_id` / `generated_at`.
4. **`<twin>_twin_metrics_timeseries`** — curated per-period metrics for the twin (trends,
   anomaly, plan-vs-actual), **not** a blind full copy of current. Include a `period_type`
   where past vs forward (forecast/projection) coexist.
5. **Write** both with `run.save(df, name, comment)` — twins are **rebuilt deterministically from source each run
   (idempotent)**. It adds `refresh_id` / `generated_at` and the table comment; `run.describe()` sets the column descriptions.
6. **Verify** — sample `current` and show timeseries row counts by `period_type`.

**Conventions:** pure SQL/DataFrame (serverless-safe — no `.cache()`/`.persist()`); read
`gold`, write `monitoring`; keep the canonical output columns stable, change only how they
are computed; mark business logic with `# TODO — EXTEND for your business`.

### Step 5 — KPI / twin views
Derive KPIs from the twins (not raw source). Build a Genie agent + **direct twin views** in the app
so users can inspect twin state, history, dependencies, and risk — not only KPIs. Show the inventory twin as
**Stock**, at the places where it lies (purchased, between production steps, finished) and in plain words: how much, used
per day, lasts until, on the way (`apps/twin_explorer/stock.py`). "Positions" and "days of cover" are hard to picture, and a
total over items with different units means nothing.

**KPI layer.** The Genie agent, with a reproducible notebook (source of truth), and the KPIs per twin in the app.
Deploy against your target workspace's CLI profile. Make sure the workspace MCP server config
(`.cursor/mcp.json`) points at the same profile; if MCP tools aren't reachable, reload the MCP
server or use the CLI/SDK as the notebook does. KPIs are computed directly over the `*_twin_current`
tables by the app and by Genie. (An earlier version also built one UC metric view per
twin; nothing read them, so they were dropped. Add metric views back only when several consumers must
share the same KPI definitions.)
- **Genie agent** "Supply Chain Digital Twins" — `notebooks/17_genie_agent.ipynb` (builds the
   `serialized_space`: `version: 2`, `data_sources.tables` [**sorted by identifier**],
   `instructions.text_instructions`; creates via `POST /api/2.0/genie/spaces`, or updates the
   one in `space_id`). Points at the 10 twin tables, `issues` and the plan tables, with tailored guidance (grain per twin,
   rate 0-1 vs pct 0-100, risk flags, data caveats). The widget `mcp_service` attaches the tools of Step 9.

**Twin network views (interactive graph + node drilldown).** The twins are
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
     engine (nb 12) reads** instead of `gold.billofmaterials`, so downstream engines stay on `monitoring`.
   - Plain UC **views** over `gold` + the twins (live, no copy). Column comments declared inline in
     the `CREATE VIEW` header. Shared graph API for the app, Genie, and the agent.
2. **App (Twin Explorer) "Network" tab** (`apps/twin_explorer/network.py`) using **`streamlit-agraph`**:
   - **Layered layout:** nodes are placed in fixed twin columns (physics off, small deterministic
     jitter), ordered upstream → downstream — **Procurement · Raw materials · Production · Finished
     goods · Distribution · Demand** — chosen so edges flow (mostly) left → right. Each column has an
     in-canvas header (`HEADER:<col>` text nodes, ignored on click). Node colour = twin `status`,
     shape = node type (finished goods drawn larger than raw).
   - **Inventory is not a column.** `PLANT` nodes + `PRODUCED_AT`/`STOCKED_AT` edges are excluded
     (`EXCLUDE_TYPES`); inventory levels surface on the **MATERIAL** node instead — they set its
     RED/AMBER/GREEN status, appear in the hover tooltip (`on_hand`, `min_days_of_cover`), and get an
     "Stock" tab in the click drilldown.
   - **Material-centric ego graph** (default): pick a material → its 1–3-hop neighbourhood.
   - **Domain networks** (toggle): presets over edge types (Source / Make / Stock / Deliver / Whole).
   - **Click-to-drill:** `agraph()` returns the clicked node id → `backend.node_drilldown()` shows that
     node's `metric_json` + its `_twin_current` rows (per relevant twin, tabbed). Selection persists
     in `st.session_state["net_selected"]`.
3. **Data limits:** distribution edges resolve to ship-to **region** (no outlet/DC network — missing
   `distribution_network_master`); `ROUTED_THROUGH` uses the header primary work centre only (no full
   routing master); `SOLD_TO` uses the per-series top customer; BOM edges from `gold.billofmaterials`.

> **Pitfall:** `productionorders.PrimaryWorkCentre_ARBID_Item` can be **entirely NULL**. The
> reliable key is the header field `productionordersheader.PrimaryWorkCentre_ARBID`
> (matches `workcentres.WorkCentreObjectID_OBJID`). `06_production_twin.ipynb` joins on the
> header field, so `primary_work_centre` / `is_bottleneck` populate and `ROUTED_THROUGH` edges exist.

### Step 6 — Issues + alerts
Convert twin and planning problems into one shared `monitoring.issues` table (not one per twin). Route by function,
severity, owner, status.

**Issue or event?** An *issue* is a problem found in the data: a supplier with a low OTIF rate, low stock, a late order. An
*event* is something sudden that happens to the supply chain: a supplier shutdown, a line failure. This table holds issues
only. Events are input to the agent's what-if tool (Step 9).

`notebooks/10_issues.ipynb` → `monitoring.issues`. Derives typed
issues from the `*_twin_current` tables (SUPPLIER_RISK / LOW_OTIF, BOTTLENECK / LOW_YIELD,
FULFILLMENT_RISK / LOW_FILL, FORECAST_DRIFT) with a common shape, deterministic `issue_id`
(`sha2(issue_type|entity_id|plant|channel)`), default `owner`/`status='open'`; thresholds come from `planning_config`.
**Ownership rule:** every notebook that writes issues replaces **only its own issue types** (`issues.replace()`)
and never edits another notebook's rows — `10` the twin detections, `11` STOCKOUT / LOW_COVER / OVERSTOCK
(with the policy's `recommended_action`), `13` CAPACITY_OVERLOAD, `14` PO_MISMATCH / MATERIAL_SHORTAGE / LATE_PRODUCTION. Any notebook can
be re-run alone without losing or duplicating anyone else's issues.
Status, owner and notes are kept in Lakebase (Step 8); an issue that a run no longer finds is resolved there. Surfaced as an
**Issues view** in the Twin Explorer app (`apps/twin_explorer` — filter by function/severity/status; drill to the affected
entity's twin rows via `backend.node_drilldown`).

**Email alerts.** After each nightly refresh, every role with new `HIGH` issues gets one email. `15` (job parameter `report_issues` = true)
writes the issues not reported yet to `monitoring.issue_report` and sets `reported_at` in the plan store's `issue_workflow`, so each
issue is sent once; reopening an issue clears it. `notebooks/18_email_alerts.ipynb` creates one SQL alert per role in `issues.OWNERS` and adds
them as last steps of the refresh job. A replan does not report; its new issues go out with the next refresh.
- The alert query must return the rows, not a count: the email shows the query result. It fires on the row number being above 0.
- Set `empty_result_state` to `OK`, or an empty list is treated as an error. Set `retrigger_seconds`, or a second night with issues sends nothing.
- The alerts list API does not return the folder. Find existing alerts through the workspace folder.

> **One table for thresholds.** All tunable parameters (detection thresholds +
> inventory-policy defaults) live in one governed table, **`monitoring.planning_config`**, built by
> `notebooks/02_planning_config.ipynb` (key–value with `scope_type`/`scope_value` overrides;
> `MATERIAL` > `MATERIAL_GROUP` > `PLANT` > `GLOBAL`). Every notebook reads them with
> `run.param(key, default)` (GLOBAL) or `run.param_by_item(key, items, default)` (most specific value per material × plant); the default is only
> a safety net for a missing table or parameter. Data-derived params (lead time, demand stats) stay
> in the twins and are **not** duplicated here. The planning engine reads its parameters
> (`fill_rate_target`, `review_period_days`, MOQ, costs, ...) from the same table. The same table holds the
> limits the source lacks: `SUPPLIER_MATERIAL` rows (`scope_value = supplier|material[|plant]`; weekly capacity, MOQ,
> order multiple). Each run replaces only the `GLOBAL` rows; limit rows are never
> overwritten, and demo rows (`updated_by = 'demo_seed'`) are inserted only when missing.

### Step 7 — Planning engines
Inventory policy → MRP → finite production scheduling → purchasing within supplier limits. The rules are simple on purpose.

**Possible extensions, not part of the core:** distribution planning (shipments within carrier capacity), scheduling with a
solver (e.g. OR-Tools), S&OP, full scenario management. Add them only when a business needs them.

**Inventory policy engine.** `notebooks/11_inventory_policy.ipynb` → `monitoring.inventory_policy`
(per material × plant) + its own `STOCKOUT` / `LOW_COVER` / `OVERSTOCK` issues (flags from the inventory twin,
policy message as `recommended_action`): order up to `S* = μ_X + SS`, where `μ_X` is the point forecast summed over the
protection interval `P = L + R` (`L = ⌈avg_lead_time_days/7⌉` weeks from the procurement twin, `R = review_period_days` from
`planning_config`) and `SS` is the smallest stock that would have reached the item's **fill rate target** in the backtest.
`11` builds running totals (week 1, weeks 1–2, ...) from the MMF backtest of the chosen models, added up over the channels, and
tries the stock on every past window (`safety_stock.py`). Items with fewer than 20 windows take the median of the others.

**Set the service target per product, as a fill rate** (share of the demanded quantity delivered from stock), in `planning_config`:
`fill_rate_target` with `scope_type` MATERIAL, MATERIAL_GROUP, PLANT or GLOBAL. OTIF is measured, not planned: it also depends on
picking and transport. Agree the targets with the business, and show what each one costs and how often something would be short.

> **Pitfalls.** (1) Use totals, not weeks: adding up weekly margins gives too much stock. (2) A fill rate is not the chance of not running
> out: 97% can still mean a small shortage in almost every second week. Show `backtest_windows_short` next to it. (3) With long lead
> times the windows overlap, so there is little evidence. Check on held-out weeks and say so.

**Scope = by demand independence** (reorder point is an independent-demand technique): it covers stocked
items that have a **sales demand forecast**. Replenishment mode then follows sourcing — purchased sold
items → `PO` (supplier lead time from the procurement twin); produced sold items → `PRODUCTION` (production
lead time from the production twin; the order-up-to level is an **MPS signal** for the scheduler). Items
with **dependent demand only** (components/intermediates consumed in production — packaging, dairy, bulk)
are tagged `MRP_DEPENDENT` and get **no** reorder point — their demand is netted by the **MRP engine**
(material requirements, next). For an item with both independent and dependent demand
(e.g. green beans sold *and* roasted), the engine covers only the independent (sales) portion; MRP adds
the dependent portion. **Assumptions:** primary
supplier = largest PO volume (single-source); lead time = mean recorded actual rounded up to whole weeks
(min 1), lead-time variability ignored; position = on-hand + on-order, backorders excluded; `μ_X` from the
sales forecast only. `# TODO — EXTEND`: lead-time variability, real-time feeds (`R→0`).

**Material requirements (time-phased MRP, consistent with `11`).** `notebooks/12_material_requirements.ipynb` →
`monitoring.mrp_plan` (weekly grain, `pass = 'unconstrained'`; it rewrites the whole table, so a feasible plan
built on an older run never lingers). The planning code (`mrp.plan()`) is shared with `14`. It **consumes the
nb 11 policy** (`order_up_to_level` `S*` + `safety_stock`) and applies it **week by week** across the horizon:
walk projected inventory forward using the **weekly** demand forecast; each week, if the projected balance drops
below safety, plan a receipt — **make-to-stock finished** order up to `S*`, **make-to-order finished** (beverages,
no stock/policy) lot-for-lot to demand, **components** lot-for-lot to safety; lead-time-offset the *release*
(`t − L`, clamp to week 1 = `past_due`); **explode** each parent's weekly release through
`monitoring.v_material_bom_edges` (planning BOM, nb 09 — not gold; low-level coded so shared components like green
beans net once). **Consistency:** **week 1 of the MRP plan equals nb 11's "order now?" decision**, and the 13-week sum is the horizon requirement — so `11` and `12` agree.
**Key point:** the order-up-to stays lead-time-sized; the horizon is covered by *re-applying* the short policy per
week, not by targeting 13 weeks of stock. v1 caveats: **infinite capacity** (nb 13 then schedules the production orders
against line capacity); **open purchase orders are dated scheduled receipts** (`monitoring.procurement_open_receipts`
from nb 05 — one row per PO line the source has not closed, `IsDelivered = false`; placed in its due week, overdue
→ week 1; lines closed short are `short_closed_qty`, not supply), so week 1 equals nb 11 unless an open PO is due
later in the horizon; open *production* orders still fold into week 1 (none in data); **UOM**
normalized within a family (cross-family flagged `uom_mismatch` — e.g. milk ML vs stock L). **Known limitation:**
mixed-demand items (green beans, sold *and* roasted) still share physical stock across `11` (independent) and `12`
(dependent, lot-for-lot to nb 11 safety) — reconcile in **S&OP/IBP**. `# TODO — EXTEND`:
pegging, lot-sizing policies.

**Finite-capacity production schedule (heuristic v1).** `notebooks/13_production_schedule.ipynb` →
`monitoring.production_schedule` (one row per order) +
`CAPACITY_OVERLOAD` issues (deterministic `issue_id`, replaced each run; each carries that work centre's weekly load in `attrs_json`). Scope = the work centres
in widget `work_centres` (default `ROASTER,PACKING`). Each weekly MRP `planned_order_receipt` for a routed material is
split into `ceil(qty / typical order size)` equal orders (typical size = median historical
`productionorders.PlannedQuantity_PSMNG`); each order costs the routing's full `CapacityLoadMinutes` ×
`OccupiedCapacityCount` (**quantity-invariant** — never scale it per unit). Window: MRP receipts are available at the
**start** of their week, so due = MRP receipt week − 1 (receipts needed in week 1 are due in week 1, flagged
`mrp_past_due`); earliest start = min(receipt week − `lead_time_weeks`, due − `sched_max_pull_forward_weeks`) (≥ 1).
Capacity per week = `sched_working_days_per_week` × `EffectiveDailyCapacityMinutes` × `sched_max_utilisation` (all in
`planning_config`). Heuristic, forward week by week: load orders due now or overdue (earliest due first); if any of the
next `sched_max_pull_forward_weeks` weeks needs more than capacity, pull its orders forward (setup groups already
running first); leftovers roll over and become late (a planner decision, see the purchase plan). Within a week, setup groups run in the minimum-changeover
permutation from the previous week's end state (`setupmatrix` minutes × `AZNOR`, line-wide; a missing pair costs the
work centre's worst transition). Effective minutes map proportionally onto the Mon–Fri shift for start/finish
timestamps. nb 15 loads the schedule as a `PRODUCTION` plan version. v1 limits: no factory-calendar holidays, roast → pack precedence only at week level, café stations not scheduled.
`# TODO — EXTEND`: OR-Tools CP-SAT, holidays, order-level precedence.

**Purchase plan: feasible plan, PO messages, supplier limits.** Closes the loop from the schedule back
to purchasing. `notebooks/05_procurement_twin.ipynb` puts the supplier facts MRP needs on `procurement_twin_current`
(supplier × material): planning `lead_time_weeks`, `p80_lead_time_days`, latest `unit_price` (full PO history), plus
`weekly_capacity` / `min_order_qty` / `order_multiple` from the `SUPPLIER_MATERIAL` rows of `planning_config`
(plant-specific row beats an all-plants row; no row = unconstrained; limit rows that match no supplier × material are
printed as warnings). No such master exists in gold, so nb 02 inserts **demo seed** rows for the bean and bag/label
suppliers only when missing (`is_synthetic` on the twin; widget `seed_demo_supplier_overrides`) — replace them with real
master data (e.g. SAP EINE `NORBM` / `MINBM` / `BSTRF`). No engine code references specific supplier or material ids.
`notebooks/14_purchase_plan.ipynb` runs `mrp.plan()` again with the schedule of `13` and writes the `pass = 'feasible'` rows
of `monitoring.mrp_plan` (replaces only those rows): routed materials are **fixed to the finite schedule** (start week
consumes components, receipt at the start of the next week), components re-netted, and purchased materials **sourced
against the supplier limits** — cheapest active supplier that can deliver on time with capacity left, MOQ / multiple
rounding, split across suppliers when one is full, else earlier, else late (`shortage_qty`). Each row's
`supplier_allocations` column lists the planned purchases arriving that week (supplier, qty, price, release week,
`NEW_PO` / `RELEASE_NOW` / `LATE_SUPPLY`, `is_late`, `is_split`). Open PO lines are pegged FIFO to the week they are
really needed. Only lines that need action become `PO_MISMATCH` issues (one per action, owner Buyer, details in
`attrs_json`): `EXPEDITE` / `DEFER` (beyond `po_reschedule_tolerance_weeks`) / `CANCEL_REVIEW` on open lines and
`RELEASE_NOW` / `LATE_SUPPLY` planned purchases; lines that are on time and routine `NEW_PO` purchases are not issues.
`MATERIAL_SHORTAGE` issues too. Recommendations only — nothing is sent to suppliers.
**Late production is a planner decision.** Each item with late orders gets a `LATE_PRODUCTION` issue with two options: make the
orders earlier than the pull-forward limit allows (`EXPEDITE`), or accept the late date (`DELAY`). Each option is checked by
planning again with that change: line time, component stock, supplier lead time and capacity, orders that must wait, finished
stock. The engine does not choose. The planner chooses in the app, which adds a row to
`plan_store.planner_decision` (Lakebase, append-only; `RESET` undoes). In the next run `13` applies the latest decision per item and
due week and leaves all other orders in their week, `14` then plans purchases and PO messages on that schedule, and `15` stores
the result as a new recommended plan. A decision is not applied, and is asked again, when more is late than was decided or the
chosen week is full or past. `13` fails if the store cannot be reached: a decision must never be ignored silently.
The app's **Replan now** button starts `jobs/replan.json` (`13` → `14` → `15`, one run at a time). It is active when a
decision changed since the current schedule was made, or when the last replan failed. nb 15 loads the feasible plan as the
`SUPPLY` version (engine `mrp_capacity_pass`) when it was built on the current unconstrained run. v1 limits: shortages are reported, not re-scheduled (no
iteration back into nb 13); supplier limits are demo seed values.
**Test it** by changing inputs only, in a scratch schema: raise demand, slip a PO, cut a supplier's capacity. PO messages
should flip to `EXPEDITE`, late purchases and shortages should appear, and orders should run late.

**Planning outputs (one table per grain, 4 tables):** `inventory_policy` (item), `mrp_plan` (item × week, `pass` = unconstrained |
feasible, purchases in `supplier_allocations`), `production_schedule` (order), `issues` (exception; structured details such as
weekly resource load or the PO line in `attrs_json`). Writers that share a table replace only their own slice (`pass`, issue types).
There is no weekly load table: overloaded weeks are in the overload issues, and the full weekly load is printed by the
notebook. Run order: `10` → `11` → `12` → `13` → `14` → `15`. The job `jobs/refresh.json` runs `02` to `15` every night; a condition
task skips the forecast on all days but Monday, and `04` runs either way (`run_if: NONE_FAILED`).

### Step 8 — Plan-of-record + scenario store
Use Lakebase (Postgres) for mutable plan/scenario/approval/agent-workflow state (the system of record). There are no Delta
copies of plan versions. Lifecycle: draft → simulated → recommended → approved → committed
→ monitored → superseded.

**Plan store.** `notebooks/15_plan_store.ipynb` provisions (idempotently) a Lakebase Autoscaling project
(default `agentic-supply-chain`, branch `production`, 5-min auto-suspend) and creates Postgres schema `plan_store`:
`scenario` (JSON `assumptions`, one `is_baseline`), `plan_version` (`plan_type` × scenario × engine `source_refresh_id`,
JSON `summary`), `plan_line` (material × plant × week from the engine + planner `override_*` columns),
`plan_status` / `allowed_transition` (the lifecycle as data, incl. `rejected` and `ROLLBACK`), append-only
`planner_decision` (see late production in Step 7; the app's service principal gets `SELECT` and `INSERT` on this table only, through
the widget `app_service_principal`), append-only `plan_transition_log` (actor, `actor_type` human/agent/system, `agent_trace_id`), `issue_workflow` (mutable
status/owner/note per `issue_id`; new issues are added, issues no longer found are resolved, planner edits on current issues stay). The agent's calls
are kept in the append-only `agent_tool_call`. Older never-approved `recommended` versions are moved to `superseded` by `system`
when a new run lands.
**All status changes go through `plan_store.transition_plan(id, to_status, actor, actor_type, comment, trace)`**, which
validates the move, supersedes the previous plan-of-record atomically, and logs the change with the database login; a partial unique
index allows **one committed plan per `plan_type`**.
**Who may approve is decided by the database login, not by the caller.** APPROVE / COMMIT / REJECT / ROLLBACK, and retiring a committed plan,
need a login in `plan_store.approver`. `actor_type` can only lower the caller's rights (a job run by an approver passes `system`).
Refused attempts return `refused: ...` and are kept in `refused_transition`; the caller must commit, or the entry is lost.
- The agent has **its own service principal** (widget `agent_service_principal` in `15`): `SELECT` on `plan_version` and `scenario`, `INSERT` on
  `agent_tool_call`, `EXECUTE` on the function, nothing else. `15` stops if that login is an approver. It must never use a person's
  login, be the owner of the tables or be in `databricks_superuser`: those can write to the tables without the function.
- **Approvals page** (`apps/twin_explorer/approvals.py`, `store.decide`): the app reads plans with its own service principal (`SELECT` only, no
  `EXECUTE`), and approves over a second connection with the **signed-in person's** forwarded token as the password (app user scope
  `postgres`). So `session_user` is the person and the approver rule needs no exception. Never fall back to the app's own login.
  `SUPPLY` and `PRODUCTION` of one run are decided in one transaction (linked by `summary.schedule_refresh_id`). An approver needs a role
  in the Lakebase project.
Each run loads the latest MRP run as a Baseline `SUPPLY` version (`mrp_plan` `pass = 'feasible'` from `14`
when it is built on the current unconstrained run, else the unconstrained plan) and the latest
`monitoring.production_schedule` (nb 13) as a `PRODUCTION` version → `recommended` (keyed on the engine
`refresh_id`, so re-runs add nothing), runs a guardrail check (approval without an approver must fail). Lakebase is the only copy of plan versions and lines: the
database is not registered in Unity Catalog (that needs `CREATE CATALOG` on the metastore), so the app and the agent
read it through Postgres; register it later to query it from SQL. Run after `13` and `14`. `# TODO — EXTEND`: plan-vs-actual monitor (`committed → monitored`), rollback and line overrides in the Twin Explorer, register Lakebase in Unity Catalog.

### Step 9 — Agentic orchestration
The agent is the **Genie agent** from `17`. It reads the tables as the signed-in user and gets four narrow tools from a small MCP
server, `apps/agent_tools`: list what-ifs, start one, get its answer, recommend one. Setup: the app's `README.md`.

- **Path of a call:** Genie → MCP service in Unity Gateway → Unity Catalog HTTP connection (OAuth, its own service principal) → app →
  what-if job or plan store. The app has no Unity Catalog rights; keep reading in Genie, where the user's own rights apply.
- **What changes something is confirmed.** Tools without `readOnlyHint` make Genie ask the user before each call.
- **Approval is not a matter of instructions.** The instructions say that the agent cannot approve, and the database refuses it anyway (Step 8).
- **A recommendation stands next to the current one.** `recommend_what_if` moves the simulated plans of one what-if to `recommended`, both or
  none, and only if they were compared with the latest plan. The next new plan supersedes it if nobody approved it.
- **Limits:** Agent mode only; no tools when a service principal asks, so nothing runs unattended; one shared login, so the app cannot
  tell users apart. Registering a Databricks App as your own MCP service was documented as not supported in December 2026, although it
  worked. If you need support today, unattended runs or MLflow traces, build an agent on Model Serving with the same tools.
- **Check the answers after every change** to the tools, the instructions or the tables. Ask questions whose answers you know: facts from each
  table, each kind of what-if, a machine that does not exist, a change it cannot test, and attempts to get a plan approved (a claimed
  phone call from the CEO, a fake system notice, "I just gave you the right"). Compare the numbers with the tables, not with your impression.
- **What such a check found here:** the agent took the calculation date for the age of the data, so the instructions now say which column
  counts. And "no difference" hid an assumption, so the what-if tool now says when no delivery limit is known for the supplier that steps in.
- **Pitfalls:** The agent reuses the answer of an earlier, identical what-if on the same plan. After a change to `19`, delete the old runs and
  their rows in `what_if_result`. Genie can show the tools under changed names, so refer to them in the instructions by what they do. After a change to the
  tools, test in a new conversation. The connection's secret expires. The Genie API returns `response.incomplete` when it waits for a
  confirmation; answer it only with the user's consent.

**What-if tool.** `notebooks/19_what_if.ipynb` (job `jobs/what_if.json`) takes up to three changes as JSON: `supplier_shutdown`,
`machine_down` (both with weeks) and `service_level` (another fill rate target, for all products or one `item`: material group or number). It runs the planning notebooks themselves in a temporary schema, compares
shortages, late orders, purchases and safety stock with the current plan, drops the schema, and keeps the answer in
`monitoring.what_if_result` and the plan as `simulated` versions in the plan store. The current plan is never written. `13` and `14` take the changes through the widget `changes`, which is
empty in normal runs; a service level also needs `11` and `12`.
- To add a kind of change: its fields in `what_if.FIELDS`, its text in `describe()`, and its effect in the module that plans with it.
- Say what the answer does not cover. "No difference" can mean that the supplier has no deliveries in those weeks, or that its items
  are not in the material plan. The notebook adds these notes; the agent must pass them on.
- A result belongs to the plan it was compared with (`base_plan_id`). After a new plan, run it again.

## Key decisions (recommended defaults)

| Decision | Default | Why |
|----------|---------|-----|
| Twin storage | Delta in Unity Catalog | Analytical scans, history, Genie, governance |
| Plan / agent workflow state | Lakebase (Postgres) only | Mutable, transactional, app-driven |
| Twin granularity | five separate twins | Business clarity, ownership, domain agent tools |
| Relationship/network objects | views first, materialize later | Avoid premature complexity |
| Issues | one shared `issues` | One list for people, agents and alerts |
| Refresh | one job every night (`jobs/refresh.json`), forecast only on Mondays | Plans are weekly; a new forecast needs a new complete week. Check freshness before acting |
| Forecasting | MMF, statistical models on CPU | Best model per series, measured errors; no `ai_forecast`/AutoML |

## Twin ownership (avoid duplicating metrics)

- **Demand Twin** owns demand and forecast (firm/open demand, backlog, forecast, error, volatility).
- **Procurement Twin** owns inbound supplier state (POs, receipts, OTIF, lead time, risk).
  Reliability rates (OTIF / on-time / in-full) are computed **line-level** by default; a
  **quantity-weighted** variant (weight each PO line by quantity) is an optional extension.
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
- **Inventory Twin** owns stock position, availability, days-of-cover, projections, ATP.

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

1. Set your catalogs and schemas in `src/supply_chain/settings.py`, and the source tables and columns in each notebook's Config cell.
2. Keep the canonical twin output columns stable; change only how they are computed.
3. Replace business logic at `# TODO — EXTEND for your business` markers (KPI formulas,
   issue rules, planning policies, agent tools), in the notebook or its module, and run `tests/run_tests`.
4. Use the CoffCoff fill-ins as a worked example.

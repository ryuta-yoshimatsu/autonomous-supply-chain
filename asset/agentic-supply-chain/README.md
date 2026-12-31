# Agentic supply chain: setup

What it does and what is in scope: [`docs/index.html`](../../docs/index.html).
How to build and adapt each step: [`SKILL.md`](skills/agentic-supply-chain/SKILL.md).

## What you need

- A Databricks workspace with Unity Catalog, serverless compute, a SQL warehouse and Lakebase
- Tables for sales orders, stock, purchase orders, production and deliveries
- Permission to create two schemas (default names `monitoring` and `forecasting`)
- Internet access from serverless compute: `03` and `11` install [Many Model Forecasting](https://github.com/databricks-industry-solutions/many-model-forecasting) from GitHub

## Set it up

1. Clone this repository into your workspace as a Git folder (or import `asset/agentic-supply-chain` as a whole). The notebooks need
   the `src` folder next to them.
2. Set your catalogs and schemas in [`src/supply_chain/settings.py`](src/supply_chain/settings.py). They apply to all notebooks.
3. Run `00` and `01`. The report from `01` shows which of your tables are ready and what is missing.
4. Set the names of your source tables and columns: in the **Config** cell of `03`–`08`, and in the queries of `06`–`09` and `13`.
5. If you already have a demand forecast, you can skip `03` and point `04` at it with the `forecast_table` widget. The
   safety stock in `11` also needs that forecast's backtest, in the table format that `03` writes.
6. Run `02` to `15` in order. Where your business works differently, change the code at the
   `# TODO — EXTEND for your business` markers.
7. Run `16` and `17` once to create the dashboard and the Genie space.

The notebooks are filled in for CoffCoff, a coffee roastery with SAP-style tables. Use them as a worked example.

**Every new run:** `02` to `15`, in the order of their numbers.

## Folder layout

```text
asset/agentic-supply-chain/
  README.md
  skills/
    agentic-supply-chain/SKILL.md      build guide: order, decisions, conventions, pitfalls
  notebooks/
    00_setup_monitoring_schema         creates the schema for all results
    01_source_mapping_and_readiness_assessment   checks your source tables
    02_planning_config                 thresholds, planning settings, supplier limits
    03_generate_demand_forecast        weekly forecast: several models, best one per series (MMF)
    04_demand_twin
    05_inventory_twin
    06_procurement_twin
    07_production_twin
    08_distribution_twin
    09_relationship_layer              network of the twins, bill of materials
    10_issues                          problems found in the twins
    11_inventory_policy                safety stock and order-up-to levels
    12_material_requirements           what to make and buy, and when, without limits
    13_production_schedule             orders fitted to machine capacity
    14_purchase_plan                   purchases within supplier limits, options for late orders
    15_plan_store                      plan versions, approvals and audit log in Lakebase
    16_control_tower_dashboard         creates the dashboard
    17_genie_space                     creates the Genie space
  src/supply_chain/                    code shared by the notebooks
    settings.py                        your catalogs and schemas: change these first
    run.py, issues.py                  parameters, saving tables, saving issues
    safety_stock.py, inventory_policy.py   used by 11
    mrp.py                             material planning, used by 12 and 14
    scheduling.py                      used by 13
    purchasing.py, late_production.py  used by 14
    plan_store.py, plan_store.sql      used by 13 and 15
  tests/
    run_tests                          small examples for the planning code; run it after a change
  jobs/
    replan.json                        job behind the app's "Replan now" button
  apps/
    twin_explorer/                     Streamlit app, with its own README
```

## Rules the notebooks follow

- Source tables are only read. Results go to `monitoring`, the forecast models' own tables to
  `forecasting`, and plan approvals to Lakebase.
- Running a notebook again gives the same result.
- Supplier limits start as demo values. Replace them in `planning_config` before using a plan.

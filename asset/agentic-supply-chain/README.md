# Agentic supply chain: setup

What it does and what is in scope: [`docs/index.html`](../../docs/index.html).
How to build and adapt each step: [`SKILL.md`](skills/agentic-supply-chain/SKILL.md).

## What you need

- A Databricks workspace with Unity Catalog, serverless compute, a SQL warehouse and Lakebase
- Tables for sales orders, stock, purchase orders, production and deliveries
- Permission to create two schemas (default names `monitoring` and `forecasting`)
- Internet access from serverless compute: `02` and `11` install [Many Model Forecasting](https://github.com/databricks-industry-solutions/many-model-forecasting) from GitHub

## Set it up

1. Import the notebooks into your workspace.
2. In each notebook, set the catalog, schema and source columns in the **Config** cell at the top.
3. Run `00` and `01`. The report from `01` shows which of your tables are ready and what is missing.
4. If you already have a demand forecast, you can skip `02` and point `04` at it with the `forecast_table` widget. The
   safety stock in `11` also needs that forecast's backtest, in the table format that `02` writes.
5. Run the rest in the order below. Where your business works differently, change the code at the
   `# TODO — EXTEND for your business` markers.

The notebooks are filled in for CoffCoff, a coffee roastery with SAP-style tables. Use them as a worked example.

**Run order:** `00`, `01`, `03`, `02`, `04`–`13`, `12` again with `capacity_pass=true`, `14`. Run `15` and `16` once to
create the dashboard and Genie space.

## Folder layout

```text
asset/agentic-supply-chain/
  README.md
  skills/
    agentic-supply-chain/SKILL.md      build guide: order, decisions, conventions, pitfalls
  notebooks/
    00_setup_monitoring_schema         creates the schema for all results
    01_source_mapping_and_readiness_assessment   checks your source tables
    02_generate_demand_forecast        weekly forecast: several models, best one per series (MMF)
    03_planning_config                 thresholds, planning settings, supplier limits
    04_demand_twin
    05_inventory_twin
    06_procurement_twin
    07_production_twin
    08_distribution_twin
    09_relationship_layer              network of the twins, bill of materials
    10_issues                          problems found in the twins
    11_inventory_policy                safety stock and order-up-to levels
    12_mrp                             what to make and buy, and when (runs twice)
    13_production_schedule             orders fitted to machine capacity
    14_plan_store                      plan versions, approvals and audit log in Lakebase
    15_control_tower_dashboard         creates the dashboard
    16_genie_space                     creates the Genie space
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

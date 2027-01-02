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
4. Set the names of your source tables and columns: in the **Config** cell of `03`–`08`, and in the queries of `05`–`07` and `09` and `13`.
5. If you already have a demand forecast, you can skip `03` and point `04` at it with the `forecast_table` widget. The
   safety stock in `11` also needs that forecast's backtest, in the table format that `03` writes.
6. Set your fill rate targets at the end of `02`: how much of the demand you want to deliver from stock, per product group.
7. Run `02` to `15` in order. Where your business works differently, change the code at the
   `# TODO — EXTEND for your business` markers.
8. Run `17` once to create the Genie agent. To let it run what-ifs, see [Set up the agent](#set-up-the-agent).

The notebooks are filled in for CoffCoff, a coffee roastery with SAP-style tables. Use them as a worked example.

**Every new run:** `02` to `15`, in the order of their numbers.

## Run it every night

[`jobs/refresh.json`](jobs/refresh.json) runs `02` to `15` every night at 05:00. The forecast (`03`) takes the longest, so it runs only on
Mondays, when a new complete week of sales is in. Change the time, time zone and weekday in the file, then create the job:

```bash
sed -e "s#<notebooks_dir>#/Workspace/Users/<you>/<path>/notebooks#" -e "s#<your_email>#<you>#" jobs/refresh.json > /tmp/refresh.json
databricks jobs create --json @/tmp/refresh.json
```

- The first run needs a forecast: run `03` by hand, or start the job with `forecast_weekday` set to today (1 = Monday, 7 = Sunday).
- A failed step is tried once more. If it fails again, the job stops, sends an email, and the later steps keep their last results.
- Planner decisions made during the day are used. New plans are recommendations; an approved plan is not changed.
- The weekday is read in UTC, so keep the start time later than your offset from UTC.

### Email new issues to their owners

Every issue belongs to a role: Demand Planner, Procurement Manager, Buyer, Production Planner, Logistics Manager or Inventory Planner.
Run `18` once after creating the job, with these parameters:

- `refresh_job_id`: the id that `databricks jobs create` returned
- `owner_emails`: who has which role, for example `{"Buyer": "a@company.com"}`. Addresses must be users of the workspace. Roles without
  an address go to the person who runs `18`.

After each refresh, a role with new high-severity issues gets one email that lists them. Each issue is sent once, and again only if it was
resolved and came back. If an alert step itself fails, that role gets an error email; use **Repair run** on the job to send the list.
Run `18` again after changing an address or recreating the job.

## Approve a plan

New plans wait on the **Approvals** page of the Twin Explorer app ([setup](apps/twin_explorer/README.md)), next to the figures of the current plan
of record. Approve a plan first, then make it the plan of record. Only people on the approver list can do this; the last section of `15`
shows how to add someone, and how to approve with SQL if you don't use the app.

## Ask what would happen

`19` plans again with a change and compares the result with the current plan, which stays as it is. It knows three changes: a supplier
that delivers nothing for some weeks, a machine that is down for some weeks, and another service level (fill rate target). Create its job once:

```bash
sed -e "s#<notebooks_dir>#/Workspace/Users/<you>/<path>/notebooks#" jobs/what_if.json > /tmp/what_if.json
databricks jobs create --json @/tmp/what_if.json
```

Then start it with **Run now with different parameters**, for example with this in `changes`:

```json
[{"type": "supplier_shutdown", "supplier": "V011", "from_week": 3, "to_week": 4}]
```

The result is printed in the notebook and kept in `what_if_result`. The plan behind it is saved in the plan store as `simulated`.
A run takes about 3 minutes. The notebook lists all changes and their limits.

## Set up the agent

The agent is the Genie agent from `17`, plus a small app with four tools. You ask in plain language, and it looks up the numbers, starts
a what-if after you confirm it, explains the result, and recommends the plan to the planners if you ask for that. It cannot approve a plan.

Without the app, the Genie agent only answers questions about the current state. To add the tools, follow
[`apps/agent_tools/README.md`](apps/agent_tools/README.md).

- The tools work in Genie's **Agent mode** only.
- A recommended what-if stands next to the plan of the last nightly run until a planner decides. The next new plan replaces it if nobody
  approved it.
- The nightly run does not know about a what-if. If a shutdown is real, also change the data or settings that the planning reads.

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
    05_procurement_twin
    06_production_twin
    07_distribution_twin
    08_inventory_twin                  stock: how much, how long it lasts
    09_relationship_layer              network of the twins, bill of materials
    10_issues                          problems found in the twins
    11_inventory_policy                safety stock and order-up-to levels
    12_material_requirements           what to make and buy, and when, without limits
    13_production_schedule             orders fitted to machine capacity
    14_purchase_plan                   purchases within supplier limits, options for late orders
    15_plan_store                      plan versions, approvals and audit log in Lakebase
    17_genie_agent                     creates or updates the Genie agent
    18_email_alerts                    emails new issues to their owners after each nightly run
    19_what_if                         plans again with a change and compares, run when needed
  src/supply_chain/                    code shared by the notebooks
    settings.py                        your catalogs and schemas: change these first
    run.py, issues.py                  parameters, saving tables, saving issues
    safety_stock.py, inventory_policy.py   used by 11
    mrp.py                             material planning, used by 12 and 14
    scheduling.py                      used by 13
    purchasing.py, late_production.py  used by 14
    plan_store.py, plan_store.sql      used by 13, 15 and 19
    plan_versions.py                   turns a plan into versions for the plan store, used by 15 and 19
    what_if.py                         used by 13, 14 and 19
  tests/
    run_tests                          small examples for the planning code and the plan store; run it after a change
  jobs/
    refresh.json                       nightly run of 02 to 15, forecast on Mondays
    replan.json                        job behind the app's "Replan now" button
    what_if.json                       job for 19
  apps/
    twin_explorer/                     Streamlit app, with its own README
    agent_tools/                       tools for the Genie agent (MCP server), with its own README
```

## Rules the notebooks follow

- Source tables are only read. Results go to `monitoring`, the forecast models' own tables to
  `forecasting`, and plan approvals to Lakebase.
- Running a notebook again gives the same result. Only a new forecast (`03`) can differ slightly: quantities by less than 1%, their upper and lower bounds by a few percent.
- Supplier limits start as demo values. Replace them in `planning_config` before using a plan.

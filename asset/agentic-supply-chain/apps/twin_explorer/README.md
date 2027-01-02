# Digital Twin Explorer (Databricks App)

Streamlit app that visualizes all five agentic-supply-chain digital twins and lets users
filter and drill down into any series' metric time-series.

- **Twins:** Demand, Procurement, Production, Distribution, Stock.
- **Stock page** (the inventory twin): purchased materials, items between two production steps, and finished goods. For each item:
  how much there is, how much is used per day, how long it lasts, and what is on the way. The place follows from the bill of materials.
- **Reads:** `mickmickstableawscoff_catalog.monitoring.*_twin_current` and `*_twin_metrics_timeseries`
  via a Databricks **SQL warehouse** (analytical access; no data copied).
- **Auth:** **user authorization (on-behalf-of-user)**. Queries run as the logged-in user via
  the forwarded `x-forwarded-access-token`, so Unity Catalog permissions are enforced per user.
  Falls back to the SDK `Config()` CLI profile when run locally. Requires the app's `sql` and `postgres`
  user-auth scopes (configured on the app) and workspace user-auth enablement.

- **Planner decisions:** the Issues page shows late production with two options. The planner's choice is saved in the plan store
  (Lakebase, `plan_store.planner_decision`) and used in the next replan. **Replan now** starts the job in
  [`jobs/replan.json`](../../jobs/replan.json), which runs notebooks `13`, `14` and `15` (2 to 4 minutes, one
  run at a time). The new plans are recommendations that still need approval on the Approvals page.
  The app saves decisions with its **own service principal**, which can only read plans, read and add rows in that table, and
  run that one job; the signed-in user's email is
  saved with each decision. Any user who can open the app can decide and replan, so limit `CAN_USE` on the app to planners.
- **Approvals:** the Approvals page compares each waiting plan with the plan of record. People on the approver list can approve it, make
  it the plan of record, or reject it with a reason. The material plan and the schedule of the same run are decided together.
  For this the app connects to Lakebase with the **signed-in person's own token**, so the database checks who it is and logs it.
  The app's own login cannot approve anything. Everyone else can look at the plans. Going back to an older plan is not on the page;
  it needs SQL (notebook `15`).

## Layout
```
twin_explorer/
  app.py            # Streamlit UI (generic; driven by twins.py)
  twins.py          # per-twin config: tables, keys, filters, KPIs, display + chart columns
  stock.py          # the Stock page
  backend.py        # SQL warehouse data access (cached)
  approvals.py      # the Approvals page
  store.py          # the plan store in Lakebase: planner decisions, reading and approving plans
  replan.py         # start and follow the replan job
  app.yaml          # Databricks Apps config (command + resource/env)
  requirements.txt
```

## Configuration
`app.yaml` expects:
- a SQL warehouse resource bound under the key **`sql_warehouse`** (injected as `DATABRICKS_WAREHOUSE_ID`),
- a Lakebase resource bound under the key **`postgres`** (injected as `LAKEBASE_ENDPOINT`; it also sets `PGHOST`, `PGUSER`,
  `PGDATABASE`),
- a job resource bound under the key **`replan_job`** (injected as `REPLAN_JOB_ID`),
- `TWIN_CATALOG` / `TWIN_SCHEMA` (default `mickmickstableawscoff_catalog` / `monitoring`).

## Run locally
```bash
export DATABRICKS_WAREHOUSE_ID=<warehouse-id>
export TWIN_CATALOG=mickmickstableawscoff_catalog TWIN_SCHEMA=monitoring
pip install -r requirements.txt
streamlit run app.py
```
(Local auth uses your `databricks` CLI profile / `DATABRICKS_CONFIG_PROFILE`.)

## Deploy
```bash
databricks apps create twin-explorer
databricks sync . /Workspace/Users/<you>/twin_explorer
databricks apps deploy twin-explorer --source-code-path /Workspace/Users/<you>/twin_explorer
```
Create the replan job (it runs as you, so the notebooks keep their permissions):
```bash
sed "s#<notebooks_dir>#/Workspace/Users/<you>/agentic-supply-chain/notebooks#" ../../jobs/replan.json > /tmp/replan.json
databricks jobs create --json @/tmp/replan.json
```
Add the SQL warehouse (key `sql_warehouse`), Lakebase (key `postgres`) and job (key `replan_job`) resources to the app before deploying, and set the
user-auth scopes **`sql`** (tables) and **`postgres`** (approving plans):
```bash
databricks apps update twin-explorer --json '{"name":"twin-explorer","user_api_scopes":["sql","postgres"],"resources":[{"name":"sql_warehouse","sql_warehouse":{"id":"<warehouse-id>","permission":"CAN_USE"}},{"name":"postgres","postgres":{"branch":"projects/<project>/branches/<branch>","database":"projects/<project>/branches/<branch>/databases/<database>","permission":"CAN_CONNECT_AND_CREATE"}},{"name":"replan_job","job":{"id":"<job-id>","permission":"CAN_MANAGE_RUN"}}]}'
```
Then run notebook `15` with the widget `app_service_principal` set to the app's service principal client id, so it may read plans and add
decisions. After a change of scopes, everyone is asked once to agree when they next open the app.

Who may approve is the table `plan_store.approver`. It starts with the person who created the plan store; the last section of notebook
`15` shows how to add someone.

Because queries run on-behalf-of the user, each user needs their own UC access to the
`monitoring` tables (the service principal needs no Unity Catalog data grants).

## Extending
Add or adjust a twin in `twins.py` (tables, keys, filters, KPIs, charts) — the UI is generic. Only Stock has a page of its own.

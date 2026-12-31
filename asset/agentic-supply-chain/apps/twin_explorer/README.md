# Digital Twin Explorer (Databricks App)

Streamlit app that visualizes all five agentic-supply-chain digital twins and lets users
filter and drill down into any series' metric time-series.

- **Twins:** Demand, Inventory, Procurement, Production, Distribution.
- **Reads:** `mickmickstableawscoff_catalog.monitoring.*_twin_current` and `*_twin_metrics_timeseries`
  via a Databricks **SQL warehouse** (analytical access; no data copied).
- **Auth:** **user authorization (on-behalf-of-user)** — queries run as the logged-in user via
  the forwarded `x-forwarded-access-token`, so Unity Catalog permissions are enforced per user.
  Falls back to the SDK `Config()` CLI profile when run locally. Requires the app's `sql`
  user-auth scope (configured on the app) and workspace user-auth enablement.

- **Planner decisions:** the Issues page shows late production with two options. The planner's choice is saved in the plan store
  (Lakebase, `plan_store.planner_decision`) and applied the next time notebooks `13`, `12` (`capacity_pass=true`) and `14` run.
  The app writes with its **own service principal**, which can only read and add rows in that table; the signed-in user's email is
  saved with each decision. Any user who can open the app can decide, so limit `CAN_USE` on the app to planners.

## Layout
```
twin_explorer/
  app.py            # Streamlit UI (generic; driven by twins.py)
  twins.py          # per-twin config: tables, keys, filters, KPIs, display + chart columns
  backend.py        # SQL warehouse data access (cached)
  store.py          # planner decisions in Lakebase (read and add)
  app.yaml          # Databricks Apps config (command + resource/env)
  requirements.txt
```

## Configuration
`app.yaml` expects:
- a SQL warehouse resource bound under the key **`sql_warehouse`** (injected as `DATABRICKS_WAREHOUSE_ID`),
- a Lakebase resource bound under the key **`postgres`** (injected as `LAKEBASE_ENDPOINT`; it also sets `PGHOST`, `PGUSER`,
  `PGDATABASE`),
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
Add the SQL warehouse (key `sql_warehouse`) and Lakebase (key `postgres`) resources to the app before deploying, and set the **`sql`**
user-auth scope:
```bash
databricks apps update twin-explorer --json '{"name":"twin-explorer","user_api_scopes":["sql"],"resources":[{"name":"sql_warehouse","sql_warehouse":{"id":"<warehouse-id>","permission":"CAN_USE"}},{"name":"postgres","postgres":{"branch":"projects/<project>/branches/<branch>","database":"projects/<project>/branches/<branch>/databases/<database>","permission":"CAN_CONNECT_AND_CREATE"}}]}'
```
Then run notebook `14` with the widget `app_service_principal` set to the app's service principal client id, so it may read and add
decisions.

Because queries run on-behalf-of the user, each user needs their own UC access to the
`monitoring` tables (the service principal needs no Unity Catalog data grants).

## Extending
Add or adjust a twin in `twins.py` (tables, keys, filters, KPIs, charts) — the UI is generic.

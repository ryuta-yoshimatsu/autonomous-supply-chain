# Agentic Supply Chain on Databricks

[![Databricks](https://img.shields.io/badge/Databricks-Solution_Accelerator-FF3621?style=for-the-badge&logo=databricks)](https://databricks.com)
[![Unity Catalog](https://img.shields.io/badge/Unity_Catalog-Enabled-00A1C9?style=for-the-badge)](https://docs.databricks.com/en/data-governance/unity-catalog/index.html)
[![Serverless](https://img.shields.io/badge/Serverless-Compute-00C851?style=for-the-badge)](https://docs.databricks.com/en/compute/serverless.html)

Notebooks and guidance for building a system that watches your supply chain, plans it, and proposes changes for a person to approve. It runs on your own data, in your own Databricks workspace.

## What it does

- **Shows the current state.** Five digital twins (demand, inventory, procurement, production, distribution) feed a dashboard, an app and a Genie agent.
- **Finds problems.** One list with a severity and an owner. Owners get an email about new serious ones.
- **Plans.** Weekly forecast, stock targets, production and purchases, within machine and supplier limits. One job refreshes it every night.
- **Answers "what if?"** What changes if a supplier closes, a machine is down, or the service level is higher?
- **Has an agent to talk to.** Ask in Genie, in plain language. It looks up the numbers, runs a what-if after you confirm it, and can recommend the result to a planner.
- **Keeps people in charge.** Only people on the approver list can approve a plan. The database checks this, so the agent cannot approve one.

It recommends; it does not send orders or messages to anyone. The worked example is a coffee roastery with SAP-style data.

## Where to start

| I want to | Go to |
|---|---|
| See what it does and what is in scope | [`docs/index.html`](docs/index.html) (download it and open it in a browser) |
| Set it up on my data | [`asset/agentic-supply-chain/README.md`](asset/agentic-supply-chain/README.md) |
| Add the agent's tools | [`apps/agent_tools/README.md`](asset/agentic-supply-chain/apps/agent_tools/README.md) (read its notes on support and limits first) |
| Build or adapt it, alone or with an AI coding agent | [`SKILL.md`](asset/agentic-supply-chain/skills/agentic-supply-chain/SKILL.md) |

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md). Report security issues as described in [`SECURITY.md`](SECURITY.md).

## Third-party packages

&copy; 2025 Databricks, Inc. All rights reserved. The source in this project is provided subject to the Databricks License [https://databricks.com/db-license-source]. All included or referenced third party libraries are subject to the licenses set forth below.

| Package | Used in | License |
|---------|---------|---------|
| [Many Model Forecasting (mmf_sa)](https://github.com/databricks-industry-solutions/many-model-forecasting) | Demand forecast, safety stock | Databricks License |
| [statsforecast](https://github.com/Nixtla/statsforecast) | Demand forecast (through MMF) | Apache 2.0 |
| [prophet](https://github.com/facebook/prophet) | Demand forecast (through MMF) | MIT |
| [sktime](https://github.com/sktime/sktime) | Demand forecast (through MMF) | BSD 3-Clause |
| [psycopg](https://github.com/psycopg/psycopg) | Plan store, agent tools | LGPL 3.0 |
| [fastmcp](https://github.com/jlowin/fastmcp) | Agent tools | Apache 2.0 |
| [uvicorn](https://github.com/encode/uvicorn) | Agent tools | BSD 3-Clause |
| [starlette](https://github.com/encode/starlette) | Agent tools | BSD 3-Clause |
| [pydantic](https://github.com/pydantic/pydantic) | Agent tools | MIT |
| [databricks-sdk](https://github.com/databricks/databricks-sdk-py) | Notebooks, Twin Explorer, agent tools | Apache 2.0 |
| [databricks-sql-connector](https://github.com/databricks/databricks-sql-python) | Twin Explorer | Apache 2.0 |
| [pytest](https://github.com/pytest-dev/pytest) | Tests | MIT |
| [pandas](https://github.com/pandas-dev/pandas) | Notebooks, Twin Explorer | BSD 3-Clause |
| [streamlit](https://github.com/streamlit/streamlit) | Twin Explorer | Apache 2.0 |
| [streamlit-agraph](https://github.com/ChrisDelClea/streamlit-agraph) | Twin Explorer | MIT |
| [altair](https://github.com/vega/altair) | Twin Explorer | BSD 3-Clause |

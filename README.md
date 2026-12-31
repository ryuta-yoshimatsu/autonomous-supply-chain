# Agentic Supply Chain on Databricks

[![Databricks](https://img.shields.io/badge/Databricks-Solution_Accelerator-FF3621?style=for-the-badge&logo=databricks)](https://databricks.com)
[![Unity Catalog](https://img.shields.io/badge/Unity_Catalog-Enabled-00A1C9?style=for-the-badge)](https://docs.databricks.com/en/data-governance/unity-catalog/index.html)
[![Serverless](https://img.shields.io/badge/Serverless-Compute-00C851?style=for-the-badge)](https://docs.databricks.com/en/compute/serverless.html)

Notebooks and guidance for building a system that watches your supply chain, plans it, and proposes changes for a person to approve. It runs on your own data, in your own Databricks workspace.

| I want to | Go to |
|---|---|
| See what it does and what is in scope | [`docs/index.html`](docs/index.html) (download it and open it in a browser) |
| Set it up on my data | [`asset/agentic-supply-chain/README.md`](asset/agentic-supply-chain/README.md) |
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
| [databricks-sdk](https://github.com/databricks/databricks-sdk-py) | Notebooks, app | Apache 2.0 |
| [databricks-sql-connector](https://github.com/databricks/databricks-sql-python) | App | Apache 2.0 |
| [pytest](https://github.com/pytest-dev/pytest) | Tests | MIT |
| [pandas](https://github.com/pandas-dev/pandas) | Notebooks, app | BSD 3-Clause |
| [streamlit](https://github.com/streamlit/streamlit) | App | Apache 2.0 |
| [streamlit-agraph](https://github.com/ChrisDelClea/streamlit-agraph) | App | MIT |

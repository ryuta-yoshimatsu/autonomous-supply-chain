"""Where the data is. Change these values for your workspace; every notebook uses them as widget defaults."""

SOURCE_CATALOG = "mickmickstableawscoff_catalog"      # your source tables, only read
SOURCE_SCHEMA = "gold_opus5"
TARGET_CATALOG = "mickmickstableawscoff_catalog"      # all results
MONITORING_SCHEMA = "monitoring"
FORECAST_SCHEMA = "forecasting"                       # tables of Many Model Forecasting

LAKEBASE_PROJECT = "agentic-supply-chain"             # plan store
LAKEBASE_BRANCH = "production"
LAKEBASE_DATABASE = "databricks_postgres"
LAKEBASE_SCHEMA = "plan_store"

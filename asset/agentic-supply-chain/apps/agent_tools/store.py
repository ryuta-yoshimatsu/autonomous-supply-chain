"""The plan store (Lakebase), as far as the agent may use it: read plan versions, recommend a simulated plan, and log its calls."""

import json
import os
import time

import psycopg
from databricks.sdk import WorkspaceClient
from psycopg.rows import dict_row

S = os.getenv("PLAN_STORE_SCHEMA", "plan_store")
ACTOR = "supply chain agent"


def connect():
    w = WorkspaceClient()
    for attempt in range(4):                                          # the database may be waking up
        token = w.api_client.do("POST", "/api/2.0/postgres/credentials", body={"endpoint": os.environ["LAKEBASE_ENDPOINT"]})["token"]
        try:
            return psycopg.connect(host=os.environ["PGHOST"], port=os.getenv("PGPORT", "5432"), user=os.environ["PGUSER"], password=token,
                                   dbname=os.getenv("PGDATABASE", "databricks_postgres"), sslmode="require", connect_timeout=20, row_factory=dict_row)
        except psycopg.OperationalError:
            if attempt == 3:
                raise
            time.sleep(2 * (attempt + 1))


def log(tool, arguments, answer):
    with connect() as conn:
        conn.execute(f"INSERT INTO {S}.agent_tool_call (tool, arguments, answer) VALUES (%s, %s::jsonb, %s)",
                     (tool, json.dumps(arguments, default=str), answer))


def recommend(what_if_id, reason):
    """Moves the plans of one what-if from `simulated` to `recommended`, all or none. The database decides whether that is allowed."""
    with connect() as conn:
        plans = conn.execute(f"""SELECT DISTINCT ON (v.plan_type) v.plan_version_id, v.plan_type, v.status, v.label, s.assumptions->>'base_plan_id' AS base
                                 FROM {S}.plan_version v JOIN {S}.scenario s USING (scenario_id)
                                 WHERE s.name = %s AND NOT s.is_baseline ORDER BY v.plan_type, v.created_at DESC""", (f"What-if {what_if_id}",)).fetchall()
        if not plans:
            return "There is no saved plan for this what-if. Check the id, or run it again."
        if any(p["status"] != "simulated" for p in plans):
            return f"Nothing done: these plans are already {', '.join(sorted({p['status'] for p in plans}))}."
        current = conn.execute(f"""SELECT v.source_refresh_id FROM {S}.plan_version v JOIN {S}.scenario s USING (scenario_id)
                                   WHERE s.is_baseline AND v.plan_type = 'SUPPLY' ORDER BY v.created_at DESC LIMIT 1""").fetchone()
        if current is None or current["source_refresh_id"] != plans[0]["base"]:
            return "Nothing done: there is a newer plan since this what-if was run. Run the what-if again first."
        for p in plans:
            answer = conn.execute(f"SELECT {S}.transition_plan(%s, 'recommended', %s, 'agent', %s) AS a", (p["plan_version_id"], ACTOR, reason)).fetchone()["a"]
            if answer != "recommended":
                conn.rollback()
                return f"Nothing done: {answer}"
    return f"Recommended: {plans[0]['label']} ({' and '.join(p['plan_type'] for p in plans)}). A planner on the approver list now has to approve it."

"""Planner decisions in the plan store (Lakebase, `plan_store.planner_decision`).

The app writes with its own service principal, which may only read and add rows in that table. The person who decided is taken
from the header Databricks Apps sets for the signed-in user. Rows are never changed: a new row replaces an older decision,
and `RESET` undoes it. Notebook 13 applies the latest decision per item and due week in the next run.
"""

import json
import os
import time

import psycopg
from databricks.sdk import WorkspaceClient
from psycopg.rows import dict_row

ENDPOINT = os.getenv("LAKEBASE_ENDPOINT", "")
TABLE = f"{os.getenv('PLAN_STORE_SCHEMA', 'plan_store')}.planner_decision"


def available() -> bool:
    return bool(ENDPOINT and os.getenv("PGHOST"))


def _connect():
    w = WorkspaceClient()
    for attempt in range(4):  # the database may be waking up from scale-to-zero
        token = w.api_client.do("POST", "/api/2.0/postgres/credentials", body={"endpoint": ENDPOINT})["token"]
        try:
            return psycopg.connect(host=os.environ["PGHOST"], port=os.getenv("PGPORT", "5432"),
                                   dbname=os.getenv("PGDATABASE", "databricks_postgres"), user=os.environ["PGUSER"],
                                   password=token, sslmode="require", connect_timeout=20, row_factory=dict_row)
        except psycopg.OperationalError:
            if attempt == 3:
                raise
            time.sleep(2 * (attempt + 1))


def latest() -> list[dict]:
    """The latest decision per issue and due week, without the undone ones."""
    with _connect() as conn:
        rows = conn.execute(f"""SELECT DISTINCT ON (issue_id, due_week_start) *
                                FROM {TABLE} ORDER BY issue_id, due_week_start, decision_id DESC""").fetchall()
    return [r for r in rows if r["option"] != "RESET"]


def save(d: dict, user: str) -> None:
    if "@" not in (user or ""):
        raise PermissionError("A decision needs a signed-in person.")
    with _connect() as conn:
        conn.execute(f"""INSERT INTO {TABLE} (issue_id, option, label, title, material, plant, due_week_start,
                                              accepted_week_start, qty, moves, note, decided_by)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (d["issue_id"], d["option"], d["label"], d.get("title"), d["material"], d["plant"], d["due_week_start"],
                      d.get("accepted_week_start"), d["qty"], json.dumps(d.get("moves") or []), d.get("note") or None, user))

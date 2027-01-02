"""The plan store (Lakebase) as the app uses it: planner decisions, and the approval of plans.

Planner decisions: the app writes with its own service principal, which may only read and add rows in `planner_decision`. The person
who decided is taken from the header Databricks Apps sets for the signed-in user. Rows are never changed: a new row replaces an older
decision, and `RESET` undoes it. Notebook 13 applies the latest decision per item and due week in the next run.

Approval: the app's own login may only read plans. To approve, commit or reject, `decide` connects as the signed-in person with that
person's token, so the database itself checks who it is. There is no way around it: without the token nothing happens.
"""

import json
import os
import time

import psycopg
from databricks.sdk import WorkspaceClient
from psycopg.rows import dict_row

ENDPOINT = os.getenv("LAKEBASE_ENDPOINT", "")
S = os.getenv("PLAN_STORE_SCHEMA", "plan_store")
TABLE = f"{S}.planner_decision"


def available() -> bool:
    return bool(ENDPOINT and os.getenv("PGHOST"))


def _connect(user: str | None = None, token: str | None = None):
    """As the app itself, or as `user` with that person's own token."""
    w = None if user else WorkspaceClient()
    for attempt in range(4):  # the database may be waking up from scale-to-zero
        password = token if user else w.api_client.do("POST", "/api/2.0/postgres/credentials", body={"endpoint": ENDPOINT})["token"]
        try:
            return psycopg.connect(host=os.environ["PGHOST"], port=os.getenv("PGPORT", "5432"),
                                   dbname=os.getenv("PGDATABASE", "databricks_postgres"), user=user or os.environ["PGUSER"],
                                   password=password, sslmode="require", connect_timeout=20, row_factory=dict_row)
        except psycopg.OperationalError as e:
            if attempt == 3 or (user and "auth" in str(e).lower()):   # a refused login does not get better by waiting
                raise
            time.sleep(2 * (attempt + 1))


def latest() -> list[dict]:
    """The latest decision per issue and due week. An undone one has option `RESET`."""
    with _connect() as conn:
        return conn.execute(f"""SELECT DISTINCT ON (issue_id, due_week_start) *
                                FROM {TABLE} ORDER BY issue_id, due_week_start, decision_id DESC""").fetchall()


def save(d: dict, user: str) -> None:
    if "@" not in (user or ""):
        raise PermissionError("A decision needs a signed-in person.")
    with _connect() as conn:
        conn.execute(f"""INSERT INTO {TABLE} (issue_id, option, label, title, material, plant, due_week_start,
                                              accepted_week_start, qty, moves, note, decided_by)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                     (d["issue_id"], d["option"], d["label"], d.get("title"), d["material"], d["plant"], d["due_week_start"],
                      d.get("accepted_week_start"), d["qty"], json.dumps(d.get("moves") or []), d.get("note") or None, user))


# --- approval of plans ---
def plans() -> dict:
    """Plans that wait for a person or are the plan of record, who may approve, and the latest status changes."""
    with _connect() as conn:
        return dict(
            plans=conn.execute(f"""
                SELECT v.plan_version_id::text AS id, v.plan_type, v.status, v.label, v.source_refresh_id, v.summary, v.created_at,
                       v.scenario_id::text AS scenario_id, s.is_baseline, s.description, s.assumptions->>'question' AS question,
                       v.horizon_start, (SELECT max(week_start) FROM {S}.plan_line l WHERE l.plan_version_id = v.plan_version_id) AS last_week,
                       (SELECT comment FROM {S}.plan_transition_log t WHERE t.plan_version_id = v.plan_version_id AND action = 'RECOMMEND'
                          AND actor_type = 'agent' ORDER BY log_id DESC LIMIT 1) AS agent_reason
                FROM {S}.plan_version v JOIN {S}.scenario s USING (scenario_id)
                WHERE v.status IN ('recommended', 'approved', 'committed', 'monitored')
                ORDER BY v.created_at DESC, v.plan_type DESC""").fetchall(),
            approvers={r["db_user"] for r in conn.execute(f"SELECT db_user FROM {S}.approver")},
            history=conn.execute(f"""
                SELECT t.created_at, v.label, v.plan_type, t.action, t.actor, t.comment
                FROM {S}.plan_transition_log t JOIN {S}.plan_version v USING (plan_version_id)
                WHERE t.action IN ('APPROVE', 'COMMIT', 'REJECT', 'ROLLBACK') ORDER BY t.log_id DESC LIMIT 20""").fetchall())


def plan_lines(plan_id: str) -> list[dict]:
    with _connect() as conn:
        return conn.execute(f"""SELECT material, material_text, plant, week_start, gross_requirement::float AS required,
                                       planned_receipt::float AS arrives, planned_release::float AS "order", projected_on_hand::float AS stock,
                                       planning_uom AS unit, primary_supplier AS supplier
                                FROM {S}.plan_line WHERE plan_version_id = %s ORDER BY material, plant, week_index""", (plan_id,)).fetchall()


def together(rows: list[dict]) -> list[list[dict]]:
    """Groups the material plan (SUPPLY) and the schedule (PRODUCTION) that were made for each other and have the same status."""
    groups, schedules = [], [p for p in rows if p["plan_type"] == "PRODUCTION"]
    for s in (p for p in rows if p["plan_type"] == "SUPPLY"):
        built_on = s["summary"].get("schedule_refresh_id")            # only a plan within limits is built on a schedule
        mate = next((p for p in schedules if p["scenario_id"] == s["scenario_id"] and p["status"] == s["status"] and
                     (p["source_refresh_id"] == built_on if built_on else p["summary"].get("mrp_refresh_id") == s["source_refresh_id"])), None)
        if mate:
            schedules.remove(mate)
        groups.append([s, mate] if mate else [s])
    return groups + [[p] for p in rows if p["plan_type"] not in ("SUPPLY", "PRODUCTION") or p in schedules]


def decide(group: list[dict], to_status: str, comment: str, user: str, token: str | None) -> str | None:
    """Changes the status of all plans in the group, or of none, as the signed-in person. Returns None, or why it was not done."""
    if "@" not in (user or "") or not token:
        raise PermissionError("Approving needs a signed-in person.")
    ids = [p["id"] for p in group]
    with _connect(user, token) as conn:
        now = {r["id"]: r["status"] for r in conn.execute(
            f"SELECT plan_version_id::text AS id, status FROM {S}.plan_version WHERE plan_version_id = ANY(%s::uuid[])", (ids,))}
        if any(now.get(p["id"]) != p["status"] for p in group):
            return "The status of this plan has changed since you opened the page. Check it again."
        for i, plan_id in enumerate(ids):
            answer = conn.execute(f"SELECT {S}.transition_plan(%s, %s, %s, 'human', %s) AS a",
                                  (plan_id, to_status, user, comment or None)).fetchone()["a"]
            if answer != to_status:
                if i:                                                 # the first refusal is kept, so that it is logged
                    conn.rollback()
                return answer
    return None

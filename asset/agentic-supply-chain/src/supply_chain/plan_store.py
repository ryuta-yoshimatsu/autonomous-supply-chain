"""Plan store in Lakebase (Postgres): versions of the plans, their approval, and the planner's decisions.

The lifecycle is data (`STATUSES`, `TRANSITIONS`); the database function `transition_plan` in `plan_store.sql` is the only
supported way to change a plan's status.
"""

import json
import time
from pathlib import Path

import psycopg
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors import NotFound
from psycopg import sql

from . import settings

API = "/api/2.0/postgres"                                             # REST, so it does not depend on the SDK version

STATUSES = [                                                          # status, position, final, description
    ("draft", 1, False, "Created, not yet evaluated"),
    ("simulated", 2, False, "Scenario run / KPIs computed"),
    ("recommended", 3, False, "Proposed by an engine or agent, awaiting review"),
    ("approved", 4, False, "Approved by a planner"),
    ("committed", 5, False, "The plan-of-record execution is measured against"),
    ("monitored", 6, False, "Committed and under plan-vs-actual monitoring"),
    ("superseded", 7, True, "Replaced by a newer plan (committed, or a newer engine recommendation)"),
    ("rejected", 8, True, "Rejected or discarded"),
]
TRANSITIONS = [                                                       # from, to, action, needs a human
    ("draft", "simulated", "SIMULATE", False),
    ("draft", "recommended", "RECOMMEND", False),
    ("simulated", "recommended", "RECOMMEND", False),
    ("draft", "rejected", "REJECT", True),
    ("simulated", "rejected", "REJECT", True),
    ("recommended", "rejected", "REJECT", True),
    ("recommended", "approved", "APPROVE", True),
    ("recommended", "superseded", "SUPERSEDE", False),
    ("approved", "rejected", "REJECT", True),
    ("approved", "committed", "COMMIT", True),
    ("committed", "monitored", "MONITOR", False),
    ("committed", "superseded", "SUPERSEDE", True),                   # a new commit does this by itself
    ("monitored", "superseded", "SUPERSEDE", True),
    ("superseded", "committed", "ROLLBACK", True),
]
LINE_COLUMNS = ("material", "plant", "material_text", "material_type", "order_type", "week_index", "week_start", "gross_requirement",
                "projected_on_hand", "planned_receipt", "planned_release", "planning_uom", "primary_supplier", "past_due")


class PlanStore:
    def __init__(self, run):
        self.project = run.widget("lakebase_project", settings.LAKEBASE_PROJECT, "Lakebase project id")
        self.branch = run.widget("lakebase_branch", settings.LAKEBASE_BRANCH, "Lakebase branch")
        self.database = run.widget("pg_database", settings.LAKEBASE_DATABASE, "Postgres database")
        self.schema = run.widget("pg_schema", settings.LAKEBASE_SCHEMA, "Postgres schema")
        self.client = WorkspaceClient()
        self.user = self.client.current_user.me().user_name
        self._endpoint = None

    def _api(self, method, path, **kwargs):
        return self.client.api_client.do(method, f"{API}/{path}", **kwargs)

    # --- project and connection ---
    def provision(self, timeout_s=600):
        """Create the Lakebase project if it does not exist. It comes with a `production` branch that scales to zero."""
        try:
            self._api("GET", f"projects/{self.project}")
            return
        except NotFound:
            print("creating project:", self.project)
        operation = self._api("POST", "projects", query={"project_id": self.project},
                              body={"spec": {"display_name": "Agentic Supply Chain - plan-of-record store"}})
        started = time.time()
        while not operation.get("done"):
            if time.time() - started > timeout_s:
                raise TimeoutError(f"Lakebase operation {operation.get('name')} not done after {timeout_s}s")
            time.sleep(5)
            operation = self._api("GET", operation["name"])
        if operation.get("error"):
            raise RuntimeError(operation["error"])

    def connect(self, read_only=False):
        """New connection with a short-lived token. Use it as `with store.connect() as conn:`, which commits at the end."""
        if self._endpoint is None:
            endpoints = self._api("GET", f"projects/{self.project}/branches/{self.branch}/endpoints").get("endpoints", [])
            self._endpoint = next(e for e in endpoints if e["status"].get("endpoint_type", e.get("spec", {}).get("endpoint_type"))
                                  == "ENDPOINT_TYPE_READ_WRITE")
        token = self._api("POST", "credentials", body={"endpoint": self._endpoint["name"]})["token"]
        for attempt in range(5):                                      # it may be waking up
            try:
                return psycopg.connect(host=self._endpoint["status"]["hosts"]["host"], dbname=self.database, user=self.user,
                                       password=token, sslmode="require", connect_timeout=30,
                                       options="-c default_transaction_read_only=on" if read_only else None)
            except psycopg.OperationalError:
                if attempt == 4:
                    raise
                time.sleep(3 * (attempt + 1))

    def migrate(self, app_service_principal="", agent_service_principal=""):
        """Create or update tables, lifecycle and approval function. The person who creates them is the first approver. The app may
        only read plans, and read and add planner decisions: approvals go through the login of the signed-in person. The agent's tools app may read plan versions, ask for a status change and log its calls. The
        Lakebase resource of an app has to exist first (it creates the role)."""
        S = self.schema
        with self.connect() as conn:
            first = conn.execute("SELECT to_regclass(%s) IS NULL", (f"{S}.approver",)).fetchone()[0]
            conn.execute((Path(__file__).parent / "plan_store.sql").read_text().replace("{schema}", S))
            with conn.cursor() as cur:
                cur.executemany(f"""INSERT INTO {S}.plan_status VALUES (%s,%s,%s,%s)
                                    ON CONFLICT (status) DO UPDATE SET ordinal = EXCLUDED.ordinal,
                                      is_terminal = EXCLUDED.is_terminal, description = EXCLUDED.description""", STATUSES)
                cur.executemany(f"""INSERT INTO {S}.allowed_transition VALUES (%s,%s,%s,%s)
                                    ON CONFLICT (from_status, to_status) DO UPDATE SET action = EXCLUDED.action,
                                      requires_human = EXCLUDED.requires_human""", TRANSITIONS)
            if first and "@" in self.user:                            # a person, not a service principal
                conn.execute(f"INSERT INTO {S}.approver (db_user) VALUES (session_user)")
            print("approvers:", [r[0] for r in conn.execute(f"SELECT db_user FROM {S}.approver ORDER BY 1")])
            if app_service_principal:
                for q in ("GRANT USAGE ON SCHEMA {s} TO {r}", "GRANT SELECT, INSERT ON {s}.planner_decision TO {r}",
                          "GRANT SELECT ON {s}.plan_version, {s}.plan_line, {s}.scenario, {s}.approver, {s}.plan_transition_log TO {r}"):
                    conn.execute(sql.SQL(q).format(s=sql.Identifier(S), r=sql.Identifier(app_service_principal)))
                print("planner_decision: app access granted")
            if agent_service_principal:
                if conn.execute(f"SELECT 1 FROM {S}.approver WHERE db_user = %s", (agent_service_principal,)).fetchone():
                    raise ValueError("the agent's login is on the approver list: remove it first")
                for q in ("GRANT USAGE ON SCHEMA {s} TO {r}", "GRANT SELECT ON {s}.plan_version, {s}.scenario TO {r}",
                          "GRANT INSERT ON {s}.agent_tool_call TO {r}",
                          "GRANT EXECUTE ON FUNCTION {s}.transition_plan(uuid, text, text, text, text, text) TO {r}"):
                    conn.execute(sql.SQL(q).format(s=sql.Identifier(S), r=sql.Identifier(agent_service_principal)))
                print("agent: may read plan versions, recommend a plan and log its calls")

    # --- planner decisions ---
    def planner_decisions(self, first_week_start):
        """The latest decision per late item and due week, without undone ones and those due before `first_week_start`.
        Empty if the Lakebase project does not exist yet; any other problem raises, so a decision is never ignored silently."""
        try:
            conn = self.connect(read_only=True)
        except NotFound:
            try:
                self._api("GET", f"projects/{self.project}")
            except NotFound:
                print(f"no Lakebase project {self.project} yet: no planner decisions")
                return []
            raise                                                     # the project is there, but not this branch
        with conn:
            if conn.execute("SELECT to_regclass(%s)", (f"{self.schema}.planner_decision",)).fetchone()[0] is None:
                print("plan store has no decisions yet")
                return []
            result = conn.execute(f"""
                SELECT DISTINCT ON (issue_id, due_week_start) decision_id::text, option, label, material, plant, due_week_start::text,
                       accepted_week_start::text, qty::float, moves, decided_by
                FROM {self.schema}.planner_decision ORDER BY issue_id, due_week_start, decision_id DESC""")
            names = [c.name for c in result.description]
            decisions = [dict(zip(names, r)) for r in result.fetchall()]
        return [d for d in decisions if d["option"] != "RESET" and d["due_week_start"] >= str(first_week_start)]

    # --- plan versions ---
    def baseline(self, conn):
        """Id of the scenario "as planned by the engines"."""
        return conn.execute(f"""
            INSERT INTO {self.schema}.scenario (name, description, is_baseline, created_by)
            VALUES ('Baseline', 'Plans exactly as produced by the planning engines (no what-if changes).', true, %s)
            ON CONFLICT (name) DO UPDATE SET name = EXCLUDED.name RETURNING scenario_id""", (self.user,)).fetchone()[0]

    def what_if(self, conn, what_if_id, description, assumptions):
        """Id of the scenario of one what-if. `assumptions` holds the changes and `base_plan_id`, the plan it was compared with."""
        return conn.execute(f"""
            INSERT INTO {self.schema}.scenario (name, description, assumptions, created_by) VALUES (%s, %s, %s::jsonb, %s)
            ON CONFLICT (name) DO UPDATE SET description = EXCLUDED.description, assumptions = EXCLUDED.assumptions
            RETURNING scenario_id""", (f"What-if {what_if_id}", description, json.dumps(assumptions), self.user)).fetchone()[0]

    def _move(self, conn, version, status, comment):
        """Status change by the pipeline itself, which may not approve anything."""
        answer = conn.execute(f"SELECT {self.schema}.transition_plan(%s, %s, 'plan_store', 'system', %s)", (version, status, comment)).fetchone()[0]
        assert answer == status, answer

    def load_version(self, conn, scenario_id, plan_type, engine, run_id, label, horizon_start, horizon_weeks, summary, lines, source,
                     status="recommended"):
        """Add one engine run as a plan version. The same run is never added twice. A new recommended plan replaces all older
        recommendations that nobody approved, also those from what-ifs: they were compared with a plan that is now outdated. A what-if
        is loaded as `simulated` and replaces nothing. Approved and committed plans are not touched."""
        S = self.schema
        existing = conn.execute(f"""SELECT plan_version_id, status FROM {S}.plan_version
                                    WHERE plan_type = %s AND scenario_id = %s AND source_refresh_id = %s""",
                                (plan_type, scenario_id, run_id)).fetchone()
        if existing:
            version = existing[0]
            conn.execute(f"UPDATE {S}.plan_version SET summary = %s::jsonb WHERE plan_version_id = %s", (json.dumps(summary), version))
            print(f"{plan_type}: run {run_id} already loaded as {version} (status {existing[1]}) - lines unchanged")
        else:
            version = conn.execute(f"""
                INSERT INTO {S}.plan_version (plan_type, scenario_id, label, source_engine, source_refresh_id, horizon_start,
                                              horizon_weeks, summary, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s) RETURNING plan_version_id""",
                (plan_type, scenario_id, label, engine, run_id, horizon_start, horizon_weeks, json.dumps(summary),
                 self.user)).fetchone()[0]
            with conn.cursor() as cur:
                cur.executemany(f"INSERT INTO {S}.plan_line (plan_version_id, {', '.join(LINE_COLUMNS)}) "
                                f"VALUES (%s{', %s' * len(LINE_COLUMNS)})", [(version, *(ln[c] for c in LINE_COLUMNS)) for ln in lines])
            self._move(conn, version, status, f"Loaded from {source} run {run_id}")
            print(f"{plan_type}: loaded run {run_id} as plan_version {version} with {len(lines)} lines -> {status}")
        if status != "recommended":
            return version
        older = conn.execute(f"""SELECT plan_version_id FROM {S}.plan_version WHERE plan_type = %s AND status = 'recommended'
                                 AND plan_version_id <> %s AND created_at <= (SELECT created_at FROM {S}.plan_version WHERE plan_version_id = %s)
                                 """, (plan_type, version, version)).fetchall()
        for (old,) in older:
            self._move(conn, old, "superseded", f"superseded by newer engine recommendation {version}")
        if older:
            print(f"{plan_type}: superseded {len(older)} older unapproved recommendation(s)")
        return version

    def check_guardrail(self, versions):
        """Nobody but a listed approver may approve a plan. Tries it on a recommended version and always rolls back."""
        S = self.schema
        with self.connect() as conn, conn.transaction(force_rollback=True):
            row = conn.execute(f"""SELECT plan_version_id FROM {S}.plan_version WHERE plan_version_id = ANY(%s) AND status = 'recommended'
                                   LIMIT 1""", (versions,)).fetchone()
            others = [r[0] for r in conn.execute(f"""SELECT rolname FROM pg_roles WHERE rolcanlogin AND NOT rolsuper AND rolname <> session_user
                AND has_table_privilege(oid, '{S}.plan_version', 'UPDATE') AND rolname NOT IN (SELECT db_user FROM {S}.approver)""")]
            if others:
                print("WARNING: these logins are not approvers but can write to the plan tables directly:", others)
            if row is None:
                print("no recommended plan: nothing to try")
                return
            attempt = f"SELECT {S}.transition_plan(%s, 'approved', 'guardrail-test', %s)"
            as_agent = conn.execute(attempt, (row[0], "agent")).fetchone()[0]
            conn.execute(f"DELETE FROM {S}.approver")                 # now this login is not an approver, but says it is a person
            as_unlisted = conn.execute(attempt, (row[0], "human")).fetchone()[0]
            for answer in (as_agent, as_unlisted):
                assert answer.startswith("refused"), f"GUARDRAIL FAILED: a plan was approved without an approver ({answer})"
                print("blocked as expected:", answer)

    # --- issues ---
    def sync_issues(self, owners):
        """`owners`: issue id -> default owner of all current issues. New ones are opened, those no longer found are resolved, and
        those that come back are opened again. What a planner set on an existing issue is never changed."""
        S, ids = self.schema, list(owners)
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.executemany(f"""INSERT INTO {S}.issue_workflow (issue_id, status, owner, updated_by)
                                    VALUES (%s, 'open', %s, 'plan_store') ON CONFLICT (issue_id) DO NOTHING""", list(owners.items()))
            if ids:                                                   # an empty table means a broken run, not zero issues
                gone = conn.execute(f"""UPDATE {S}.issue_workflow SET status = 'resolved', updated_by = 'plan_store', updated_at = now()
                                        WHERE status IN ('open', 'acknowledged', 'in_progress') AND NOT issue_id = ANY(%s)""",
                                    (ids,)).rowcount
                back = conn.execute(f"""UPDATE {S}.issue_workflow SET status = 'open', updated_at = now(), reported_at = NULL
                                        WHERE status = 'resolved' AND updated_by = 'plan_store' AND issue_id = ANY(%s)""",
                                    (ids,)).rowcount
                print(f"resolved (no longer found): {gone}, reopened (found again): {back}")
            print("issue_workflow:", conn.execute(f"SELECT status, count(*) FROM {S}.issue_workflow GROUP BY 1 ORDER BY 1").fetchall())

    def unreported(self, issue_ids):
        """Issue id -> owner of those issues that are still `open` and that nobody was told about yet."""
        with self.connect(read_only=True) as conn:
            return dict(conn.execute(f"""SELECT issue_id, owner FROM {self.schema}.issue_workflow
                                         WHERE status = 'open' AND reported_at IS NULL AND issue_id = ANY(%s)""", (list(issue_ids),)).fetchall())

    def mark_reported(self, issue_ids):
        with self.connect() as conn:
            conn.execute(f"UPDATE {self.schema}.issue_workflow SET reported_at = now() WHERE issue_id = ANY(%s)", (list(issue_ids),))

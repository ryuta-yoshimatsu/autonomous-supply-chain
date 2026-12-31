"""Start and follow the replan job (notebooks 13, 12 with `capacity_pass=true`, 14).

The app's service principal may only run and view this one job. The job runs as its owner and accepts one run at a time. The new
plans are recommendations: approval stays with a person.
"""

import os
import time

from databricks.sdk import WorkspaceClient

JOB_ID = os.getenv("REPLAN_JOB_ID", "")
SCHEMA = os.getenv("TWIN_SCHEMA", "monitoring")
STEPS = {"schedule": "production schedule", "purchases": "material plan and purchases", "plan_store": "new recommended plans"}
_refreshed: set = set()   # finished runs whose results this app process has already loaded


def available() -> bool:
    return bool(JOB_ID)


def last_run() -> dict | None:
    """The latest replan of the schema this app shows, or None."""
    for r in WorkspaceClient().jobs.list_runs(job_id=int(JOB_ID), limit=10, expand_tasks=True):
        params = {p.name: p.value or p.default for p in r.job_parameters or []}
        value = lambda x: x.value if x else None
        if params.get("monitoring_schema") != SCHEMA or value(r.state.life_cycle_state) == "SKIPPED":   # skipped: one was running
            continue
        tasks = {t.task_key: t.state for t in r.tasks or []}
        done = [k for k in STEPS if k in tasks and value(tasks[k].result_state) == "SUCCESS"]
        current = next((k for k in STEPS if k not in done), None)
        running = value(r.state.life_cycle_state) not in ("TERMINATED", "INTERNAL_ERROR")
        return dict(run_id=r.run_id, running=running, ok=value(r.state.result_state) == "SUCCESS", step=len(done) + 1,
                    step_name=STEPS.get(current, ""), by=params.get("requested_by") or "a scheduled or manual run",
                    started=r.start_time / 1000, seconds=int(((not running and r.end_time) or time.time() * 1000) - r.start_time) // 1000)
    return None


def start(user: str, last: dict | None) -> None:
    if "@" not in (user or ""):
        raise PermissionError("A replan needs a signed-in person.")
    params = {"monitoring_schema": SCHEMA, "requested_by": user}
    parts = os.getenv("LAKEBASE_ENDPOINT", "").split("/")          # projects/<project>/branches/<branch>/endpoints/<endpoint>
    if len(parts) >= 4:
        params.update(lakebase_project=parts[1], lakebase_branch=parts[3])
    # Two people pressing at the same moment get the same run.
    WorkspaceClient().jobs.run_now(job_id=int(JOB_ID), job_parameters=params,
                                   idempotency_token=f"replan-{SCHEMA}-{last['run_id'] if last else 'first'}")


def newly_finished(run: dict | None) -> bool:
    """True once per finished run: the cached tables are then out of date."""
    if not run or run["running"] or run["run_id"] in _refreshed:
        return False
    _refreshed.add(run["run_id"])
    return True

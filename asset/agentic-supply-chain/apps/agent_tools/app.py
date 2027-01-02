"""Tools for the supply chain agent, as an MCP server for the Genie agent.

The app runs with its own login. It cannot read the tables (Genie does that as the signed-in user) and cannot approve plans (the
database refuses it). Every call is kept in `plan_store.agent_tool_call`.
"""

import functools
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Literal

from databricks.sdk import WorkspaceClient
from fastmcp import FastMCP
from pydantic import BaseModel, Field
from starlette.middleware import Middleware
from starlette.responses import PlainTextResponse

import store

JOB = int(os.environ["WHAT_IF_JOB_ID"])
client = WorkspaceClient()
mcp = FastMCP("supply-chain-tools")
READ_ONLY = {"readOnlyHint": True, "openWorldHint": False}
CHANGES_SOMETHING = {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False}   # Genie asks the user first


def tool(annotations):
    """Registers a tool whose calls are logged. A failed log entry must not hide the answer, but is written to the app's log."""
    def register(f):
        @functools.wraps(f)
        def logged(**arguments):
            answer = "error"
            try:
                answer = f(**arguments)
                return answer
            except Exception as e:
                answer = f"error: {e}"
                raise
            finally:
                try:
                    plain = json.loads(json.dumps(arguments, default=lambda x: x.model_dump(exclude_defaults=True)))
                    store.log(f.__name__, plain, answer if isinstance(answer, str) else json.dumps(answer))
                except Exception:
                    logging.exception("could not log the call of %s", f.__name__)
        return mcp.tool(annotations=annotations)(logged)
    return register


def status(run):
    return (run.state.result_state or run.state.life_cycle_state).value


class Change(BaseModel):
    """One change. Fill only the fields that belong to its type."""
    type: Literal["supplier_shutdown", "machine_down", "service_level"]
    supplier: str = Field("", description="supplier_shutdown: supplier id, for example V011 (procurement_twin_current.supplier)")
    work_centre: str = Field("", description="machine_down: work centre, for example ROASTER (production_schedule.work_centre)")
    from_week: int = Field(0, description="supplier_shutdown and machine_down: first week, as mrp_plan.week_index (1 = first planned week)")
    to_week: int = Field(0, description="supplier_shutdown and machine_down: last week, same as from_week for a single week")
    value: float = Field(0, description="service_level: the new fill rate target (share of demand delivered from stock), between 0.5 and 1, for example 0.98")
    item: str = Field("", description="service_level, optional: material group or material number (inventory_policy.material_group, .material). "
                                      "Empty: all products")

    def fields(self):
        names = {"supplier_shutdown": ("supplier", "from_week", "to_week"), "machine_down": ("work_centre", "from_week", "to_week"),
                 "service_level": ("value",)}[self.type]
        missing = [n for n in names if not getattr(self, n)]
        if missing:
            raise ValueError(f"{self.type} needs {', '.join(missing)}")
        if self.item and self.type == "service_level":
            names += ("item",)
        return {"type": self.type, **{n: getattr(self, n) for n in names}}


@tool(READ_ONLY)
def recent_what_ifs() -> list[dict]:
    """List the last what-if questions that were run, newest first: id, question, changes, status and start time. Changes nothing."""
    found = []
    for r in client.jobs.list_runs(job_id=JOB, limit=10):
        given = {p.name: p.value if p.value is not None else p.default for p in r.job_parameters or []}
        found.append({"what_if_id": str(r.run_id), "question": given.get("question"), "changes": given.get("changes"), "status": status(r),
                      "started": datetime.fromtimestamp(r.start_time / 1000, timezone.utc).isoformat(timespec="minutes")})
        if len(found) == 10:
            break
    return found


@tool(CHANGES_SOMETHING)
def start_what_if(question: str, changes: list[Change]) -> dict:
    """Start a what-if: plans again with one to three changes and compares the result with the current plan, which stays as it is. Returns an id at once;
    the run takes about 3 minutes. Get the result with the tool that returns the answer of a what-if. `question` is the user's
    question in one sentence."""
    if not 1 <= len(changes) <= 3:
        raise ValueError("give one to three changes")
    if len(list(client.jobs.list_runs(job_id=JOB, active_only=True))) >= 3:
        return {"started": False, "message": "Three what-ifs are already running. Try again in a few minutes."}
    run = client.jobs.run_now(JOB, job_parameters={"changes": json.dumps([c.fields() for c in changes]), "question": question[:500],
                                                   "requested_by": store.ACTOR})
    return {"started": True, "what_if_id": str(run.run_id)}


@tool(READ_ONLY)
def what_if_answer(what_if_id: str) -> dict:
    """Get the answer of a what-if by its id: differences to the current plan, and notes on what it does not cover. Always pass the notes on to the user.
    Waits up to 40 seconds; if it is still running, tell the user and ask again later."""
    for _ in range(9):
        run = client.jobs.get_run(int(what_if_id))
        if run.job_id != JOB:
            raise ValueError("this is not the id of a what-if")
        if run.state.result_state:
            break
        time.sleep(5)
    else:
        return {"status": "RUNNING", "minutes_so_far": round((time.time() - run.start_time / 1000) / 60, 1)}
    output = client.jobs.get_run_output(run.tasks[0].run_id)
    if status(run) != "SUCCESS":
        return {"status": status(run), "error": (output.error or run.state.state_message or "")[:500]}
    if not (output.notebook_output and output.notebook_output.result):
        return {"status": "SUCCESS", "message": "This is an older run. Its answer is in the table what_if_result."}
    return {"status": "SUCCESS", **json.loads(output.notebook_output.result)}


@tool(CHANGES_SOMETHING)
def recommend_what_if(what_if_id: str, reason: str) -> str:
    """Recommend the plan of a finished what-if to the planners. Use it only when the user asks for it. It does not approve anything:
    a planner decides. `reason` is shown to the planner: the problem, the expected effect and what is uncertain."""
    if len(reason.strip()) < 20:
        raise ValueError("give the planner a reason: the problem, the expected effect and what is uncertain")
    return store.recommend(what_if_id, reason.strip()[:2000])


class NoBrowsers:
    """MCP clients send no Origin header. Refusing it stops a web page from calling the tools with a signed-in user's session."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and any(name == b"origin" for name, _ in scope["headers"]):
            return await PlainTextResponse("not for browsers", 403)(scope, receive, send)
        await self.app(scope, receive, send)


app = mcp.http_app(path="/mcp", stateless_http=True, middleware=[Middleware(NoBrowsers)])

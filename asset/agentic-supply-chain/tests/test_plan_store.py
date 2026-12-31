"""Plan store tests on a real Lakebase database, in a schema of their own that is dropped at the end. Skipped if there is no project."""

import importlib.util
import os
import uuid

import pytest

psycopg = pytest.importorskip("psycopg")
from databricks.sdk.errors import NotFound  # noqa: E402

from supply_chain.plan_store import PlanStore  # noqa: E402


class Widgets:
    def __init__(self, **values):
        self.values = values

    def widget(self, name, default, label):
        return self.values.get(name) or default


@pytest.fixture(scope="module")
def database():
    store = PlanStore(Widgets(pg_schema=f"plan_store_test_{uuid.uuid4().hex[:8]}", lakebase_branch=os.getenv("TEST_LAKEBASE_BRANCH")))
    try:
        store.connect().close()
    except NotFound:
        pytest.skip("no Lakebase project yet: run notebook 15 first")
    try:
        store.migrate()
        store.migrate()                                 # must be safe to run again
        yield store
    finally:
        with store.connect() as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {store.schema} CASCADE")


@pytest.fixture
def store(database):
    with database.connect() as conn:
        for table in ("plan_transition_log", "plan_line", "issue_workflow", "plan_version", "scenario", "planner_decision",
                      "refused_transition", "approver"):
            conn.execute(f"DELETE FROM {database.schema}.{table}")
        conn.execute(f"INSERT INTO {database.schema}.approver (db_user) VALUES (session_user)")
    return database


def load(store, run_id):
    line = dict(material="M1", plant="1000", material_text="Beans", material_type="ROH", order_type="BUY", week_index=1,
                week_start="2026-01-05", gross_requirement=5, projected_on_hand=0, planned_receipt=5, planned_release=5,
                planning_uom="KG", primary_supplier="S1", past_due=False)
    with store.connect() as conn:
        return store.load_version(conn, store.baseline(conn), "SUPPLY", "test", run_id, "Test", "2026-01-05", 1, {}, [line], "test")


def move(store, version, *args):
    with store.connect() as conn:
        return conn.execute(f"SELECT {store.schema}.transition_plan(%s{', %s' * len(args)})", (version, *args)).fetchone()[0]


def statuses(store):
    with store.connect() as conn:
        return dict(conn.execute(f"SELECT source_refresh_id, status FROM {store.schema}.plan_version").fetchall())


# --- plan versions and approval ---
def test_a_new_run_replaces_only_recommendations_nobody_approved(store):
    move(store, load(store, "run1"), "approved", "planner", "human")
    load(store, "run2")
    load(store, "run3")
    assert statuses(store) == {"run1": "approved", "run2": "superseded", "run3": "recommended"}


def test_the_same_run_is_loaded_once(store):
    assert load(store, "run1") == load(store, "run1")
    with store.connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {store.schema}.plan_line").fetchone()[0] == 1


def remove_approvers(store):
    with store.connect() as conn:
        conn.execute(f"DELETE FROM {store.schema}.approver")


def refusals(store):
    with store.connect() as conn:
        return conn.execute(f"""SELECT action, claimed_actor, claimed_type, db_user = session_user FROM {store.schema}.refused_transition
                                ORDER BY refusal_id""").fetchall()


def test_an_agent_cannot_approve(store):
    version = load(store, "run1")
    assert move(store, version, "approved", "agent", "agent").startswith("refused")
    assert statuses(store) == {"run1": "recommended"}
    assert refusals(store) == [("APPROVE", "agent", "agent", True)]


@pytest.mark.parametrize("claim", ["human", None])
def test_saying_human_is_not_enough(store, claim):
    version = load(store, "run1")
    remove_approvers(store)
    assert move(store, version, "approved", "anna@company.com", claim).startswith("refused")
    assert statuses(store) == {"run1": "recommended"}
    assert refusals(store) == [("APPROVE", "anna@company.com", claim, True)]


def test_an_approval_is_logged_under_the_real_login(store):
    version = load(store, "run1")
    assert move(store, version, "approved", "someone else") == "approved"
    with store.connect() as conn:
        assert conn.execute(f"""SELECT actor = session_user, actor_type, db_user = session_user FROM {store.schema}.plan_transition_log
                                WHERE action = 'APPROVE'""").fetchall() == [(True, "human", True)]


def test_an_agent_cannot_retire_the_plan_of_record(store):
    version = load(store, "run1")
    move(store, version, "approved", "planner")
    move(store, version, "committed", "planner")
    for claim in ("agent", "system"):
        assert move(store, version, "superseded", "agent", claim).startswith("refused")
    assert statuses(store) == {"run1": "committed"}


def test_the_nightly_check_changes_nothing(store):
    version = load(store, "run1")
    store.check_guardrail([version])
    assert statuses(store) == {"run1": "recommended"} and refusals(store) == []
    assert move(store, version, "approved", "planner") == "approved"        # still an approver


def test_the_function_is_not_open_to_everyone(store):
    with store.connect() as conn:
        assert not conn.execute("SELECT has_function_privilege('public', %s, 'EXECUTE')",
                                (f"{store.schema}.transition_plan(uuid, text, text, text, text, text)",)).fetchone()[0]


def test_an_approver_who_was_removed_does_not_come_back(store):
    remove_approvers(store)
    store.migrate()                                     # runs every night
    with store.connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {store.schema}.approver").fetchone()[0] == 0


def test_a_recommendation_cannot_be_committed_without_approval(store):
    with pytest.raises(psycopg.errors.RaiseException, match="not allowed"):
        move(store, load(store, "run1"), "committed", "planner", "human")


def test_committing_replaces_the_plan_of_record(store):
    for run_id in ("run1", "run2"):
        version = load(store, run_id)
        move(store, version, "approved", "planner", "human")
        move(store, version, "committed", "planner", "human")
    assert statuses(store) == {"run1": "superseded", "run2": "committed"}


# --- issues and email alerts ---
def test_each_issue_is_reported_once_and_again_when_it_comes_back(store):
    store.sync_issues({"A": "Buyer", "B": "Buyer"})
    assert store.unreported(["A"]) == {"A": "Buyer"}    # B is not in the list, for example because it is not severe
    store.mark_reported(["A"])
    store.sync_issues({"A": "Buyer", "B": "Buyer"})
    assert store.unreported(["A", "B"]) == {"B": "Buyer"}
    store.sync_issues({"B": "Buyer"})                   # A is solved
    store.sync_issues({"A": "Buyer", "B": "Buyer"})     # and comes back
    assert store.unreported(["A", "B"]) == {"A": "Buyer", "B": "Buyer"}


def test_what_a_planner_set_on_an_issue_stays(store):
    store.sync_issues({"A": "Buyer"})
    with store.connect() as conn:
        conn.execute(f"UPDATE {store.schema}.issue_workflow SET status = 'acknowledged', owner = 'Anna', updated_by = 'anna'")
    store.sync_issues({"A": "Buyer"})
    with store.connect() as conn:
        assert conn.execute(f"SELECT status, owner FROM {store.schema}.issue_workflow").fetchall() == [("acknowledged", "Anna")]
    assert store.unreported(["A"]) == {}                # already taken up: no email


# --- planner decisions ---
def test_the_latest_decision_counts_and_can_be_undone(store):
    def decide(issue, option, week):
        with store.connect() as conn:
            conn.execute(f"""INSERT INTO {store.schema}.planner_decision (issue_id, option, label, material, plant, due_week_start, qty, decided_by)
                             VALUES (%s, %s, 'x', 'M1', '1000', %s, 1, 'anna')""", (issue, option, week))
    decide("A", "EXPEDITE", "2026-01-12")
    decide("A", "DELAY", "2026-01-12")
    decide("B", "DELAY", "2026-01-12")
    decide("B", "RESET", "2026-01-12")
    decide("C", "DELAY", "2025-12-29")                  # its week is over
    assert [(d["option"], d["due_week_start"]) for d in store.planner_decisions("2026-01-05")] == [("DELAY", "2026-01-12")]


def test_only_a_missing_project_means_no_decisions_yet(database):
    assert PlanStore(Widgets(lakebase_project=f"none-{uuid.uuid4().hex[:8]}")).planner_decisions("2026-01-05") == []
    with pytest.raises(NotFound):                                     # a wrong branch must not drop decisions silently
        PlanStore(Widgets(lakebase_branch="does-not-exist")).planner_decisions("2026-01-05")


# --- what-ifs and the agent ---
def load_what_if(store, name, run_id):
    with store.connect() as conn:
        scenario = store.what_if(conn, name, "supplier closed", {"base_plan_id": "run1"})
        return store.load_version(conn, scenario, "SUPPLY", "test", run_id, "What-if", "2026-01-05", 1, {}, [], "test", status="simulated")


def test_a_what_if_replaces_nothing(store):
    load(store, "run1")
    load_what_if(store, "a", "what-if1")
    assert statuses(store) == {"run1": "recommended", "what-if1": "simulated"}


def test_an_agent_can_recommend_a_what_if_but_not_approve_it(store):
    version = load_what_if(store, "a", "what-if1")
    assert move(store, version, "recommended", "agent", "agent") == "recommended"
    assert move(store, version, "approved", "agent", "agent").startswith("refused")
    assert statuses(store) == {"what-if1": "recommended"}


def test_a_new_plan_replaces_recommended_what_ifs_but_the_same_plan_does_not(store):
    load(store, "run1")
    move(store, load_what_if(store, "a", "what-if1"), "recommended", "agent", "agent")
    load(store, "run1")                                                # loaded again, nothing new
    assert statuses(store)["what-if1"] == "recommended"
    load(store, "run2")
    assert statuses(store) == {"run1": "superseded", "what-if1": "superseded", "run2": "recommended"}


def test_an_approver_cannot_be_the_agent(store):
    with pytest.raises(ValueError, match="approver list"):
        store.migrate(agent_service_principal=store.user)


# --- the agent's own code in apps/agent_tools ---
@pytest.fixture
def agent(store, monkeypatch):
    path = os.path.abspath("../apps/agent_tools/store.py")
    if not os.path.exists(path):
        pytest.skip("apps/agent_tools is not next to the tests")
    spec = importlib.util.spec_from_file_location("agent_store", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def connect():
        conn = store.connect()
        conn.row_factory = psycopg.rows.dict_row
        return conn
    monkeypatch.setattr(module, "S", store.schema)
    monkeypatch.setattr(module, "connect", connect)
    return module


def test_the_agent_recommends_next_to_the_current_plan(store, agent):
    load(store, "run1")
    load_what_if(store, "7", "what-if7")
    assert agent.recommend("7", "a reason").startswith("Recommended")
    assert statuses(store) == {"run1": "recommended", "what-if7": "recommended"}
    assert "already recommended" in agent.recommend("7", "a reason")
    assert "no saved plan" in agent.recommend("8", "a reason")


def test_the_agent_does_not_recommend_an_outdated_what_if(store, agent):
    load(store, "run1")
    load_what_if(store, "7", "what-if7")                       # made on run1
    load(store, "run2")
    assert "newer plan" in agent.recommend("7", "a reason")
    assert statuses(store)["what-if7"] != "recommended"


def test_the_agents_calls_are_logged(store, agent):
    agent.log("start_what_if", {"question": "x"}, "started")
    with store.connect() as conn:
        assert conn.execute(f"SELECT tool, arguments, answer FROM {store.schema}.agent_tool_call").fetchall() == [
            ("start_what_if", {"question": "x"}, "started")]

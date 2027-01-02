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


# --- the approval code of the Twin Explorer in apps/twin_explorer ---
@pytest.fixture
def app(store, monkeypatch):
    path = os.path.abspath("../apps/twin_explorer/store.py")
    if not os.path.exists(path):
        pytest.skip("apps/twin_explorer is not next to the tests")
    spec = importlib.util.spec_from_file_location("app_store", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.real_connect, module.logins = module._connect, []

    def connect(user=None, token=None):
        module.logins.append((user, token))
        conn = store.connect()
        conn.row_factory = psycopg.rows.dict_row
        return conn
    monkeypatch.setattr(module, "S", store.schema)
    monkeypatch.setattr(module, "_connect", connect)
    return module


def load_pair(store, run_id, what_if=None):
    """A material plan and the schedule it is built on, as 15 and 19 load them."""
    with store.connect() as conn:
        scenario = store.what_if(conn, what_if, "supplier closed", {"question": "And if?"}) if what_if else store.baseline(conn)
        for plan_type, run, summary in (("SUPPLY", run_id, {"schedule_refresh_id": f"{run_id}-schedule"}),
                                        ("PRODUCTION", f"{run_id}-schedule", {"mrp_refresh_id": "mrp"})):
            version = store.load_version(conn, scenario, plan_type, "test", run, run, "2026-01-05", 1, summary, [], "test",
                                         status="simulated" if what_if else "recommended")
            if what_if:
                conn.execute(f"SELECT {store.schema}.transition_plan(%s, 'recommended', 'agent', 'agent', 'fewer late orders')", (version,))


def waiting(app, run_id):
    return next(g for g in app.together(app.plans()["plans"]) if g[0]["source_refresh_id"] == run_id)


def test_a_plan_and_its_schedule_are_shown_and_decided_together(store, app):
    load_pair(store, "run1")
    load_pair(store, "what-if1", what_if="1")
    groups = app.together(app.plans()["plans"])
    assert sorted(tuple(p["source_refresh_id"] for p in g) for g in groups) == [("run1", "run1-schedule"), ("what-if1", "what-if1-schedule")]
    assert waiting(app, "what-if1")[0]["agent_reason"] == "fewer late orders" and waiting(app, "run1")[0]["agent_reason"] is None
    assert app.decide(waiting(app, "run1"), "approved", "", store.user, "token") is None
    assert app.decide(waiting(app, "run1"), "committed", "go", store.user, "token") is None
    assert statuses(store) == {"run1": "committed", "run1-schedule": "committed", "what-if1": "recommended", "what-if1-schedule": "recommended"}
    assert (store.user, "token") in app.logins                         # as the person, not as the app
    assert {(h["action"], h["actor"]) for h in app.plans()["history"]} == {("APPROVE", store.user), ("COMMIT", store.user)}


def test_committing_in_the_app_replaces_both_old_plans(store, app):
    for run_id in ("run1", "run2"):
        load_pair(store, run_id)
        for status in ("approved", "committed"):
            assert app.decide(waiting(app, run_id), status, "", store.user, "token") is None
    assert statuses(store) == {"run1": "superseded", "run1-schedule": "superseded", "run2": "committed", "run2-schedule": "committed"}


def test_a_rejection_keeps_the_reason(store, app):
    load_pair(store, "run1")
    assert app.decide(waiting(app, "run1"), "rejected", "too late", store.user, "token") is None
    assert set(statuses(store).values()) == {"rejected"}
    assert {h["comment"] for h in app.plans()["history"]} == {"too late"}


def test_the_app_cannot_approve_for_someone_who_is_not_an_approver(store, app):
    load_pair(store, "run1")
    with store.connect() as conn:
        conn.execute(f"DELETE FROM {store.schema}.approver")
    assert app.decide(waiting(app, "run1"), "approved", "", store.user, "token").startswith("refused")
    assert set(statuses(store).values()) == {"recommended"}
    with store.connect() as conn:
        assert conn.execute(f"SELECT count(*) FROM {store.schema}.refused_transition").fetchone()[0] == 1


def test_a_plan_that_changed_meanwhile_is_not_touched(store, app):
    load_pair(store, "run1")
    seen = waiting(app, "run1")
    move(store, seen[1]["id"], "approved", "someone else", "human")
    assert "has changed" in app.decide(seen, "rejected", "no", store.user, "token")
    assert statuses(store) == {"run1": "recommended", "run1-schedule": "approved"}
    assert [len(g) for g in app.together(app.plans()["plans"])] == [1, 1]    # no longer the same status: shown apart


@pytest.mark.parametrize("user, token", [("planner@example.com", None), ("planner@example.com", ""), ("local-user", "token"), (None, "token")])
def test_without_a_signed_in_person_nothing_is_decided(app, user, token):
    with pytest.raises(PermissionError):
        app.decide([], "approved", "", user, token)
    assert app.logins == []


def test_a_decision_signs_in_with_the_persons_own_token(app, monkeypatch):
    def refuse(**login):
        assert (login["user"], login["password"]) == ("planner@example.com", "their token")
        raise psycopg.OperationalError("password authentication failed")
    monkeypatch.setenv("PGHOST", "host")
    monkeypatch.setenv("PGUSER", "the app")
    monkeypatch.setattr(app, "WorkspaceClient", lambda: pytest.fail("used the app's own login"))
    monkeypatch.setattr(app.psycopg, "connect", refuse)
    with pytest.raises(psycopg.OperationalError):
        app.real_connect("planner@example.com", "their token")

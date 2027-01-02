"""The Approvals page: compare waiting plans with the plan of record, and approve, commit or reject them."""

from datetime import date, timedelta

import pandas as pd
import psycopg
import streamlit as st

import store

# what the button says, the status it leads to, the question before it happens, what is shown afterwards
ACTIONS = {
    "approve": ("Approve", "approved", "Approve this plan? It does not become the plan of record yet.",
                "Approved. To work with this plan, make it the plan of record."),
    "commit": ("Make it the plan of record", "committed", "Make this the plan of record? It replaces the current one.",
               "This is now the plan of record."),
    "reject": ("Reject", "rejected", "Reject this plan? This cannot be undone. Please say why.", "Rejected."),
}
TYPES = {"SUPPLY": "material plan", "PRODUCTION": "production schedule", "DEMAND": "demand plan"}
DONE = {"APPROVE": "approved", "COMMIT": "made plan of record", "REJECT": "rejected", "ROLLBACK": "made plan of record again"}


def figures(group: list[dict]) -> dict:
    """The key figures of a material plan and its schedule. None: this plan does not have the figure."""
    s = {p["plan_type"]: p["summary"] for p in group}
    supply, schedule = s.get("SUPPLY", {}), s.get("PRODUCTION", {})
    centres = (schedule.get("by_work_centre") or {}).values()
    return {
        "Production orders": schedule.get("orders"),
        "Late production orders": schedule.get("late_orders"),
        "Production orders without a slot": schedule.get("unscheduled_orders"),
        "Weeks with an overloaded machine": sum(c.get("overload_weeks") or 0 for c in centres) if centres else None,
        "Items with a shortage": supply.get("shortage_items"),
        "Items that should have been ordered already": supply.get("past_due_items"),
        "Purchase orders to change": sum(n for k, n in supply["po_mismatches"].items() if not k.startswith("PLANNED")) if "po_mismatches" in supply else None,
    }


def title(group: list[dict]) -> str:
    return group[0]["label"] if not group[0]["is_baseline"] else " + ".join(p["label"] for p in group)


def _problem(e: Exception) -> str:
    if isinstance(e, psycopg.errors.InsufficientPrivilege):
        return "Your login may not change plans in the plan store. An approver can add you (see notebook 15)."
    if isinstance(e, psycopg.OperationalError):
        print(f"[approvals] sign-in to the plan store failed: {e}", flush=True)
        return "Could not sign in to the plan store as you. Reload the page and try again. The app's log has the details."
    return f"{type(e).__name__}: {e}"


def _buttons(group: list[dict], may: bool, user_id: str, token):
    key, asked = group[0]["id"], st.session_state.get("approval_asked")
    if asked not in [(key, a) for a in ACTIONS]:
        first = "approve" if group[0]["status"] == "recommended" else "commit"
        c1, c2, _ = st.columns([2, 1, 3])
        for column, action in ((c1, first), (c2, "reject")):
            if column.button(ACTIONS[action][0], key=f"{action}_{key}", type="primary" if action == first else "secondary", disabled=not may):
                st.session_state["approval_asked"] = (key, action)
                st.rerun()
        return
    action = asked[1]
    label, to_status, question, done = ACTIONS[action]
    with st.form(f"form_{key}"):
        st.markdown(f"**{question}**")
        comment = st.text_input("Reason" if action == "reject" else "Comment (optional)", max_chars=500)
        c1, c2, _ = st.columns([2, 1, 3])
        yes, no = c1.form_submit_button(f"Yes, {label[0].lower()}{label[1:]}", type="primary"), c2.form_submit_button("Cancel")
    if no:
        del st.session_state["approval_asked"]
        st.rerun()
    if not yes:
        return
    if action == "reject" and not comment.strip():
        st.error("Please give a reason.")
        return
    try:
        refused = store.decide(group, to_status, comment.strip(), user_id, token)
    except Exception as e:
        st.error(f"Nothing was changed. {_problem(e)}")
        return
    del st.session_state["approval_asked"]
    st.session_state["approval_msg"] = (not refused, f"Nothing was changed. {refused}" if refused else done)
    st.rerun()


def _card(group: list[dict], record: dict, may: bool, user_id: str, token):
    plan = group[0]
    with st.container(border=True):
        st.markdown(f"**{'Approved, not yet the plan of record' if plan['status'] == 'approved' else 'Waiting for approval'}**")
        st.text(title(group))
        if not plan["is_baseline"]:
            st.caption("This is a what-if: it assumes the change above. Approve it only if you want to work with that assumption.")
            if plan["question"]:
                st.text(f"Question: {plan['question']}")
        if plan["agent_reason"]:
            st.text(f"Recommended by the agent: {plan['agent_reason']}")
        end = (plan["last_week"] or plan["horizon_start"]) + timedelta(days=6)
        st.caption(f"Contains: {' and '.join(TYPES[p['plan_type']] for p in group)} · covers {plan['horizon_start']:%d %b %Y} to {end:%d %b %Y} · "
                   f"made {plan['created_at']:%Y-%m-%d %H:%M} UTC")
        if end < date.today():
            st.warning("All weeks of this plan are in the past. Load newer source data and plan again before you work with it.")
        elif plan["horizon_start"] + timedelta(days=6) < date.today():
            st.info("The first weeks of this plan are already over.")
        if len(group) == 1 and plan["plan_type"] in ("SUPPLY", "PRODUCTION"):
            st.warning("The matching material plan or schedule has another status, so this decides only one of the two.")
        mine = figures(group)
        table = pd.DataFrame({"This plan": mine, "Plan of record": record}).astype(object)
        st.table(table.map(lambda x: "–" if pd.isna(x) else f"{int(x):,}"))
        for p in group:
            if st.toggle(f"Show the {TYPES[p['plan_type']]}", key=f"lines_{p['id']}"):
                st.dataframe(pd.DataFrame(store.plan_lines(p["id"])), use_container_width=True, hide_index=True)
        _buttons(group, may, user_id, token)


def render(user_id: str, token):
    st.header("✅ Approvals")
    st.caption("Plans wait here until a person decides. First approve a plan, then make it the plan of record. Nothing is sent to suppliers or machines.")
    if not store.available():
        st.info("The plan store is not connected to this app.")
        return
    try:
        data = store.plans()
    except Exception as e:
        st.error(f"The plans cannot be read right now: {type(e).__name__}: {e}")
        return
    if message := st.session_state.pop("approval_msg", None):
        (st.success if message[0] else st.error)(message[1])
    may = bool(token) and user_id in data["approvers"]
    if not may:
        st.info("You can look at the plans, but only people on the approver list can decide. An approver can add you (see notebook 15)."
                if token else "Deciding needs a signed-in person.")
    groups = store.together(data["plans"])
    of_record = [p for p in data["plans"] if p["status"] in ("committed", "monitored")]
    record = figures(of_record)
    waiting = [g for status in ("approved", "recommended") for g in groups if g[0]["status"] == status]
    st.subheader(f"To decide ({len(waiting)})")
    if not waiting:
        st.success("No plan is waiting.")
    for group in waiting:
        _card(group, record, may, user_id, token)
    st.subheader("Plan of record")
    for p in of_record:
        st.text(f"{TYPES[p['plan_type']]}: {p['label']}")
    if not of_record:
        st.caption("None yet.")
    st.subheader("Latest decisions")
    if data["history"]:
        st.dataframe(pd.DataFrame([{"When (UTC)": f"{h['created_at']:%Y-%m-%d %H:%M}", "Plan": h["label"], "Type": TYPES.get(h["plan_type"], h["plan_type"].lower()),
                                    "Decision": DONE[h["action"]], "By": h["actor"], "Comment": h["comment"]} for h in data["history"]]),
                     use_container_width=True, hide_index=True)
    else:
        st.caption("None yet.")

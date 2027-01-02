"""Digital Twin Explorer — Streamlit app over the agentic supply chain monitoring layer.

Visualizes all five digital twins (Demand, Procurement, Production, Distribution, Stock)
and lets users filter and drill down into any series' metric time-series.
"""

import json
import altair as alt
import pandas as pd
import streamlit as st

import approvals
import backend
import network
import replan
import stock
import store
from twins import TWINS

st.set_page_config(page_title="Digital Twin Explorer", page_icon="🔭", layout="wide")


def kpi_value(df: pd.DataFrame, kpi: dict):
    agg = kpi["agg"]
    if agg == "count":
        return f"{len(df):,}"
    col = kpi.get("col")
    if col not in df.columns or df[col].dropna().empty:
        return "—"
    series = pd.to_numeric(df[col], errors="coerce")
    val = series.sum() if agg == "sum" else series.mean()
    if pd.isna(val):
        return "—"
    return kpi.get("fmt", "{:,.2f}").format(val)


def render_filters(df: pd.DataFrame, filter_cols: list) -> pd.DataFrame:
    present = [c for c in filter_cols if c in df.columns]
    if not present:
        return df
    cols = st.columns(len(present))
    out = df
    for i, col in enumerate(present):
        options = sorted([v for v in df[col].dropna().unique().tolist()])
        with cols[i]:
            chosen = st.multiselect(col, options, default=[], key=f"flt_{col}")
        if chosen:
            out = out[out[col].isin(chosen)]
    return out


def _pretty_series(col: str) -> str:
    return col.replace("_qty", "").replace("_", " ").strip().title()


def render_band_chart(ts_reset: pd.DataFrame, spec: dict):
    """One chart: `lines` as coloured lines + `band` (lower, upper) as a shaded interval."""
    lower, upper = spec.get("band", [None, None])
    lines = [c for c in spec.get("lines", []) if c in ts_reset.columns]
    x = alt.X("period_start:T", title=None)
    layers = []

    if lower in ts_reset.columns and upper in ts_reset.columns:
        band_df = ts_reset[["period_start", lower, upper]].copy()
        band_df[lower] = pd.to_numeric(band_df[lower], errors="coerce")
        band_df[upper] = pd.to_numeric(band_df[upper], errors="coerce")
        band_df = band_df.dropna(subset=[lower, upper])
        if not band_df.empty:
            layers.append(
                alt.Chart(band_df).mark_area(opacity=0.22, color="#f59e0b").encode(
                    x=x,
                    y=alt.Y(f"{lower}:Q", title="qty"),
                    y2=f"{upper}:Q",
                    tooltip=[alt.Tooltip("period_start:T", title="period"),
                             alt.Tooltip(f"{lower}:Q", title="lower", format=",.0f"),
                             alt.Tooltip(f"{upper}:Q", title="upper", format=",.0f")],
                )
            )

    if lines:
        long = ts_reset[["period_start", *lines]].copy()
        for c in lines:
            long[c] = pd.to_numeric(long[c], errors="coerce")
        long = long.melt(id_vars="period_start", value_vars=lines,
                         var_name="series", value_name="qty").dropna(subset=["qty"])
        long["series"] = long["series"].map(_pretty_series)
        domain = [_pretty_series(c) for c in lines]
        rng = ["#2563eb", "#d97706", "#16a34a", "#9333ea"][:len(domain)]
        layers.append(
            alt.Chart(long).mark_line(strokeWidth=2).encode(
                x=x,
                y=alt.Y("qty:Q", title="qty"),
                color=alt.Color("series:N", title=None,
                                scale=alt.Scale(domain=domain, range=rng),
                                legend=alt.Legend(orient="bottom")),
                tooltip=[alt.Tooltip("period_start:T", title="period"),
                         alt.Tooltip("series:N", title="series"),
                         alt.Tooltip("qty:Q", title="qty", format=",.0f")],
            )
        )

    if not layers:
        st.info("No data for this chart.")
        return
    st.altair_chart(alt.layer(*layers).properties(height=340).resolve_scale(y="shared"),
                    use_container_width=True)


def render_drilldown(twin_key: str, cfg: dict, df: pd.DataFrame, user_id: str, token):
    st.subheader("Drill down — series time-series")
    if df.empty:
        st.info("No rows match the current filters.")
        return

    keys = cfg["keys"]
    sel = {}
    cols = st.columns(len(keys))
    subset = df
    for i, k in enumerate(keys):
        opts = sorted(subset[k].dropna().unique().tolist()) if k in subset.columns else []
        with cols[i]:
            val = st.selectbox(k, opts, key=f"dd_{twin_key}_{k}")
        sel[k] = val
        if val is not None:
            subset = subset[subset[k] == val]

    label_col = cfg.get("label_col")
    if label_col and label_col in df.columns and not subset.empty:
        st.caption(f"{label_col}: {subset.iloc[0][label_col]}")

    render_history(cfg, sel, user_id, token)


def render_history(cfg: dict, sel: dict, user_id: str, token):
    """The charts of one series over time."""
    where = backend.where_from_keys(sel)
    ts = backend.load_timeseries(cfg["timeseries"], where, user_id, token)
    if ts.empty:
        st.info("No time-series rows for this selection.")
        return

    ts["period_start"] = pd.to_datetime(ts["period_start"])
    ts = ts.sort_values("period_start").set_index("period_start")

    specs = cfg.get("charts", [])
    band_specs = [s for s in specs if s.get("type") == "band"]
    line_specs = [s for s in specs if s.get("type") != "band"]
    ts_reset = ts.reset_index()

    for spec in band_specs:
        st.markdown(f"**{spec['title']}**")
        render_band_chart(ts_reset, spec)

    if line_specs:
        chart_cols = st.columns(min(len(line_specs), 3))
        for i, spec in enumerate(line_specs):
            present = [c for c in spec["cols"] if c in ts.columns]
            if not present:
                continue
            with chart_cols[i % len(chart_cols)]:
                st.markdown(f"**{spec['title']}**")
                data = ts[present].apply(pd.to_numeric, errors="coerce")
                st.line_chart(data, height=240)

    with st.expander("Raw time-series rows"):
        st.dataframe(ts.reset_index(), use_container_width=True, hide_index=True)


def render_twin(twin_key: str, user_id: str, token):
    cfg = TWINS[twin_key]
    st.header(f"{cfg.get('icon', '')} {twin_key} Twin")

    try:
        current = backend.load_current(cfg["current"], user_id, token)
    except Exception as e:  # surface connection / permission errors clearly
        st.error(f"Could not load `{cfg['current']}`: {type(e).__name__}: {e}")
        st.json(backend.diagnostics(token))
        return

    with st.sidebar:
        st.markdown("### Filters")
    # filters in main area (compact)
    filtered = render_filters(current, cfg.get("filters", []))

    # KPI cards
    kpis = cfg.get("kpis", [])
    if kpis:
        cards = st.columns(len(kpis))
        for i, kpi in enumerate(kpis):
            cards[i].metric(kpi["label"], kpi_value(filtered, kpi))

    # Current-state table
    st.subheader("Current state")
    display_cols = [c for c in cfg.get("display", []) if c in filtered.columns] or list(filtered.columns)
    st.dataframe(filtered[display_cols], use_container_width=True, hide_index=True)
    st.caption(f"{len(filtered):,} of {len(current):,} rows")

    st.divider()
    render_drilldown(twin_key, cfg, filtered, user_id, token)


def render_options(options: list, choose=None, key: str = ""):
    """The planner's options side by side, with the checks behind each one. `choose(option)` saves the choice."""
    for i, (col, opt) in enumerate(zip(st.columns(len(options)), options), 1):
        with col.container(border=True):
            st.markdown(f"**{i}. {opt['label']}**")
            st.markdown("Possible" if opt["possible"] else "**Not possible**")
            if opt.get("effect"):
                st.write(opt["effect"])
            st.markdown("\n".join(f"- {'✅' if c['ok'] else '❌'} **{c['check']}:** {c['detail']}" for c in opt["checks"]))
            if st.button("Choose this option", key=f"choose_{key}_{opt['option']}", type="primary",
                         disabled=choose is None or not opt["possible"]):
                choose(opt)


def issue_data(row) -> dict:
    """The structured part of an issue (`attrs_json`), empty if there is none."""
    attrs = row.get("attrs_json")
    return json.loads(attrs) if isinstance(attrs, str) and attrs else {}


def render_decisions(ev, user_id: str, token):
    """Late production: ask the planner, save the choice, and show what was decided. Shown above the list of issues."""
    todo = [(row, data) for _, row in ev.iterrows() if (data := issue_data(row)).get("decision_needed")]
    made, made_at, used, changed = [], None, set(), False
    ready = store.available() and "@" in user_id
    if store.available():
        try:
            latest = store.latest()
            made_at, used = backend.plan_state(user_id, token)
            made = [d for d in latest if d["option"] != "RESET"]
            changed = any(pd.to_datetime(d["decided_at"], utc=True) > made_at for d in latest)
        except Exception as e:
            ready = False
            st.warning(f"Decisions cannot be read or saved right now: {type(e).__name__}: {e}")
    waiting = [d for d in made if str(d["decision_id"]) not in used and pd.to_datetime(d["decided_at"], utc=True) > made_at]
    applied = [d for d in made if str(d["decision_id"]) in used]
    answered = {(d["issue_id"], str(d["due_week_start"])) for d in waiting}
    todo = [(r, x) for r, x in todo if (r["issue_id"], x.get("due_week_start")) not in answered]

    if msg := st.session_state.pop("decision_msg", None):
        st.success(msg)
    if replan.available():
        render_replan(changed, made_at, ready, user_id)
    if todo:
        st.subheader(f"Decisions needed ({len(todo)})")
    for row, data in todo:
        with st.expander(f"{row['title']} · {row['owner']}", expanded=len(todo) <= 3):
            st.write(row["detail"])
            note = st.text_input("Note (optional)", key=f"note_{row['issue_id']}", disabled=not ready)

            def choose(opt, row=row, data=data, note=note):
                _save(dict(issue_id=row["issue_id"], option=opt["option"], label=opt["label"], title=row["title"],
                           material=data["material"], plant=data["plant"], due_week_start=data["due_week_start"],
                           accepted_week_start=opt["week_start"], qty=data["qty"], moves=opt["moves"], note=note), user_id,
                      f"Saved: {opt['label']}. Press Replan now to plan with it.")

            render_options(data["options"], choose if ready else None, row["issue_id"])
            st.caption("Your choice is used in the next replan, which updates the schedule, the material plan and the purchases. Nothing is sent to suppliers."
                       if ready else "Choosing needs a signed-in user and the plan store connection.")
    if waiting or applied:
        st.subheader(f"Decisions made ({len(waiting) + len(applied)})")
    for d in waiting + applied:
        with st.container(border=True):
            c1, c2 = st.columns([6, 1])
            state = "Waiting for a replan" if d in waiting else "Used in the current plan"
            c1.markdown(f"**{d['label']}** · {(d['title'] or d['material']).removeprefix('Decision needed: ')}")
            c1.caption(f"{state} · {d['decided_by']}, {d['decided_at']:%Y-%m-%d %H:%M} UTC" + (f" · {d['note']}" if d["note"] else ""))
            if c2.button("Undo", key=f"undo_{d['decision_id']}", disabled=not ready):
                _save(dict(d, option="RESET", label="Undone", moves=[], note=None), user_id,
                      "Undone. Replan to take it out of the plan; you are asked again if the orders are still late.")
    if todo or waiting or applied:
        st.divider()


@st.fragment(run_every=10)
def render_replan(changed: bool, made_at, ready: bool, user_id: str):
    """The "Replan now" button and the progress of the replan. Refreshes itself every 10 seconds."""
    try:
        run = replan.last_run()
    except Exception as e:
        st.warning(f"The replan job cannot be reached: {type(e).__name__}: {e}")
        return
    if replan.newly_finished(run) or (run and not run["running"] and st.session_state.get("replan_watching") == run["run_id"]):
        st.session_state.pop("replan_watching", None)
        st.cache_data.clear()      # show the new plan, not the cached one
        st.rerun()
    if run and run["running"]:
        st.session_state["replan_watching"] = run["run_id"]
        st.info(f"Replanning, step {min(run['step'], len(replan.STEPS))} of {len(replan.STEPS)}: {run['step_name']} · "
                f"{run['seconds'] // 60} min {run['seconds'] % 60} s · started by {run['by']}. This usually takes 2 to 4 minutes.")
        return
    failed = bool(run) and not run["ok"]
    if failed and made_at is not None and made_at > pd.to_datetime(run["started"] + run["seconds"], unit="s", utc=True):
        failed = False             # the nightly refresh has made a new schedule since then
    if failed:
        st.error(f"The last replan failed at step {run['step']}: {run['step_name']}. The plan may be only partly updated. Try again.")
    c1, c2 = st.columns([1, 5], vertical_alignment="center")
    if c1.button("Replan now", key="replan", type="primary", disabled=not ready or not (changed or failed)):
        try:
            replan.start(user_id, run)
        except Exception as e:
            st.error(f"Not started: {type(e).__name__}: {e}")
            return
        st.rerun(scope="fragment")
    last = f" Last replan: {pd.to_datetime(run['started'], unit='s'):%Y-%m-%d %H:%M} UTC, by {run['by']}." if run else ""
    c2.caption(("A decision changed since the current plan was made. Replan to update the schedule, purchases and PO messages."
                if changed else "The current plan includes all decisions.") + last)


def _save(decision: dict, user_id: str, message: str):
    try:
        store.save(decision, user_id)
    except Exception as e:
        st.error(f"Not saved: {type(e).__name__}: {e}")
        return
    st.session_state["decision_msg"] = message
    st.rerun()


def render_issues(user_id: str, token):
    st.header("🚨 Issues")
    st.caption(
        "Cross-twin abnormalities and planning exceptions from `monitoring.issues`, "
        "with the recommended action from the notebook that raised them."
    )
    try:
        ev = backend.load_issues(user_id, token)
    except Exception as e:
        st.error(f"Could not load issues: {type(e).__name__}: {e}")
        st.json(backend.diagnostics(token))
        return
    if ev.empty:
        st.success("No issues detected.")
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Issues", f"{len(ev):,}")
    c2.metric("High", int((ev["severity"] == "HIGH").sum()))
    c3.metric("Medium", int((ev["severity"] == "MEDIUM").sum()))
    c4.metric("Open", int((ev["status"] == "open").sum()))

    render_decisions(ev, user_id, token)

    filtered = render_filters(ev, ["function", "severity", "status", "issue_type"])

    cols = [c for c in ["severity", "function", "issue_type", "entity_label", "plant", "channel",
                        "title", "detail", "owner", "status", "recommended_action"]
            if c in filtered.columns]
    st.dataframe(filtered[cols], use_container_width=True, hide_index=True)
    st.caption(f"{len(filtered):,} of {len(ev):,} issues")

    st.divider()
    st.subheader("Issue drilldown")
    if filtered.empty:
        st.info("No issues match the current filters.")
        return

    labels = {r["issue_id"]: f"[{r['severity']}] {r['title']}" for _, r in filtered.iterrows()}
    eid = st.selectbox("Issue", list(labels.keys()), format_func=lambda x: labels[x])
    row = filtered[filtered["issue_id"] == eid].iloc[0]

    st.markdown(f"**{row['title']}**")
    st.caption(f"{row['function']} · {row['issue_type']} · severity {row['severity']} · "
               f"owner {row['owner']} · status {row['status']}")
    st.write(f"Detail: {row['detail']}")
    ra = row.get("recommended_action")
    if ra:
        st.success(f"Recommended action: {ra}")
    else:
        st.info("No recommended action — a detection from the twins; review the affected entity below.")
    data = issue_data(row)
    if data:
        if data.get("decision_needed"):
            st.info("The options for this decision are at the top of this page.")
        with st.expander("Details (structured)"):
            st.json(data)

    prefix = {"MATERIAL": "MATERIAL", "SUPPLIER": "SUPPLIER"}.get(row.get("entity_type"))
    if prefix and row.get("entity_id"):
        node_id = f"{prefix}:{row['entity_id']}"
        with st.spinner("Loading affected entity's twin rows…"):
            sections = backend.node_drilldown(node_id, user_id, token)
        if sections:
            st.markdown(f"**Affected {row['entity_type'].lower()}: {row['entity_label']}**")
            tabs = st.tabs(list(sections.keys()))
            for tab, (title, df) in zip(tabs, sections.items()):
                with tab:
                    st.dataframe(df, use_container_width=True, hide_index=True)


def main():
    st.title("🔭 Digital Twin Explorer")
    user_id, token = backend.get_user()
    st.caption(
        f"Agentic supply chain monitoring layer — `{backend.CATALOG}.{backend.SCHEMA}`. "
        "Explore the twin network or drill into any single twin."
    )
    st.sidebar.caption(f"Signed in as: {user_id}")
    view = st.sidebar.radio("View", ["🕸️ Network", "🔭 Twins", "🚨 Issues", "✅ Approvals"])
    if view == "🕸️ Network":
        network.render_network(user_id, token)
    elif view == "🚨 Issues":
        render_issues(user_id, token)
    elif view == "✅ Approvals":
        approvals.render(user_id, token)
    else:
        twin_key = st.sidebar.radio("Digital twin", list(TWINS.keys()),
                                    format_func=lambda k: f"{TWINS[k].get('icon','')} {k}")
        if twin_key == "Stock":
            stock.render(user_id, token, TWINS[twin_key], render_history)
        else:
            render_twin(twin_key, user_id, token)


if __name__ == "__main__":
    main()

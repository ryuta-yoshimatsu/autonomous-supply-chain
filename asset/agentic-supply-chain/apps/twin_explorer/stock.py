"""The Stock page: the inventory twin in plain words, at the three places where stock physically lies."""

import pandas as pd
import streamlit as st

import backend

# place -> (title, what it is). The order is the way the goods take.
PLACES = {
    "PURCHASED": ("1. Purchased materials", "Arrived from suppliers, waiting to be used"),
    "IN_BETWEEN": ("2. Between production steps", "Made here, used in a later step"),
    "FINISHED": ("3. Finished goods", "Ready to be sold or shipped"),
}
OUT, SOON, ENOUGH, MORE, UNKNOWN = "🔴 Out of stock", "🟠 Runs out soon", "🟢 Enough", "🔵 More than needed", "⚪ Use not known"
_ORDER = [OUT, SOON, MORE, ENOUGH, UNKNOWN]
_THOUSAND = {"G": "kg", "ML": "litres"}
_NAMES = {"EA": "pieces", "G": "g", "KG": "kg", "ML": "ml", "L": "litres"}


def quantity(value, uom) -> str:
    """1838530, "G" -> "1,839 kg". Nobody thinks in grams when there are two tonnes of coffee."""
    if value is None or pd.isna(value):
        return "–"
    value, uom = float(value), (uom or "").upper()
    name = _NAMES.get(uom, uom.lower())
    if uom in _THOUSAND and abs(value) >= 1000:
        name, value = _THOUSAND[uom], value / 1000
    digits = 1 if 0 < abs(value) < 10 and value != round(value) else 0
    if value == 1:
        name = {"pieces": "piece", "litres": "litre"}.get(name, name)
    return f"{value:,.{digits}f} {name}".strip()


def days(value) -> str:
    if value is None or pd.isna(value):
        return "–"
    return "less than a day" if value < 1 else "1 day" if value < 2 else f"{int(value):,} days"


def status(row) -> str:
    """In words, from the flags of the twin. The limits behind them are in `planning_config`."""
    if row["is_stockout"]:
        return OUT
    if row["is_low_cover"]:
        return SOON
    if row["is_overstock"]:
        return MORE
    return UNKNOWN if pd.isna(row["days_of_cover_effective"]) else ENOUGH


def place(row) -> str:
    """Made here and used here: between two steps. Otherwise sold as it is, or bought to be used."""
    if row["is_made"] and row["is_used"]:
        return "IN_BETWEEN"
    return "FINISHED" if row["is_made"] or row["node_type"] == "FINISHED_GOOD" else "PURCHASED"


def on_the_way(row) -> str:
    """Open purchase orders, with the next date. Orders in different units are counted, not added up."""
    if not row["open_lines"] or pd.isna(row["open_lines"]):
        return "–"
    n = int(row["open_lines"])
    what = f"{n} orders" if pd.isna(row["open_qty"]) else quantity(row["open_qty"], row["open_uom"])
    when = f"next {pd.Timestamp(row['next_due']):%d %b}" if row["next_due"] is not None and not pd.isna(row["next_due"]) else "no date"
    late = int(row["late_lines"] or 0)
    return f"{what}, {when}" + (f" ({late} late)" if late else "")


def load(user_id: str, token) -> pd.DataFrame:
    """One row per item and plant: the twin, its place, and what is on the way."""
    df = backend.run_query(f"""
        WITH bom AS (SELECT DISTINCT parent, comp, plant FROM {backend.fq('v_material_bom_edges')}),
        orders AS (
          SELECT material, plant, count(*) AS open_lines, max(uom) AS open_uom, min(due_date) AS next_due,
                 CASE WHEN count(DISTINCT uom) = 1 THEN sum(open_qty) END AS open_qty, count_if(is_overdue) AS late_lines
          FROM {backend.fq('procurement_open_receipts')} WHERE open_qty > 0 GROUP BY material, plant)
        SELECT i.*, n.node_type, o.open_lines, o.open_uom, o.next_due, o.open_qty, o.late_lines,
               EXISTS (SELECT 1 FROM bom b WHERE b.parent = i.material AND b.plant = i.plant) AS is_made,
               EXISTS (SELECT 1 FROM bom b WHERE b.comp = i.material AND b.plant = i.plant) AS is_used
        FROM {backend.fq('inventory_twin_current')} i
        LEFT JOIN {backend.fq('v_network_nodes')} n ON n.node_id = concat('MATERIAL:', i.material)
        LEFT JOIN orders o ON o.material = i.material AND o.plant = i.plant""", user_id, token)
    if df.empty:
        return df
    df = df.assign(place=df.apply(place, axis=1), status=df.apply(status, axis=1))
    return df.sort_values("days_of_cover_effective", na_position="last").reset_index(drop=True)


def table(df: pd.DataFrame) -> pd.DataFrame:
    """What the page shows for one place."""
    out = pd.DataFrame({
        "Item": df["material_text"],
        "Status": df["status"],
        "In stock": [quantity(v, u) for v, u in zip(df["on_hand_qty"], df["uom"])],
        "Used per day": [quantity(v, u) for v, u in zip(df["effective_daily_rate"], df["uom"])],
        "Lasts": [days(v) for v in df["days_of_cover_effective"]],
        "Runs out on": [f"{pd.Timestamp(d):%d %b %Y}" if d is not None and not pd.isna(d) else "–" for d in df["projected_stockout_date"]],
        "On the way": [on_the_way(r) for _, r in df.iterrows()],
    })
    if df["plant"].nunique() > 1:
        out.insert(1, "Plant", df["plant"].values)
    return out


def render(user_id: str, token, cfg: dict, show_history):
    """`show_history(cfg, keys, user_id, token)` draws the charts of one item, as for the other twins."""
    st.header("📦 Stock")
    try:
        df = load(user_id, token)
    except Exception as e:
        st.error(f"Could not load the stock: {type(e).__name__}: {e}")
        st.json(backend.diagnostics(token))
        return
    if df.empty:
        st.info("No stock data.")
        return
    st.caption(f"What lies between buying, making and shipping. State of {pd.Timestamp(df['as_of_date'].max()):%d %B %Y}.")

    groups = {k: df[df["place"] == k].reset_index(drop=True) for k in PLACES}
    for col, (key, (title, what)) in zip(st.columns(len(PLACES)), PLACES.items()):
        with col.container(border=True):
            st.markdown(f"**{title}**")
            st.caption(what)
            counts = groups[key]["status"].value_counts()
            st.markdown(f"{len(groups[key])} items  \n" + "  \n".join(f"{s}: **{counts[s]}**" for s in _ORDER if s in counts))

    for key, (title, _) in PLACES.items():
        if not groups[key].empty:
            st.subheader(title)
            st.dataframe(table(groups[key]), use_container_width=True, hide_index=True)
    st.caption("\"Used per day\" is the average demand of the last 13 weeks for items we sell, and recent use for everything else. "
               "\"Lasts\" counts only what is in stock, not what is on the way.")

    st.divider()
    st.subheader("History of one item")
    many = df["plant"].nunique() > 1
    i = st.selectbox("Item", df.index, format_func=lambda i: df.at[i, "material_text"] + (f" · plant {df.at[i, 'plant']}" if many else ""))
    show_history(cfg, {k: df.at[i, k] for k in cfg["keys"]}, user_id, token)

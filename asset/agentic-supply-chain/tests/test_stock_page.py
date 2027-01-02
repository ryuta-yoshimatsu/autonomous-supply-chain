"""The words on the app's Stock page. Skipped where the app's packages are not installed."""

import os
import sys

import pandas as pd
import pytest

pytest.importorskip("streamlit")
pytest.importorskip("databricks.sql")
APP = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "apps", "twin_explorer"))
if not os.path.exists(APP):
    pytest.skip("apps/twin_explorer is not next to the tests", allow_module_level=True)
sys.path.insert(0, APP)
import stock  # noqa: E402


def item(**changes):
    row = dict(material="M1", material_text="Oat milk", plant="1000", uom="ML", on_hand_qty=427270.0, effective_daily_rate=64619.7,
               days_of_cover_effective=6.6, projected_stockout_date="2026-08-10", is_stockout=False, is_low_cover=False, is_overstock=False,
               node_type="RAW_MATERIAL", is_made=False, is_used=True, open_lines=None, open_uom=None, next_due=None, open_qty=None, late_lines=None)
    return pd.Series(dict(row, **changes))


@pytest.mark.parametrize("value, uom, text", [
    (427270, "ML", "427 litres"), (1838530, "G", "1,839 kg"), (8266, "KG", "8,266 kg"), (403, "EA", "403 pieces"),
    (4.58, "EA", "4.6 pieces"), (500, "G", "500 g"), (0, "EA", "0 pieces"), (1, "EA", "1 piece"), (1000, "ML", "1 litre"), (None, "EA", "–"), (float("nan"), "G", "–"), (3, "BOX", "3 box")])
def test_quantity_in_words(value, uom, text):
    assert stock.quantity(value, uom) == text


def test_days_are_rounded_down():
    assert [stock.days(d) for d in (0.4, 1.9, 6.9, 127.4, None)] == ["less than a day", "1 day", "6 days", "127 days", "–"]


def test_status_follows_the_flags_of_the_twin():
    assert stock.status(item()) == stock.ENOUGH
    assert stock.status(item(is_low_cover=True)) == stock.SOON
    assert stock.status(item(is_overstock=True)) == stock.MORE
    assert stock.status(item(is_stockout=True, is_low_cover=True)) == stock.OUT
    assert stock.status(item(days_of_cover_effective=None)) == stock.UNKNOWN


def test_place_follows_the_bill_of_materials():
    assert stock.place(item()) == "PURCHASED"
    assert stock.place(item(is_used=False)) == "PURCHASED"                                # e.g. plates: bought, in no recipe
    assert stock.place(item(is_made=True, node_type="FINISHED_GOOD")) == "IN_BETWEEN"     # roasted bulk coffee
    assert stock.place(item(is_made=True, is_used=False, node_type="FINISHED_GOOD")) == "FINISHED"
    assert stock.place(item(is_used=False, node_type="FINISHED_GOOD")) == "FINISHED"      # a mug: bought and sold


def test_on_the_way():
    order = dict(open_lines=4, open_uom="EA", next_due="2026-07-31", open_qty=206.0, late_lines=1)
    assert stock.on_the_way(item()) == "–"
    assert stock.on_the_way(item(**order)) == "206 pieces, next 31 Jul (1 late)"
    assert stock.on_the_way(item(**dict(order, open_qty=None, late_lines=0))) == "4 orders, next 31 Jul"


def test_plant_is_shown_only_when_there_are_several():
    one = pd.DataFrame([item().to_dict()]).assign(status=stock.ENOUGH)
    assert "Plant" not in stock.table(one)
    assert list(stock.table(pd.concat([one, one.assign(plant="2000")]))["Plant"]) == ["1000", "2000"]

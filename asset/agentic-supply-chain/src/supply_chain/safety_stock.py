"""Safety stock for a fill rate target: the smallest stock that would have delivered the target share of demand in the backtest.

The backtest of the chosen models says how far demand was above the forecast, summed over the weeks a delivery takes plus the time
until the next review. No distribution is assumed. Fill rate = share of the demanded quantity that is delivered from stock.
"""

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from pyspark.sql import functions as F

MIN_WINDOWS = 20                      # with fewer backtest windows an item uses the median of the others


@dataclass
class Backtest:
    """Running totals (week 1, weeks 1-2, ...) per item ("material|plant"): item -> (forecast, actual), windows x weeks."""
    totals: dict = field(default_factory=dict)

    def windows(self, item):
        return len(self.totals[item][0]) if item in self.totals else 0

    def horizon(self):
        return min((f.shape[1] for f, _ in self.totals.values()), default=0)

    def _shortage(self, item, weeks, review, stock):
        """Demand of the last `review` weeks that could not be delivered, per window. What was short before counts for earlier weeks."""
        forecast, actual = self.totals[item]
        available = forecast[:, weeks - 1] + stock
        before = actual[:, weeks - review - 1] if weeks > review else 0.0
        return np.maximum(0.0, actual[:, weeks - 1] - available) - np.maximum(0.0, before - available), actual[:, weeks - 1] - before

    def fill_rate(self, item, weeks, review, stock):
        short, demand = self._shortage(item, weeks, review, stock)
        return 1.0 - short.sum() / demand.sum() if demand.sum() > 0 else 1.0

    def windows_short(self, item, weeks, stock):
        """In how many windows the stock would not have been enough."""
        forecast, actual = self.totals[item]
        return int((actual[:, weeks - 1] - forecast[:, weeks - 1] - stock > 1e-6).sum())

    def _own(self, item, weeks, review, target):
        if self.fill_rate(item, weeks, review, 0.0) >= target:
            return 0.0
        forecast, actual = self.totals[item]
        low, high = 0.0, float((actual[:, weeks - 1] - forecast[:, weeks - 1]).max())     # with `high` nothing is ever short
        for _ in range(60):
            middle = (low + high) / 2
            low, high = (low, middle) if self.fill_rate(item, weeks, review, middle) >= target else (middle, high)
        return high

    def needed(self, item, weeks, review, target, expected):
        """(safety stock, from the item's own backtest?). Without enough windows: the median share of demand that the others need."""
        assert 0.5 < target < 1, f"{item}: the fill rate target must be between 0.5 and 1, got {target}"
        assert weeks <= self.horizon(), f"{item}: {weeks} weeks to cover, longer than the backtest ({self.horizon()} weeks)"
        if self.windows(item) >= MIN_WINDOWS:
            return self._own(item, weeks, review, target), True
        others = [self._own(i, weeks, review, target) / f[:, weeks - 1].mean() for i, (f, _) in self.totals.items()
                  if len(f) >= MIN_WINDOWS and f[:, weeks - 1].mean() > 0]
        assert others, f"{item}: no item has {MIN_WINDOWS} backtest windows, so there is nothing to base a safety stock on"
        return float(np.median(others)) * expected, False


def running_totals(backtest, channels_per_item, skip=0):
    """Add up the channels of an item per window (only windows that all its channels have), then the weeks."""
    found = {}
    for (item, _), g in backtest.groupby(["item", "window"]):
        if len(g) == channels_per_item[item]:
            pair = [np.cumsum(np.sum(np.stack(g[c].tolist()), axis=0)[skip:]) for c in ("forecast", "actual")]
            found.setdefault(item, []).append(pair)
    return Backtest({item: tuple(np.stack(x) for x in zip(*pairs)) for item, pairs in found.items()})


def load(run, forecast_table):
    """The backtest of the models that notebook 03 chose for the current forecast."""
    plan = run.spark.table(forecast_table).where("IsCurrentVersion").select(
        F.concat_ws("|", "MaterialNumber_MATNR", "Plant_WERKS").alias("item"), F.col("DistributionChannel_VTWEG").alias("channel"),
        F.col("ForecastModel").alias("model"), "JobRunId", F.col("PeriodStart").cast("timestamp").alias("week"),
        F.col("ForecastOrigin").cast("timestamp").alias("origin")).toPandas()
    plan["unique_id"] = plan["item"] + "|" + plan["channel"]
    forecast_run = plan["JobRunId"].iloc[0]
    skip = int((plan["week"].min() - plan["origin"].max()).days // 7) - 1    # a running week that is not published
    series = plan.drop_duplicates("unique_id")[["unique_id", "model", "item"]]
    backtest = (run.spark.table(f"{run.forecasting}.demand_evaluation_output").where(F.col("run_id") == forecast_run)
                .select("unique_id", "model", F.col("backtest_window_start_date").alias("window"), "forecast", "actual").toPandas()
                .merge(series, on=["unique_id", "model"]))
    assert len(backtest), f"no backtest for the current forecast (run {forecast_run}) in {run.forecasting}: run notebook 03 first"
    found = running_totals(backtest, series.groupby("item").size(), skip)
    print(f"{len(found.totals)} items, up to {max(map(found.windows, found.totals))} backtest windows; weeks skipped: {skip}")
    return found

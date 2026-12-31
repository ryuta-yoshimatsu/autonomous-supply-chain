"""Safety stock from Many Model Forecasting: how far demand was above the forecast, summed over several weeks.

The backtest of the chosen models is turned into running totals (week 1, weeks 1-2, ...) and calibrated with
`calibrate_intervals`. Two settings matter:
- method `conformal`: the models' own intervals are for single weeks, so only the errors of the totals are used;
- `pool_horizon = False`: mixing the weeks of a series would be wrong here, a 13-week total has a much larger error.
"""

import numpy as np
import pandas as pd
from mmf_sa import calibrate_intervals
from pyspark.sql import functions as F


def _chosen_forecast(run, table):
    plan = run.spark.table(table).where("IsCurrentVersion").select(
        F.concat_ws("|", "MaterialNumber_MATNR", "Plant_WERKS").alias("item"), F.col("DistributionChannel_VTWEG").alias("channel"),
        F.col("ForecastModel").alias("model"), "JobRunId", F.col("PeriodStart").cast("timestamp").alias("week"),
        F.col("ForecastOrigin").cast("timestamp").alias("origin"), F.col("ForecastQuantity").cast("double").alias("qty")).toPandas()
    plan["unique_id"] = plan["item"] + "|" + plan["channel"]
    return plan


def _backtest_totals(backtest, channels_per_item, skip, forecast_run):
    """Add up the channels of an item per window (only windows that all its channels have), then the weeks."""
    totals = []
    for (item, window), g in backtest.groupby(["item", "window"]):
        if len(g) == channels_per_item[item]:
            forecast, actual = (np.cumsum(np.sum(np.stack(g[c].tolist()), axis=0)[skip:]) for c in ("forecast", "actual"))
            totals.append((item, pd.Timestamp(window).to_pydatetime(), forecast.tolist(), actual.tolist(), "chosen", forecast_run))
    return totals


def margins(run, forecast_table, prefix, service_level):
    """Safety margin per item ("material|plant") for the total demand of 1, 2, 3, ... weeks.

    Returns (item -> margins, item -> number of backtest windows). An item without its own backtest gets the median margin of
    the others and is missing in the second dictionary. Writes the calibration tables `<forecast schema>.<prefix>_*`."""
    assert 0.5 < service_level < 1, f"service_level must be between 0.5 and 1, got {service_level}"
    level = round((2 * service_level - 1) * 100, 4)                  # one-sided 95% = upper end of the central 90% interval
    out = f"{run.forecasting}.{prefix}"

    plan = _chosen_forecast(run, forecast_table)
    forecast_run = plan["JobRunId"].iloc[0]
    skip = int((plan["week"].min() - plan["origin"].max()).days // 7) - 1    # a running week that is not published
    series = plan.drop_duplicates("unique_id")[["unique_id", "model", "item"]]
    backtest = (run.spark.table(f"{run.forecasting}.demand_evaluation_output").where(F.col("run_id") == forecast_run)
                .select("unique_id", "model", F.col("backtest_window_start_date").alias("window"), "forecast", "actual").toPandas()
                .merge(series, on=["unique_id", "model"]))
    assert len(backtest), f"no backtest for the current forecast (run {forecast_run}) in {run.forecasting}: run notebook 03 first"

    totals = _backtest_totals(backtest, series.groupby("item").size(), skip, forecast_run)
    weekly = plan.groupby(["item", "week"], as_index=False)["qty"].sum().sort_values("week")
    ahead = [(item, [d.to_pydatetime() for d in g["week"]], g["qty"].cumsum().tolist(), "chosen", forecast_run)
             for item, g in weekly.groupby("item")]

    for t in ("evaluation_output", "scoring_output", "evaluation_output_calibration", "evaluation_output_interval_metrics",
              "scoring_output_intervals"):
        run.spark.sql(f"DROP TABLE IF EXISTS {out}_{t}")
    for name, rows, columns in (
            ("evaluation_output", totals, "backtest_window_start_date timestamp, forecast array<double>, actual array<double>"),
            ("scoring_output", ahead, "ds array<timestamp>, y array<double>")):
        (run.spark.createDataFrame(rows, f"unique_id string, {columns}, model string, run_id string")
         .withColumn("run_date", F.current_timestamp()).write.saveAsTable(f"{out}_{name}"))
    # Weekly history per item: gives each item its scale, so that errors of large and small items are comparable.
    (run.spark.table(f"{run.forecasting}.demand_train").withColumn("unique_id", F.regexp_extract("unique_id", r"^(.*)\|[^|]*$", 1))
     .groupBy("unique_id", "ds").agg(F.sum("y").alias("y"))
     .write.mode("overwrite").option("overwriteSchema", "true").saveAsTable(f"{out}_train"))

    result = calibrate_intervals(
        run.spark, train_data=f"{out}_train", evaluation_output=f"{out}_evaluation_output", scoring_output=f"{out}_scoring_output",
        output_prefix=out, freq="W",
        settings={"levels": [level], "method": "conformal", "output_format": "lo_hi", "coverage": {"pool_horizon": False}})
    assert "error" not in result["models"]["chosen"], result["models"]["chosen"]["error"]

    upper = f"y_hi_{level:g}".replace(".", "_")
    margin = {r["unique_id"]: [max(0.0, hi - y) for hi, y in zip(r[upper], r["y"])]
              for r in run.spark.table(f"{out}_scoring_output_intervals").collect()}
    windows = {r["unique_id"]: int(r["n"]) for r in run.spark.table(f"{out}_evaluation_output_calibration")
               .groupBy("unique_id").agg(F.max("n_windows").alias("n")).collect()}
    print(f"{len(margin)} items calibrated at {service_level:.0%} on {max(windows.values())} backtest windows; weeks skipped: {skip}")
    return margin, windows

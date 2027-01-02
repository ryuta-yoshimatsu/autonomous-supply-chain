"""One notebook run: where it reads and writes, its parameters, and how it saves tables."""

import math
import uuid
from functools import cached_property

import pandas as pd
from pyspark.sql import functions as F
from pyspark.sql import types as T

from . import settings


def num(x, default=0.0):
    """Float, or `default` for None, NaN and text that is not a number."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(v) else v


def to_rows(records, schema):
    """Dictionaries -> typed tuples in the order of a Spark schema. None, NaN and missing keys become NULL."""
    cast = {T.IntegerType: int, T.DoubleType: float, T.BooleanType: bool, T.StringType: str,
            T.TimestampType: lambda v: pd.Timestamp(v).to_pydatetime(), T.DateType: lambda v: pd.Timestamp(v).date()}

    def value(v, data_type):
        if v is None or v is pd.NaT or (isinstance(v, float) and math.isnan(v)):
            return None
        return cast.get(type(data_type), lambda x: x)(v)
    return [tuple(value(r.get(f.name), f.dataType) for f in schema.fields) for r in records]


_TYPES = {"string": T.StringType(), "double": T.DoubleType(), "int": T.IntegerType(), "boolean": T.BooleanType(),
          "date": T.DateType(), "timestamp": T.TimestampType()}


def schema_of(**columns):
    """schema_of(material="string", qty="double") -> Spark schema."""
    return T.StructType([T.StructField(name, _TYPES.get(t, t) if isinstance(t, str) else t) for name, t in columns.items()])


def quoted(text):
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def most_specific(values, items, default):
    """(scope type, scope value, value) rows -> (material, plant): value. A later row replaces an earlier one of the same scope."""
    known = {(scope, None if scope == "GLOBAL" else name): value for scope, name, value in values if value is not None}
    return {(r.material, r.plant): next((known[s] for s in (("MATERIAL", r.material), ("MATERIAL_GROUP", r.material_group),
                                                          ("PLANT", r.plant), ("GLOBAL", None)) if s in known), default)
            for r in items.itertuples()}


class Run:
    """run = Run(spark, dbutils). Widgets are created when they are first used, with the defaults of `settings.py`."""

    def __init__(self, spark, dbutils):
        self.spark, self.dbutils = spark, dbutils
        self.id = str(uuid.uuid4())                       # `refresh_id` of everything this run writes
        self.catalog = self.widget("target_catalog", settings.TARGET_CATALOG, "Target catalog")
        self.monitoring = f"{self.catalog}.{self.widget('monitoring_schema', settings.MONITORING_SCHEMA, 'Monitoring schema')}"

    def widget(self, name, default, label):
        self.dbutils.widgets.text(name, default, label)
        return self.dbutils.widgets.get(name).strip()

    @cached_property
    def source(self):
        return (f"{self.widget('source_catalog', settings.SOURCE_CATALOG, 'Source catalog')}."
                f"{self.widget('source_schema', settings.SOURCE_SCHEMA, 'Source schema')}")

    @cached_property
    def forecasting(self):
        return f"{self.catalog}.{self.widget('forecast_schema', settings.FORECAST_SCHEMA, 'Schema for the MMF tables')}"

    # --- reading ---
    def table(self, name):
        return self.spark.table(f"{self.monitoring}.{name}")

    @cached_property
    def _parameters(self):
        if not self.spark.catalog.tableExists(f"{self.monitoring}.planning_config"):
            return {}
        rows = self.table("planning_config").where("scope_type = 'GLOBAL'").orderBy("updated_at").collect()
        return {r["param_key"]: r["value_double"] if r["value_double"] is not None else r["value_string"] for r in rows}

    def param_by_item(self, key, items, default):
        """(material, plant) -> value of `planning_config`, the most specific one. `items` has material, plant and material_group."""
        rows = []
        if self.spark.catalog.tableExists(f"{self.monitoring}.planning_config"):
            rows = self.table("planning_config").where(F.col("param_key") == key).orderBy("updated_at").collect()
        return most_specific(((r["scope_type"], r["scope_value"], r["value_double"]) for r in rows), items, default)

    def param(self, key, default):
        """GLOBAL value of `planning_config`, or `default` when the table or the parameter is missing."""
        value = self._parameters.get(key)
        return default if value is None else value

    # --- writing ---
    def save(self, df, name, comment, columns=None, only=None):
        """Replace a table in the monitoring schema, or with `only` (a SQL condition) just those rows.

        Adds `refresh_id` and `generated_at`. `columns` are the column descriptions."""
        table = f"{self.monitoring}.{name}"
        writer = (df.withColumn("refresh_id", F.lit(self.id)).withColumn("generated_at", F.current_timestamp())
                  .write.mode("overwrite"))
        (writer.option("replaceWhere", only) if only else writer.option("overwriteSchema", "true")).saveAsTable(table)
        self.describe(name, columns or {}, comment)
        rows = self.spark.table(table).where(only) if only else self.spark.table(table)
        print(f"{table}: {rows.count():,} rows")

    def describe(self, name, columns, comment=None):
        """Table and column descriptions; they are lost when a table is overwritten, so every run sets them again."""
        table = f"{self.monitoring}.{name}"
        if comment:
            self.spark.sql(f"COMMENT ON TABLE {table} IS {quoted(comment)}")
        if columns:
            self.spark.sql(f"ALTER TABLE {table} ALTER COLUMN " + ", ".join(f"{c} COMMENT {quoted(t)}" for c, t in columns.items()))

"""The table `issues`: everything that needs attention, from all notebooks.

Each notebook owns its issue types and replaces only those. The same problem gets the same `issue_id` in every run, so notes in the
plan store survive.
"""

import hashlib
from datetime import datetime, timezone

from .run import quoted, schema_of, to_rows

# The roles an issue can belong to. Each has its own email alert (notebook 18).
OWNERS = ("Demand Planner", "Procurement Manager", "Buyer", "Production Planner", "Logistics Manager", "Inventory Planner")

SCHEMA = schema_of(
    issue_id="string", issue_type="string", function="string", severity="string", entity_type="string", entity_id="string",
    entity_label="string", plant="string", channel="string", title="string", detail="string", metric_value="double",
    threshold_value="double", recommended_action="string", attrs_json="string", owner="string", status="string",
    source_table="string", as_of_date="date", detected_at="timestamp", refresh_id="string", generated_at="timestamp")
COMMENT = ("Cross-twin issues (abnormalities and planning exceptions). Each notebook replaces only its own issue types; issue_id "
           "is deterministic.")
COLUMNS = {
    "issue_id": "Deterministic id = sha2(issue_type|entity_id|plant|channel or PO-message key); stable across runs",
    "issue_type": "SUPPLIER_RISK | LOW_OTIF | BOTTLENECK | LOW_YIELD | FULFILLMENT_RISK | LOW_FILL | FORECAST_DRIFT (nb 10) | "
                  "STOCKOUT | LOW_COVER | OVERSTOCK (nb 11) | CAPACITY_OVERLOAD (nb 13) | PO_MISMATCH, MATERIAL_SHORTAGE, "
                  "LATE_PRODUCTION (nb 14)",
    "function": "Owning twin/domain: DEMAND | PROCUREMENT | PRODUCTION | DISTRIBUTION | INVENTORY",
    "severity": "HIGH | MEDIUM | LOW",
    "entity_type": "Type of the affected entity (MATERIAL | SUPPLIER | WORK_CENTRE)",
    "entity_id": "Id of the affected entity (material number, supplier or work centre)",
    "entity_label": "Human-readable label (material text or supplier name)",
    "plant": "Plant context (nullable)",
    "channel": "Distribution/demand channel context (nullable)",
    "title": "One-line human summary of the issue",
    "detail": "Key metrics behind the issue",
    "metric_value": "The measured value that triggered the issue",
    "threshold_value": "The threshold breached (nullable where flag-driven)",
    "recommended_action": "Suggested remediation from the notebook that raised the issue (NULL for nb 10 detections)",
    "attrs_json": "Structured payload (JSON): PO_MISMATCH = the PO message; CAPACITY_OVERLOAD = weekly load vs capacity; "
                  "LATE_PRODUCTION = the planner's options; NULL otherwise",
    "owner": "Default responsible role for this function",
    "status": "Always open here; the plan store tracks the status",
    "source_table": "Table the issue was derived from",
    "as_of_date": "As-of date of the source twin row",
    "detected_at": "Timestamp this issue was derived",
    "refresh_id": "Run id of this issues build",
    "generated_at": "Build timestamp",
}


def issue_id(issue_type, entity_id, plant=None, key=None):
    return hashlib.sha256("|".join([issue_type, entity_id, plant or "", key or ""]).encode()).hexdigest()


def create_table(run):
    """Create the empty table if it does not exist, with descriptions."""
    table = f"{run.monitoring}.issues"
    if not run.spark.catalog.tableExists(table):
        run.spark.createDataFrame([], SCHEMA).write.saveAsTable(table)
    run.describe("issues", COLUMNS, COMMENT)


def replace(run, types, issues):
    """Replace all issues of these types. `issues` are dictionaries with the columns above; ids, status and times are added.
    `key` tells apart several issues of one entity (default: the channel)."""
    assert {i["issue_type"] for i in issues} <= set(types), "an issue type that this notebook does not own"
    now = datetime.now(timezone.utc)
    records = [{"status": "open", "detected_at": now, "generated_at": now, "refresh_id": run.id, **i,
                "issue_id": issue_id(i["issue_type"], i["entity_id"], i["plant"], i.get("key") or i.get("channel"))} for i in issues]
    (run.spark.createDataFrame(to_rows(records, SCHEMA), SCHEMA).write.mode("overwrite")
     .option("replaceWhere", f"issue_type IN ({', '.join(map(quoted, types))})").saveAsTable(f"{run.monitoring}.issues"))
    print("issues:", {t: sum(i["issue_type"] == t for i in issues) for t in types})


REPORT_SCHEMA = "issue_id string, owner string, issue_type string, title string, detail string, recommended_action string"


def report_rows(issues, owners):
    """Rows for the email alerts. `issues`: id -> issue, `owners`: id -> owner in the plan store, for the issues to report. If a
    planner assigned a person instead of a role, the default role gets the email, because there is one alert per role."""
    return [(key, owner if owner in OWNERS else issues[key]["owner"], *(issues[key][c] for c in ("issue_type", "title", "detail", "recommended_action")))
            for key, owner in owners.items()]

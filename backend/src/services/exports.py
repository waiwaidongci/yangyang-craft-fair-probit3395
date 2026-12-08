import csv
import io

from src.database import pool
from src.domain import roster as roster_domain
from src.domain.contract import PRIMARY_OUTPUT, RESOURCE
from src.enums import Verdict
from src.errors import Problem
from src.models import datasets, reviews, runs


def publication(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
        dataset = datasets.retrieve(conn, run["dataset_id"])
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
    return {
        "release_id": run_id,
        "resource": RESOURCE,
        "dataset_id": run["dataset_id"],
        "dataset_sha256": run["report"]["dataset_sha256"],
        "handoff": run["report"]["handoff"],
        "diagnostics": run["report"]["diagnostics"],
        "artifact": run["report"]["artifact"],
        "review": review,
        # Source observations give the roster planner the true work-order
        # unload minutes; the /release HTTP route strips this internal join.
        "observation_rows": dataset["rows"] if dataset is not None else None,
    }


def render_csv(release):
    artifact = release["artifact"]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=artifact["columns"])
    writer.writeheader()
    for row in artifact["records"]:
        # Untrusted sample IDs and categories must not become spreadsheet formulas.
        safe = {
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        }
        writer.writerow(safe)
    return buffer.getvalue()


def artifact_slice(run_id, mode, limit, offset):
    """Read a release's lineage and matching rows in their published order."""
    release = publication(run_id)
    artifact = release["artifact"]
    rows = artifact["records"]
    if mode == "review":
        rows = [row for row in rows if row["review"]]
    elif mode == "routine":
        rows = [row for row in rows if not row["review"]]
    return release, artifact["columns"], rows, rows[offset:offset + limit]


def view_metadata(release, total, offset):
    return {"run_id": release["release_id"], "dataset_sha256": release["dataset_sha256"],
            "action": release["handoff"]["action"], "total": total, "offset": offset}

def workflow_view(run_id, mode, limit, offset, selecting):
    """Expose an approved prediction as a bounded worklist for the receiving shift."""
    release, _, rows, page = artifact_slice(run_id, mode, limit, offset)
    all_records = release["artifact"]["records"]
    if selecting and selecting != PRIMARY_OUTPUT:
        raise Problem(422, "invalid_work_plan_field", "Use this workflow's primary result for work planning.")
    inspect = sum(bool(row["review"]) for row in all_records)
    return {**view_metadata(release, len(rows), offset), "estimate_field": PRIMARY_OUTPUT,
            "inspect_total": inspect, "routine_total": len(all_records) - inspect,
            "items": [work_item(row) for row in page]}

def work_item(row):
    return {"id": row["id"], "estimate": row[PRIMARY_OUTPUT],
            "disposition": "inspect" if row["review"] else "routine"}


GROUP_FIELD = 'queue'
QUANTITY_FIELD = 'hold_unload_minutes'


def group_key(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def grouped_view(run_id, mode, limit, offset, selecting, group):
    """Group eligible records before an optional per-group page is selected."""
    release, _, candidates, _ = artifact_slice(run_id, mode, limit, offset)
    groups = {}
    for row in candidates:
        key = group_key(row[GROUP_FIELD])
        aggregate = groups.setdefault(key, {"count": 0, "review_count": 0})
        aggregate["count"] += 1
        aggregate["review_count"] += int(row["review"])
        if QUANTITY_FIELD:
            aggregate["quantity"] = aggregate.get("quantity", 0) + row[QUANTITY_FIELD]
    if QUANTITY_FIELD:
        for aggregate in groups.values():
            aggregate["quantity"] = round(aggregate["quantity"], 6)
    if group is not None and group not in groups:
        raise Problem(404, "handoff_group_missing", "No released records match that group and mode.")
    if group is None:
        view = workflow_view(run_id, mode, limit, offset, selecting)
    else:
        rows = [row for row in candidates if group_key(row[GROUP_FIELD]) == group]
        # Select after filtering by group so large groups still paginate correctly.
        template = workflow_view(run_id, mode, 1, 0, selecting)
        columns = template.get("columns")
        page = rows[offset:offset + limit]
        if columns:
            items = [{column: row[column] for column in columns} for row in page]
        elif "estimate_field" in template:
            items = [work_item(row) for row in page]
        else:
            items = page
        view = {**template, **view_metadata(release, len(rows), offset), "items": items}
    view.update(group_by=GROUP_FIELD, group_totals=groups, quantity_field=QUANTITY_FIELD,
                selected_group=group)
    # 卸货班临时保留档候补名单：按原始把握排序，按工作单真实卸货分钟核算
    # 90 分钟 / 6 人硬约束（与分页、mode 过滤无关）。
    roster_records = roster_domain.enrich_unload_minutes(
        release["artifact"]["records"], release.get("observation_rows"))
    view["roster"] = roster_domain.select_roster(roster_records)
    view["roster_entry"] = "stand-backfill-roster"
    return view

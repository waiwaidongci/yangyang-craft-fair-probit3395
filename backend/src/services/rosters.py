"""Unloading-shift roster lifecycle backed by the approved run artifact.

The selection/freeze/late rules live in :mod:`src.domain.roster` (pure and
testable); this module only resolves the approved release, persists the frozen
snapshot and records audit events.
"""
from src.database import pool
from src.domain import roster as domain
from src.enums import Verdict
from src.errors import Problem
from src.models import audit, datasets, reviews, rosters as roster_model, runs


def _roster_problem(error: domain.RosterError) -> Problem:
    return Problem(422, "invalid_roster_records", str(error))


def _approved_run(conn, run_id):
    run = runs.retrieve(conn, run_id)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    review = reviews.retrieve(conn, run_id)
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Roster requires reviewer approval.")
    return run


def _roster_records(conn, run):
    """Published work orders enriched with the source unload minutes."""
    dataset = datasets.retrieve(conn, run["dataset_id"])
    observation_rows = dataset["rows"] if dataset is not None else None
    return domain.enrich_unload_minutes(_artifact_records(run), observation_rows)


def _artifact_records(run):
    return run["report"]["artifact"]["records"]


def plan(run_id):
    """Deterministic plan from the original published artifact (no state)."""
    with pool.connection() as conn:
        run = _approved_run(conn, run_id)
        saved = roster_model.get(conn, run_id)
        if saved is not None:
            return domain.roster_readback(saved["state"])
        return domain.select_roster(_roster_records(conn, run))


def issue(run_id, data, actor_id):
    """Issue (or idempotently retry) the frozen roster for an approved run."""
    with pool.connection() as conn:
        run = _approved_run(conn, run_id)
        saved = roster_model.get(conn, run_id)
        if saved is not None:
            # 重试不改换人：已发快照原样回读，仅记录一次重试事件。
            state = domain.retry_issue(saved["state"])
            roster_model.save_state(conn, run_id, state)
            audit.record(conn, actor_id, "roster.issue_retry", run_id,
                         {"version": saved["version"]})
            return state

        state = domain.issue_roster(
            _roster_records(conn, run),
            capacity_minutes=data.capacity_minutes,
            max_people=data.max_people,
        )
        inserted = roster_model.insert_issued(conn, run_id, state, actor_id)
        if inserted is None:  # pragma: no cover - concurrent first issue
            saved = roster_model.get(conn, run_id)
            state = domain.retry_issue(saved["state"])
            roster_model.save_state(conn, run_id, state)
        audit.record(conn, actor_id, "roster.issued", run_id, {
            "selected_ids": state["selected_ids"],
            "reserved_minutes": state["reserved_minutes"],
            "remaining_minutes": state["remaining_minutes"],
            "capacity_minutes": state["capacity_minutes"],
            "max_people": state["max_people"],
        })
        return state


def add_late(run_id, records, actor_id):
    """Register late work orders; they only fill unoccupied capacity."""
    with pool.connection() as conn:
        run = _approved_run(conn, run_id)
        saved = roster_model.get(conn, run_id)
        if saved is None:
            raise Problem(409, "roster_not_issued",
                          "Issue the roster before registering late records.")
        try:
            state = domain.admit_late(saved["state"], records)
        except domain.RosterError as error:
            raise _roster_problem(error) from None
        roster_model.save_state(conn, run_id, state)
        admitted = [m["id"] for m in state["late_members"]]
        audit.record(conn, actor_id, "roster.late_records", run_id, {
            "input_count": len(records),
            "admitted_ids": admitted,
            "duplicate_count": sum(1 for e in state["events"]
                                    if e["type"] == "late_records_deduplicated"
                                    for _ in e.get("ids", [])),
            "reserved_minutes": state["reserved_minutes"],
            "remaining_minutes": state["remaining_minutes"],
        })
        return state


def readback(run_id):
    """Readback the frozen issued roster with late admissions, or the plan."""
    with pool.connection() as conn:
        run = _approved_run(conn, run_id)
        saved = roster_model.get(conn, run_id)
        if saved is not None:
            return domain.roster_readback(saved["state"])
        return domain.select_roster(_roster_records(conn, run))

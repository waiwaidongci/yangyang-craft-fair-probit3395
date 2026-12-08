from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query
from fastapi.responses import Response

from src.enums import Role
from src.principal import current_user, require
from src.schemas.reviews import ReviewInput, ReviewItem
from src.schemas.rosters import RosterIssueInput
from src.services import exports, reviews, rosters


router = APIRouter(prefix="/runs/{run_id}", tags=["Review and handoff"])


@router.get("/review", response_model=ReviewItem)
def read_review(run_id: UUID, _user=Depends(current_user)):
    return reviews.read(run_id)


@router.put("/review", response_model=ReviewItem)
def submit_review(run_id: UUID, data: ReviewInput, user=Depends(require(Role.REVIEWER))):
    return reviews.decide(run_id, user["id"], data)


@router.get("/release")
def release(run_id: UUID, _user=Depends(current_user)):
    payload = exports.publication(run_id)
    # Internal join used by the roster planner; the published manifest keeps
    # its original shape (the observation batch is tracked by dataset SHA).
    payload.pop("observation_rows", None)
    return payload


@router.get("/release.csv", response_class=Response)
def download(run_id: UUID, _user=Depends(current_user)):
    release = exports.publication(run_id)
    return Response(
        exports.render_csv(release), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{release["resource"]}-{run_id}.csv"'},
    )


@router.get("/release/stand-backfill-roster")
def workflow_view(
    run_id: UUID,
    mode: Literal["all", "review", "routine"] = "all",
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    fields: Annotated[str | None, Query(max_length=280)] = None,
    group: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    _user=Depends(current_user),
):
    """Select a page from the approved business handoff."""
    return exports.grouped_view(run_id, mode, limit, offset, fields, group)


def _issue_roster(run_id: UUID, data: RosterIssueInput | None, user: dict):
    payload = data or RosterIssueInput()
    return rosters.issue(run_id, payload, user["id"])


@router.post("/release/stand-backfill-roster", status_code=200)
def issue_roster_entry(
    run_id: UUID,
    data: RosterIssueInput | None = None,
    user=Depends(current_user),
):
    """Issue (or idempotently retry) the unloading-shift waitlist via the
    original roster entry URL. The first issue freezes the selected people;
    repeated calls never swap the issued members."""
    return _issue_roster(run_id, data, user)


@router.post("/release/stand-backfill-roster/issue", status_code=200)
def issue_roster(
    run_id: UUID,
    data: RosterIssueInput | None = None,
    user=Depends(current_user),
):
    """Explicit issue action under the same original entry prefix."""
    return _issue_roster(run_id, data, user)


@router.post("/release/stand-backfill-roster/late", status_code=200)
def add_late_roster_records(
    run_id: UUID,
    payload: Any = Body(default=None),
    user=Depends(current_user),
):
    """Register late-arriving work orders.

    Accepts ``{"records": [...]}`` (also ``late_records``/``rows``) or a bare
    JSON list of work orders. They are ranked by raw confidence and only
    admitted into the still unoccupied minutes/slots; issued people are never
    replaced.
    """
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        records = payload.get("records") or payload.get("late_records") or payload.get("rows") or []
    else:
        records = []
    return rosters.add_late(run_id, records, user["id"])


@router.get("/release/stand-backfill-roster/readback")
def roster_readback(
    run_id: UUID,
    _user=Depends(current_user),
):
    """Verify selected people, raw confidence, reserved minutes and remaining."""
    return rosters.readback(run_id)

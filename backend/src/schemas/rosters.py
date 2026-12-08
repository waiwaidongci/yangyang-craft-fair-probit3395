"""Request schemas for issuing and extending the unloading-shift roster."""
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RosterIssueInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # Defaults are the shift's fixed temporary block; callers may narrow them
    # for rehearsals, but the business contract is 90 minutes / 6 people.
    capacity_minutes: float = Field(default=90.0, gt=0, le=10000)
    max_people: int = Field(default=6, ge=1, le=100)


class LateRecordsInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # Accept the work-order list under the project's conventional key as well
    # as the task vocabulary used by the handoff.
    records: list[dict[str, Any]] = Field(default_factory=list)
    late_records: list[dict[str, Any]] | None = None
    rows: list[dict[str, Any]] | None = None

    def payload(self) -> list[dict[str, Any]]:
        if self.records:
            return self.records
        if self.late_records:
            return self.late_records
        if self.rows:
            return self.rows
        return []

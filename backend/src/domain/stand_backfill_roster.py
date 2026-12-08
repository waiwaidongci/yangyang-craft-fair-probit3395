"""Alias module matching the original release entry slug
``stand-backfill-roster``; canonical implementation in :mod:`src.domain.roster`."""

from src.domain.roster import *  # noqa: F401,F403
from src.domain.roster import (  # noqa: F401
    CAPACITY_MINUTES,
    MAX_PEOPLE,
    Roster,
    RosterError,
    UnloadRoster,
    admit_late,
    build_roster,
    build_roster_readback,
    generate_roster,
    issue_roster,
    roster_readback,
    select_roster,
)

__all__ = ["CAPACITY_MINUTES", "MAX_PEOPLE", "Roster", "RosterError", "UnloadRoster",
           "admit_late", "build_roster", "build_roster_readback", "generate_roster",
           "issue_roster", "roster_readback", "select_roster"]

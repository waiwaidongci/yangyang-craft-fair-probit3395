"""Alias module for the unloading-shift standby roster rules.

The canonical implementation lives in :mod:`src.domain.roster`; this module
re-exports the same API under the task's descriptive name.
"""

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
    confidence_of,
    identifier_of,
    issue_roster,
    minutes_of,
    rank_candidates,
    roster_readback,
    select_roster,
)

__all__ = ["CAPACITY_MINUTES", "MAX_PEOPLE", "Roster", "RosterError", "UnloadRoster",
           "admit_late", "build_roster", "build_roster_readback", "confidence_of",
           "identifier_of", "issue_roster", "minutes_of", "rank_candidates",
           "roster_readback", "select_roster"]

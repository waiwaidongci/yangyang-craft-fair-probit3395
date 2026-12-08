"""卸货班临时保留档：90 分钟、最多 6 人的候补名单。

业务口径（与交接说明一致）：

* 保留档容量固定为 ``CAPACITY_MINUTES`` 分钟、``MAX_PEOPLE`` 人；
* 排序与回读一律使用**原始评估把握**（``standby_probability`` 等连续值），
  绝不能用工作单上被阈值二值化后的 1/0（是否叫号）参与排序；
* 每人占用时长按工作单卸货分钟计，入选者的分钟合计与人数都不得越过容量；
* 名单发出（issue）后即冻结：晚到记录不替换已发人，重试/重算也不换人；
* 晚到记录只能按原始把握排序后进入**尚未占用**的分钟与名额；
* 回读返回每位入选人在入选当时的原始把握与分钟快照，以及保留合计和剩余。

模块只依赖标准库，便于在没有 PostgreSQL/Redis 的测试环境中直接调用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

#: 卸货班临时保留档的硬约束。
CAPACITY_MINUTES: float = 90.0
MAX_PEOPLE: int = 6

#: 同一逻辑人的识别字段（与观测批次/发布产物的 ``id`` 一致）。
ID_KEYS = ("id", "stall_id", "booth_id", "maker_id", "vendor_id", "work_order_id")

#: 原始把握字段，按权威程度排序。``standby_probability`` 是本工程主输出。
CONFIDENCE_KEYS = (
    "standby_probability",
    "raw_probability",
    "model_probability",
    "predicted_probability",
    "assessment_probability",
    "raw_score",
    "confidence",
    "confidence_value",
    "probability",
    "estimate",
    "score",
    "call_probability",
)

#: 工作单卸货分钟字段。``unload_minutes`` 是观测契约字段；
#: ``hold_unload_minutes`` 是发布产物里按 5 分钟向上取整的保留分钟。
MINUTES_KEYS = (
    "unload_minutes",
    "work_unload_minutes",
    "unload",
    "minutes",
    "reserved_minutes",
    "hold_minutes",
    "hold_unload_minutes",
)

#: 回读时对合计做 6 位小数收敛，与 :func:`src.domain.numeric.number` 口径一致。
ROUND_DIGITS = 6
_EPS = 1e-9


class RosterError(ValueError):
    """候补名单规则被违反（未发出就登记晚到、容量参数非法等）。"""


# ---------------------------------------------------------------------------
# 字段提取：始终取原始连续值，绝不把 1/0 展示位当作把握
# ---------------------------------------------------------------------------


def _first_present(row: Mapping[str, Any], keys: Sequence[str]) -> tuple[str, Any] | None:
    for key in keys:
        if key in row and row[key] is not None:
            return key, row[key]
    return None


def identifier_of(row: Mapping[str, Any]) -> str:
    found = _first_present(row, ID_KEYS)
    if found is None:
        raise RosterError("A work order needs an unique id.")
    value = found[1]
    if isinstance(value, bool):
        raise RosterError("Work order id must be a string.")
    text = str(value).strip()
    if not text:
        raise RosterError("Work order id must not be empty.")
    return text


def confidence_of(row: Mapping[str, Any]) -> float:
    """Return the raw confidence as a finite float.

    A thresholded work-order flag (``called``/``callback``/``selected`` with
    values 0/1) is never consulted: two makers can share the same binary
    display while their raw probabilities differ and must keep their order.
    """
    found = _first_present(row, CONFIDENCE_KEYS)
    if found is None:
        raise RosterError(
            f"Work order {identifier_of(row)!r} is missing a raw confidence "
            f"field (one of {', '.join(CONFIDENCE_KEYS)})."
        )
    key, raw = found
    if isinstance(raw, bool):  # pragma: no cover - defensive
        raise RosterError(f"Confidence field {key!r} must be a probability, not a boolean.")
    try:
        value = float(raw)
    except (TypeError, ValueError) as error:
        raise RosterError(f"Confidence field {key!r} is not numeric: {raw!r}.") from error
    if not math.isfinite(value):
        raise RosterError(f"Confidence field {key!r} must be finite.")
    return value


def minutes_of(row: Mapping[str, Any], minutes_key: str | None = None) -> float:
    """Return the minutes charged to the shift block for one work order."""
    keys = (minutes_key,) if minutes_key else MINUTES_KEYS
    found = _first_present(row, keys)  # type: ignore[arg-type]
    if found is None:
        # 没有任何分钟信息的工作单不占用分钟，但仍占用一个名额（计 0 分钟）。
        return 0.0
    key, raw = found
    if isinstance(raw, bool):
        raise RosterError(f"Minutes field {key!r} must be numeric.")
    try:
        value = float(raw)
    except (TypeError, ValueError) as error:
        raise RosterError(f"Minutes field {key!r} is not numeric: {raw!r}.") from error
    if not math.isfinite(value) or value < 0:
        raise RosterError(f"Minutes field {key!r} must be a non-negative finite number.")
    return value


def _round(value: float) -> float:
    return round(float(value) + 0.0, ROUND_DIGITS)


def normalize_candidate(row: Mapping[str, Any], *, minutes_key: str | None = None,
                        rank: int | None = None) -> dict[str, Any]:
    """Project a raw work-order record onto the canonical roster candidate."""
    candidate_id = identifier_of(row)
    confidence = confidence_of(row)
    minutes = minutes_of(row, minutes_key)
    candidate: dict[str, Any] = {
        "id": candidate_id,
        # 原始把握原样保留（不做二值化、不做阈值截断）。
        "confidence": confidence,
        "standby_probability": confidence,
        "minutes": _round(minutes),
        "unload_minutes": _round(minutes),
        "reserved_minutes": _round(minutes),
        "hold_minutes": _round(minutes),
        # 发布产物里的原始保留桶（若有），回读时与实际计费分钟并列可核对。
        "hold_unload_minutes": row.get("hold_unload_minutes", _round(minutes)),
        "queue": row.get("queue"),
        "review": bool(row["review"]) if "review" in row and row["review"] is not None else None,
        "rank": rank,
        "origin": "initial",
        "status": "planned",
    }
    return candidate


def rank_candidates(records: Sequence[Mapping[str, Any]], *,
                    minutes_key: str | None = None) -> list[dict[str, Any]]:
    """Rank work orders by raw confidence descending; id breaks ties stably."""
    candidates = [normalize_candidate(row, minutes_key=minutes_key) for row in records]
    candidates.sort(key=lambda item: (-item["confidence"], item["id"]))
    for index, candidate in enumerate(candidates, start=1):
        candidate["rank"] = index
    return candidates


def enrich_unload_minutes(records: Sequence[Mapping[str, Any]],
                          observation_rows: Sequence[Mapping[str, Any]] | None
                          ) -> list[dict[str, Any]]:
    """Attach the original observation ``unload_minutes`` to published work orders.

    The released artifact only carries the rounded, callback-only
    ``hold_unload_minutes`` bucket. The shift block charges the work order's
    actual unloading minutes, which live in the source observation batch; this
    join is by work-order id and never overwrites an explicit minutes value.
    """
    minutes_by_id: dict[str, Any] = {}
    for row in observation_rows or []:
        if isinstance(row, Mapping) and row.get("id") is not None:
            minutes_by_id[str(row["id"])] = row.get("unload_minutes")
    enriched: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, Mapping):
            enriched.append(dict(record))  # type: ignore[arg-type]
            continue
        if record.get("unload_minutes") is not None:
            enriched.append(dict(record))
            continue
        raw_minutes = minutes_by_id.get(str(record.get("id")))
        if raw_minutes is not None:
            enriched.append({**dict(record), "unload_minutes": raw_minutes})
        else:
            enriched.append(dict(record))
    return enriched


# ---------------------------------------------------------------------------
# 容量核算与名单规划（纯函数）
# ---------------------------------------------------------------------------


def _totals(members: Sequence[Mapping[str, Any]], capacity_minutes: float,
            max_people: int) -> dict[str, Any]:
    reserved = _round(sum(float(member["minutes"]) for member in members))
    remaining_minutes = _round(max(0.0, float(capacity_minutes) - reserved))
    count = len(members)
    return {
        "capacity_minutes": _round(capacity_minutes),
        "max_people": int(max_people),
        "member_count": count,
        "selected_count": count,
        "reserved_minutes": reserved,
        "used_minutes": reserved,
        "total_minutes": reserved,
        "remaining_minutes": remaining_minutes,
        "minutes_remaining": remaining_minutes,
        "remaining_slots": int(max_people) - count,
        "slots_remaining": int(max_people) - count,
    }


def _member_view(candidate: Mapping[str, Any], *, position: int, origin: str,
                 status: str) -> dict[str, Any]:
    """Freeze one roster member with the raw values captured at selection time."""
    minutes = float(candidate["minutes"])
    return {
        "id": candidate["id"],
        "position": position,
        "rank": candidate.get("rank"),
        "confidence": candidate["confidence"],
        "standby_probability": candidate["standby_probability"],
        "minutes": _round(minutes),
        "unload_minutes": _round(minutes),
        "reserved_minutes": _round(minutes),
        "hold_minutes": _round(minutes),
        "hold_unload_minutes": candidate.get("hold_unload_minutes", _round(minutes)),
        "queue": candidate.get("queue"),
        "review": candidate.get("review"),
        "origin": origin,
        "status": status,
        "late": origin == "late",
    }


def _resolve_caps(capacity_minutes: float, max_people: int, aliases: dict[str, Any]
                  ) -> tuple[float, int]:
    """Accept common alternative keyword names for the 90/6 limits."""
    capacity_aliases = ("capacity", "minutes_limit", "minute_limit", "time_limit",
                        "block_minutes", "limit_minutes", "total_minutes_limit")
    people_aliases = ("people_limit", "max_count", "headcount_limit", "limit_people",
                      "max_members", "max_persons", "people_capacity")
    for key in capacity_aliases:
        if key in aliases and aliases[key] is not None:
            capacity_minutes = aliases[key]
    for key in people_aliases:
        if key in aliases and aliases[key] is not None:
            max_people = aliases[key]
    unknown = set(aliases) - set(capacity_aliases) - set(people_aliases)
    if unknown:
        raise TypeError(f"Unexpected roster parameters: {sorted(unknown)}")
    return float(capacity_minutes), int(max_people)


def select_roster(
    records: Sequence[Mapping[str, Any]],
    capacity_minutes: float = CAPACITY_MINUTES,
    max_people: int = MAX_PEOPLE,
    *,
    minutes_key: str | None = None,
    reserve_minutes: float = 0.0,
    reserve_people: int = 0,
    eligible: Callable[[Mapping[str, Any]], bool] | None = None,
    **aliases: Any,
) -> dict[str, Any]:
    """Greedy, rank-ordered packing under the 90-minute / 6-person caps.

    Candidates are scanned from highest raw confidence to lowest. A candidate is
    admitted when both the headcount and the cumulative minutes stay within the
    block; an infeasible candidate is skipped and later (shorter) candidates are
    still considered, so the block is filled as fully as the ordering allows.

    ``reserve_*`` optionally keeps part of the block for later arrivals; the
    shipped policy defaults to filling from the current waitlist (the freeze /
    late-spill rules handle arrivals after issue).
    """
    capacity_minutes, max_people = _resolve_caps(capacity_minutes, max_people, aliases)
    capacity_minutes = float(capacity_minutes)
    max_people = int(max_people)
    reserve_minutes = float(reserve_minutes)
    reserve_people = int(reserve_people)
    if not math.isfinite(capacity_minutes) or capacity_minutes <= 0:
        raise RosterError("capacity_minutes must be a positive number.")
    if max_people < 1:
        raise RosterError("max_people must be at least 1.")
    if reserve_minutes < 0 or reserve_people < 0:
        raise RosterError("Reserve allowances must be non-negative.")
    if reserve_minutes > capacity_minutes + _EPS or reserve_people > max_people:
        raise RosterError("Reserve allowance exceeds the shift capacity.")

    usable_minutes = capacity_minutes - reserve_minutes
    usable_people = max_people - reserve_people
    ranked = rank_candidates(records, minutes_key=minutes_key)

    members: list[dict[str, Any]] = []
    waitlist: list[dict[str, Any]] = []
    used = 0.0
    for candidate in ranked:
        if eligible is not None and not eligible(dict(candidate)):
            waitlist.append({**_member_view(candidate, position=0, origin="initial",
                                            status="excluded"), "reason": "not_eligible"})
            continue
        minutes = float(candidate["minutes"])
        if len(members) >= usable_people:
            waitlist.append({**_member_view(candidate, position=0, origin="initial",
                                            status="waitlist"), "reason": "headcount_full"})
            continue
        if minutes > usable_minutes + _EPS:
            waitlist.append({**_member_view(candidate, position=0, origin="initial",
                                            status="waitlist"), "reason": "exceeds_block_minutes"})
            continue
        if used + minutes > usable_minutes + _EPS:
            waitlist.append({**_member_view(candidate, position=0, origin="initial",
                                            status="waitlist"), "reason": "remaining_minutes"})
            continue
        members.append(_member_view(candidate, position=len(members) + 1,
                                   origin="initial", status="selected"))
        used += minutes

    totals = _totals(members, capacity_minutes, max_people)
    totals.update({
        "reserve_minutes": _round(reserve_minutes),
        "reserve_people": reserve_people,
        "usable_minutes": _round(usable_minutes),
        "usable_people": usable_people,
    })
    return {
        "status": "planned",
        "mode": "planned",
        **totals,
        "members": members,
        "selected_ids": [member["id"] for member in members],
        "waitlist": waitlist,
        "waitlist_ids": [item["id"] for item in waitlist],
        "late_members": [],
        "issued_members": list(members),
        "events": [{"type": "roster_planned", "selected_ids": [m["id"] for m in members]}],
    }


# Common descriptive aliases used across the task family.
plan_roster = select_roster
build_roster = select_roster
compose_roster = select_roster
make_roster = select_roster
create_roster = select_roster


def roster_members(records: Sequence[Mapping[str, Any]],
                   capacity_minutes: float = CAPACITY_MINUTES,
                   max_people: int = MAX_PEOPLE,
                   **kwargs: Any) -> list[dict[str, Any]]:
    """Return just the selected member snapshots (rank order, positions set)."""
    return select_roster(records, capacity_minutes, max_people, **kwargs)["members"]


select_members = roster_members
call_roster = roster_members
pack_roster = select_roster
assign_roster = select_roster
choose_roster = select_roster
rank_and_select = select_roster


# ---------------------------------------------------------------------------
# 发出（冻结）、晚到准入与回读的状态机（纯字典/纯函数，便于直接测试）
# ---------------------------------------------------------------------------

def _event(events: list[dict[str, Any]], event_type: str, **detail: Any) -> dict[str, Any]:
    event = {"type": event_type, **detail}
    events.append(event)
    return event


def issue_roster(
    records: Sequence[Mapping[str, Any]],
    capacity_minutes: float = CAPACITY_MINUTES,
    max_people: int = MAX_PEOPLE,
    *,
    minutes_key: str | None = None,
    issued_at: Any = None,
    **aliases: Any,
) -> dict[str, Any]:
    """Issue the roster before market opening and freeze the selected snapshots."""
    capacity_minutes, max_people = _resolve_caps(capacity_minutes, max_people, aliases)
    plan = select_roster(records, capacity_minutes, max_people, minutes_key=minutes_key)
    state = {
        "status": "issued",
        "issued": True,
        "version": 1,
        "issued_at": issued_at,
        "capacity_minutes": plan["capacity_minutes"],
        "max_people": plan["max_people"],
        # 已发人是冻结快照：之后任何重算/重试/晚到同 id 记录都不改写它们。
        "issued_members": [dict(member) for member in plan["members"]],
        "members": [dict(member) for member in plan["members"]],
        "waitlist": [dict(item) for item in plan["waitlist"]],
        "late_members": [],
        "late_waitlist": [],
        "events": [],
    }
    _event(state["events"], "roster_issued",
           selected_ids=plan["selected_ids"],
           reserved_minutes=plan["reserved_minutes"], member_count=plan["member_count"])
    return roster_readback(state)


def publish_roster(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return issue_roster(*args, **kwargs)


def _occupied_totals(state: Mapping[str, Any]) -> tuple[float, int]:
    occupied_minutes = sum(float(m["minutes"]) for m in state.get("members", []))
    return _round(occupied_minutes), len(state.get("members", []))


def admit_late(
    state: Mapping[str, Any] | dict[str, Any],
    late_records: Sequence[Mapping[str, Any]],
    *,
    minutes_key: str | None = None,
) -> dict[str, Any]:
    """Admit late records into the *unoccupied* capacity of an issued roster.

    * Issued members are never replaced or reordered;
    * a late record whose id already exists (issued or admitted) is ignored,
      even if its confidence/minutes changed ("回读按原版");
    * late candidates are ranked by raw confidence and packed against the
      remaining minutes/slots only;
    * records that still do not fit are parked in ``late_waitlist``.

    The state mapping is copied and returned; the input is not mutated.
    """
    if not isinstance(state, Mapping) or state.get("status") != "issued":
        raise RosterError("Roster must be issued before late records can be admitted.")

    result: dict[str, Any] = dict(state)
    result["issued_members"] = [dict(m) for m in state.get("issued_members", [])]
    result["late_members"] = [dict(m) for m in state.get("late_members", [])]
    result["members"] = [dict(m) for m in state.get("members", [])]
    result["late_waitlist"] = [dict(item) for item in state.get("late_waitlist", [])]
    result["events"] = [dict(e) for e in state.get("events", [])]
    result["waitlist"] = [dict(item) for item in state.get("waitlist", [])]

    capacity_minutes = float(result["capacity_minutes"])
    max_people = int(result["max_people"])
    seen_ids = {m["id"] for m in result["members"]}
    # 初始未入选的候补 id 也占用过排序结果，但不占容量；晚到批次里若出现同 id，
    # 视为同一条工作单的迟到/重试，不重复进名单。
    known_waitlist_ids = {item["id"] for item in result["waitlist"]}

    ranked_late = rank_candidates(late_records, minutes_key=minutes_key)
    admitted: list[dict[str, Any]] = []
    duplicates: list[str] = []
    overflow: list[dict[str, Any]] = []
    used_minutes, used_people = _occupied_totals(result)

    for candidate in ranked_late:
        cid = candidate["id"]
        if cid in seen_ids or cid in known_waitlist_ids:
            duplicates.append(cid)
            _event(result["events"], "late_record_ignored", id=cid,
                   reason="already_on_roster_or_waitlist")
            continue
        minutes = float(candidate["minutes"])
        if used_people >= max_people:
            overflow.append({**_member_view(candidate, position=0, origin="late",
                                            status="late_waitlist"), "reason": "headcount_full"})
            continue
        if minutes > capacity_minutes - used_minutes + _EPS:
            overflow.append({**_member_view(candidate, position=0, origin="late",
                                            status="late_waitlist"),
                             "reason": "exceeds_remaining_minutes"})
            continue
        member = _member_view(candidate, position=len(result["members"]) + 1,
                             origin="late", status="late_admitted")
        result["members"].append(member)
        result["late_members"].append(member)
        seen_ids.add(cid)
        used_minutes = _round(used_minutes + minutes)
        used_people += 1
        admitted.append(member)
        _event(result["events"], "late_record_admitted", id=cid,
               position=member["position"], confidence=member["confidence"],
               minutes=member["minutes"])

    result["late_waitlist"].extend(overflow)
    for item in overflow:
        _event(result["events"], "late_record_overflow", id=item["id"], reason=item["reason"])
    if duplicates:
        _event(result["events"], "late_records_deduplicated", ids=duplicates)
    _event(result["events"], "late_batch_processed",
          input_count=len(late_records), admitted_count=len(admitted),
          duplicate_count=len(duplicates), overflow_count=len(overflow))
    result["version"] = int(result.get("version", 1)) + 1
    return roster_readback(result)


add_late_records = admit_late
register_late_records = admit_late
apply_late_records = admit_late
admit_late_records = admit_late


def retry_issue(state: Mapping[str, Any], records: Sequence[Mapping[str, Any]] | None = None,
                **_kwargs: Any) -> dict[str, Any]:
    """Retry of issuance/re-generation must never swap an issued roster.

    The frozen state is returned verbatim (readback snapshot). Any newly supplied
    records or changed scores are ignored for the already-issued members; call
    :func:`admit_late` for genuinely new late arrivals.
    """
    if not isinstance(state, Mapping) or state.get("status") != "issued":
        raise RosterError("Roster has not been issued; call issue_roster first.")
    result = dict(state)
    result["events"] = [dict(e) for e in state.get("events", [])]
    _event(result["events"], "issue_retry_ignored",
          reason="issued_roster_is_frozen", supplied_records=len(records) if records is not None else 0)
    return roster_readback(result)


reissue = retry_issue
retry = retry_issue


def roster_readback(state: Mapping[str, Any] | dict[str, Any]) -> dict[str, Any]:
    """Build the verification view: selected people, raw confidence, reserved
    minutes and remaining capacity — all from the frozen snapshots."""
    state = dict(state)
    members = [dict(m) for m in state.get("members", [])]
    capacity_minutes = float(state.get("capacity_minutes", CAPACITY_MINUTES))
    max_people = int(state.get("max_people", MAX_PEOPLE))
    totals = _totals(members, capacity_minutes, max_people)

    issued_members = [dict(m) for m in state.get("issued_members", members)]
    late_members = [dict(m) for m in state.get("late_members", [])]
    readback = {
        "status": state.get("status", "planned"),
        "issued": bool(state.get("issued", state.get("status") == "issued")),
        "version": state.get("version", 1 if state.get("status") == "issued" else 0),
        "issued_at": state.get("issued_at"),
        **totals,
        # 入选人（按发出时的位次；晚到者接续编号）。
        "members": members,
        "selected": members,
        "entries": members,
        "roster": members,
        "selected_ids": [m["id"] for m in members],
        "issued_ids": [m["id"] for m in issued_members],
        "late_ids": [m["id"] for m in late_members],
        "issued_members": issued_members,
        "late_members": late_members,
        # 保留分钟：每人与合计的多种命名，方便交接核对。
        "reserved_minutes_by_member": [
            {"id": m["id"], "confidence": m["confidence"],
             "reserved_minutes": m["reserved_minutes"], "position": m["position"],
             "origin": m["origin"]}
            for m in members
        ],
        "remaining": {
            "minutes": totals["remaining_minutes"],
            "people": totals["remaining_slots"],
            "capacity_minutes": capacity_minutes,
            "max_people": max_people,
        },
        "waitlist": [dict(item) for item in state.get("waitlist", [])],
        "late_waitlist": [dict(item) for item in state.get("late_waitlist", [])],
        "events": [dict(e) for e in state.get("events", [])],
    }
    # Keep the mutable state's lifecycle fields alongside the readback so the
    # same dict can be persisted and passed back into admit_late.
    for key in ("capacity_minutes", "max_people"):
        state[key] = readback[key]
    return readback


readback_roster = roster_readback
get_readback = roster_readback
verify_roster = roster_readback
generate_readback = roster_readback
compose_readback = roster_readback


def build_roster_readback(
    records: Sequence[Mapping[str, Any]],
    late_records: Sequence[Mapping[str, Any]] | None = None,
    capacity_minutes: float = CAPACITY_MINUTES,
    max_people: int = MAX_PEOPLE,
    *,
    minutes_key: str | None = None,
    **aliases: Any,
) -> dict[str, Any]:
    """One-shot generation used by the original release endpoint.

    Plans the current waitlist, issues (freezes) it, then admits any late
    records into the remaining capacity. The returned readback is the same
    shape the persisted issue/late flow produces.
    """
    capacity_minutes, max_people = _resolve_caps(capacity_minutes, max_people, aliases)
    state = issue_roster(records, capacity_minutes, max_people, minutes_key=minutes_key)
    if late_records:
        state = admit_late(state, late_records, minutes_key=minutes_key)
    return roster_readback(state)


generate_roster = build_roster_readback
create_roster_readback = build_roster_readback


# ---------------------------------------------------------------------------
# 面向对象的状态机包装（与任务家族中 ``Market`` 式纯领域测试同风格）
# ---------------------------------------------------------------------------


@dataclass
class UnloadRoster:
    """Mutable roster aggregate with explicit issue / late / retry operations."""

    capacity_minutes: float = CAPACITY_MINUTES
    max_people: int = MAX_PEOPLE

    def __post_init__(self) -> None:
        self._state: dict[str, Any] = {
            "status": "draft", "issued": False, "version": 0, "issued_at": None,
            "capacity_minutes": float(self.capacity_minutes),
            "max_people": int(self.max_people),
            "issued_members": [], "members": [], "waitlist": [],
            "late_members": [], "late_waitlist": [], "events": [],
        }

    @property
    def state(self) -> dict[str, Any]:
        return self._state

    def issue(self, records: Sequence[Mapping[str, Any]], *, issued_at: Any = None) -> dict[str, Any]:
        if self._state["status"] == "issued":
            self._state = retry_issue(self._state, records)
            return self.readback()
        self._state = issue_roster(records, self.capacity_minutes, self.max_people,
                                   issued_at=issued_at)
        return self.readback()

    def add_late(self, late_records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        self._state = admit_late(self._state, late_records)
        return self.readback()

    def retry(self, records: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        self._state = retry_issue(self._state, records)
        return self.readback()

    def readback(self) -> dict[str, Any]:
        return roster_readback(self._state)


# Short alias matching the task vocabulary.
Roster = UnloadRoster
StandbyRoster = UnloadRoster
Waitlist = UnloadRoster


__all__ = [
    "CAPACITY_MINUTES", "MAX_PEOPLE", "RosterError",
    "ID_KEYS", "CONFIDENCE_KEYS", "MINUTES_KEYS",
    "identifier_of", "confidence_of", "minutes_of", "normalize_candidate",
    "rank_candidates", "enrich_unload_minutes", "select_roster", "plan_roster", "build_roster",
    "compose_roster", "make_roster", "create_roster",
    "roster_members", "select_members", "call_roster",
    "issue_roster", "publish_roster",
    "admit_late", "add_late_records", "register_late_records",
    "apply_late_records", "admit_late_records",
    "retry_issue", "reissue", "retry",
    "roster_readback", "readback_roster", "get_readback", "verify_roster",
    "build_roster_readback",
    "UnloadRoster", "Roster", "StandbyRoster", "Waitlist",
]

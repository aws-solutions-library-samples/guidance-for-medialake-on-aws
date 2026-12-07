"""Failure injection for the live-hour pipeline's validation.

The fault suite proves that the live-hour pipeline converges after the failures it is designed
to survive. Most of them cannot be caused from outside on a real source at the moment
they matter (a Lambda dying between two writes, one completion event lost), so the steps
that own those moments read a ``faultInjection`` setting. It is off unless it names an
hour or a source: every entry carries the derived hour asset's id (``hourAssetId``) or,
for a point that must fire on an hour not yet created, its live source's
(``sourceAssetId``: every hour of that source), so the rest of the deployment runs as
usual. ``fail_action`` takes ``hourAssetId`` only, because the apply step knows no source.

The setting is a list (or its JSON text, or one entry) of
``{"point": ..., "hourAssetId": ... | "sourceAssetId": ..., "times": N}``. The same list is wired into every
step that hosts a point; each step acts on its own points and checks the others' names,
so a misspelt point fails the run instead of testing nothing.

=====================  =========================  ============================================
Point                  Step                       Effect
=====================  =========================  ============================================
drop_hour_complete     classify                   the hour's completion event is dropped (skip,
                                                  nothing written), as if it were lost; the
                                                  sweep's re-drive is not dropped
kill_after_index       classify                   the run dies after the open-hours index write
                                                  and before the ``hour`` create
fail_finalize          prepare                    every finalize run of the hour fails, until
                                                  the forced close (``finalize_failed``)
kill_after_readings    decide                     the run dies after the ``readings`` write and
                                                  before the ``hour`` commit
kill_after_decide      decide                     the run dies after the ``hour`` commit and
                                                  before the actions are applied and acked
fail_action            apply (materialize)        the hour's actions of ``kinds`` (or with ids
                                                  in ``actionIds``) are refused with a 400
=====================  =========================  ============================================

A *kill* is a :class:`~node_middleware.NodePermanentError` raised at the point, so the
whole run fails without a step retry, the harshest form of a crash: recovery is left to
the next run. Kills fire ``times`` times per hour (default 1, at most 10), counted in the
pipeline-scope ``faults`` document of the hour's group before the error is raised, so the
next run gets through. ``drop_hour_complete``, ``fail_finalize`` and ``fail_action`` act
every time they match; they need no count.
"""

from __future__ import annotations

import json
from typing import Any

from medialake_node_core.state import NO_CHANGE
from node_middleware import NodePermanentError

__all__ = [
    "FAULTS_SLOT",
    "KILL_POINTS",
    "POINTS",
    "InjectedFault",
    "fire_kill",
    "matching",
    "parse",
]

#: The slot of the per-hour count of kills already fired.
FAULTS_SLOT = "faults"
#: Every point, by the step that hosts it.
POINTS: dict[str, str] = {
    "drop_hour_complete": "classify",
    "kill_after_index": "classify",
    "fail_finalize": "prepare",
    "kill_after_readings": "decide",
    "kill_after_decide": "decide",
    "fail_action": "apply",
}
KILL_POINTS = frozenset(p for p in POINTS if p.startswith("kill_"))
MAX_TIMES = 10


class InjectedFault(NodePermanentError):
    """The failure a ``faultInjection`` entry asked for (never a defect)."""


def _entries(raw: Any) -> list[Any]:
    if raw is None or raw == "" or raw == [] or raw == {}:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text or "{{" in text or "${" in text:
            # An unset variable or reference is "off", never a malformed fault.
            return []
        try:
            raw = json.loads(text)
        except ValueError as exc:
            raise NodePermanentError(f"faultInjection is not JSON: {exc}") from None
    if isinstance(raw, dict):
        raw = raw.get("faults") if isinstance(raw.get("faults"), list) else [raw]
    if not isinstance(raw, list):
        raise NodePermanentError("faultInjection must be a list of {point, hourAssetId}")
    return raw


def parse(raw: Any) -> list[dict[str, Any]]:
    """The validated entries of a ``faultInjection`` setting (``[]`` when off)."""
    faults: list[dict[str, Any]] = []
    for index, entry in enumerate(_entries(raw)):
        if not isinstance(entry, dict):
            raise NodePermanentError(f"faultInjection[{index}] must be an object")
        point = str(entry.get("point") or "").strip()
        if point not in POINTS:
            raise NodePermanentError(
                f"faultInjection[{index}].point must be one of {sorted(POINTS)}; got {point!r}"
            )
        hour_asset_id = str(entry.get("hourAssetId") or "").strip()
        source_asset_id = str(entry.get("sourceAssetId") or "").strip()
        if not hour_asset_id and not source_asset_id:
            raise NodePermanentError(
                f"faultInjection[{index}] needs hourAssetId or sourceAssetId: a fault always "
                "names the hour, or the source's hours, it disturbs"
            )
        if point == "fail_action" and not hour_asset_id:
            raise NodePermanentError(f"faultInjection[{index}] fail_action needs hourAssetId")
        times = entry.get("times", 1)
        if isinstance(times, bool) or not isinstance(times, int) or not 1 <= times <= MAX_TIMES:
            raise NodePermanentError(
                f"faultInjection[{index}].times must be an integer from 1 to {MAX_TIMES}"
            )
        kinds = entry.get("kinds") or []
        action_ids = entry.get("actionIds") or []
        if not isinstance(kinds, list) or not isinstance(action_ids, list):
            raise NodePermanentError(f"faultInjection[{index}] kinds and actionIds are lists")
        if point == "fail_action" and not kinds and not action_ids:
            raise NodePermanentError(
                f"faultInjection[{index}] fail_action needs kinds or actionIds"
            )
        faults.append(
            {
                "point": point,
                "hourAssetId": hour_asset_id,
                "sourceAssetId": source_asset_id,
                "times": times,
                "kinds": [str(k) for k in kinds],
                "actionIds": [str(a) for a in action_ids],
            }
        )
    return faults


def matching(
    faults: list[dict[str, Any]], point: str, hour_asset_id: str, source_asset_id: str = ""
) -> dict[str, Any] | None:
    """The first entry for ``point`` on this hour or its source, or ``None``."""
    for fault in faults:
        if fault["point"] != point:
            continue
        if hour_asset_id and fault["hourAssetId"] == hour_asset_id:
            return fault
        if source_asset_id and fault["sourceAssetId"] == source_asset_id:
            return fault
    return None


def fire_kill(
    ctx: Any,
    faults: list[dict[str, Any]],
    point: str,
    hour_asset_id: str,
    log: Any,
    source_asset_id: str = "",
):
    """Raise :class:`InjectedFault` at ``point`` while the hour has kills of it left.

    The count is committed before the raise (``update`` of the hour group's ``faults``
    document), so a run that dies here leaves the next run free to pass.
    """
    fault = matching(faults, point, hour_asset_id, source_asset_id)
    if fault is None or not hour_asset_id:
        return
    fired: dict[str, bool] = {}

    def count(current: dict[str, Any] | None) -> Any:
        doc = dict(current or {})
        done = dict(doc.get("fired") or {})
        if int(done.get(point) or 0) >= fault["times"]:
            fired["now"] = False
            return NO_CHANGE
        done[point] = int(done.get(point) or 0) + 1
        fired["now"] = True
        return {"schema": "live-hour-faults/1", **doc, "fired": done}

    ctx.state.pipeline(group=hour_asset_id).update(FAULTS_SLOT, count)
    if not fired.get("now"):
        return
    log.warning(
        "LiveHourFaultInjected",
        extra={"point": point, "hour_asset_id": hour_asset_id, "times": fault["times"]},
    )
    raise InjectedFault(
        f"injected fault {point} on hour {hour_asset_id} (faultInjection); the next run recovers"
    )

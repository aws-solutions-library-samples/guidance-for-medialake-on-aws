"""Resolve platform references — assets and asset segments — into what a surface renders.

A reference (``shared_utilities.refs``) is an identity: an asset, or an
asset plus an extent. Every container surface (bin, collection, review, pipeline node)
holds lists of them and needs the same thing on render: a display projection per ref, and
optionally the metadata that *describes* the referenced place, in one call with misses
typed rather than thrown.

The overlay is namespace-agnostic. For a time extent the resolver reads the asset's alias
map once and, per production lane (or only the lanes the caller names), the rows whose
extents overlap the requested one — from one block or many, without the caller knowing
which lanes exist. That is the concrete meaning of "a segment carries its metadata to
another domain".

**Why the read is bounded, and how.** Lanes are stored chunk-keyed
(``infra.lane_repository``): a range read touches the chunks the extent meets plus, for
rows that start earlier and reach in, as many chunks before it as the lane's recorded
``max_span_ms`` needs. ``read_range`` already applies the half-open overlap test, so the
resolver neither scans a lane nor guesses how far back a row can start. Lane rows are
in absolute milliseconds (``origin_ns`` + relative); the extent and the projected rows
are relative to the asset's time 0, as ``GET /assets/{id}/segments`` answers.

Pure domain: dicts in, dicts out. The repository is an injected protocol so the module is
unit-testable without DynamoDB.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

from domain.lifecycle import LifecycleState, state_of
from domain.source_location import in_trash

from shared_utilities.refs import (
    AssetRef,
    AssetSegmentRef,
    EntityRef,
    PageRangeExtent,
    RegionExtent,
    TimePointExtent,
    TimeRangeExtent,
    rational_to_microseconds,
    time_range_microseconds,
)

__all__ = [
    "DEFAULT_MAX_LANES_PER_REF",
    "DEFAULT_MAX_ROWS_PER_LANE",
    "Include",
    "LaneReader",
    "OverlayLane",
    "RefResolution",
    "SegmentRepository",
    "extent_window_ms",
    "resolve_ref",
]

Include = Literal["display", "assetMetadata", "segmentMetadata"]

#: Lanes read per asset-segment ref when the caller does not name any. Bounds the
#: fan-out of an unfiltered overlay; deploy config may override.
DEFAULT_MAX_LANES_PER_REF = 25
#: Rows returned per lane before ``truncated`` is set.
DEFAULT_MAX_ROWS_PER_LANE = 500


class SegmentRepository(Protocol):
    """The slice of ``AssetRepository`` this module reads."""

    def find_meta_core(self, tenant_id: str, asset_id: str) -> dict | None: ...

    def get_asset_tree(self, tenant_id: str, asset_id: str) -> list[dict]: ...


class LaneReader(Protocol):
    """The slice of ``infra.lane_repository.LaneRepository`` the overlay reads."""

    def list_lane_states(self, tenant_id: str, asset_id: str) -> list[dict]: ...

    def list_pending(
        self, tenant_id: str, asset_id: str, namespace: str, *, limit: int = 50
    ) -> tuple[list[dict], str | None]: ...

    def read_range(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        start_ms: int,
        end_ms: int,
        *,
        version: int | None = None,
    ) -> Any: ...

    def read_range_with_pending(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        start_ms: int,
        end_ms: int,
        *,
        pending: int,
    ) -> Any: ...


@dataclass(frozen=True)
class OverlayLane:
    namespace: str
    version: int
    rows: list[dict]
    truncated: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "namespace": self.namespace,
            "version": self.version,
            "rows": self.rows,
            "truncated": self.truncated,
        }


@dataclass(frozen=True)
class RefResolution:
    decision: Literal["resolved", "no_match", "denied", "unsupported"]
    reason: str | None = None
    asset: dict[str, Any] | None = None
    asset_metadata: list[dict[str, Any]] | None = None
    segment_metadata: list[OverlayLane] | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"decision": self.decision}
        result = _RESULTS.get(self.decision)
        if result:
            out["result"] = result
        if self.reason:
            out["error"] = {"code": _FAILURE_CODES[self.decision], "reason": self.reason}
        if self.asset is not None:
            out["asset"] = self.asset
        if self.asset_metadata is not None:
            out["assetMetadata"] = self.asset_metadata
        if self.segment_metadata is not None:
            out["segmentMetadata"] = [lane.as_dict() for lane in self.segment_metadata]
        return out


#: decision -> the per-ref ``result`` a hydrating caller keys off. ``unsupported`` has none:
#: the ref is not an asset ref at all, so "found" and "not found" would both be untrue.
_RESULTS = {
    "resolved": "found",
    "no_match": "not_found",
    "denied": "no_access",
}

_FAILURE_CODES = {
    "no_match": "ASSET_NOT_FOUND",
    "denied": "FORBIDDEN",
    "unsupported": "REF_KIND_UNSUPPORTED",
}


def extent_window_ms(
    extent: TimeRangeExtent | TimePointExtent | PageRangeExtent | RegionExtent,
) -> tuple[int, int | None] | None:
    """``(start_ms, end_ms | None)`` of the time an extent occupies, or ``None`` for an
    extent with no time at all (a page range; a region on a still)."""
    if isinstance(extent, TimeRangeExtent):
        start_us, end_us = time_range_microseconds(extent.time_range)
        return _us_to_ms(start_us), _us_to_ms_ceil(end_us)
    if isinstance(extent, TimePointExtent):
        return _us_to_ms(rational_to_microseconds(extent.time)), None
    if isinstance(extent, RegionExtent) and extent.frame_time is not None:
        return _us_to_ms(rational_to_microseconds(extent.frame_time)), None
    return None


def _us_to_ms(microseconds: int) -> int:
    # Row projections are whole milliseconds (``range_to_ms``); the key is in
    # microseconds. Floor, so an extent starting at 1200.4 ms still sees a row that
    # starts at 1200 ms.
    return microseconds // 1000


def _us_to_ms_ceil(microseconds: int) -> int:
    # The upper bound widens in the other direction: an extent ending at 1200.4 ms
    # still overlaps a millisecond-grain row that starts at 1200 ms.
    return -(-microseconds // 1000)


def _display(core: dict, rows: list[dict], kind: str) -> dict[str, Any]:
    from domain.segment_service import resolve_asset_duration_seconds
    from domain.summary_media import proxy_path_from_rows, thumbnail_path_from_rows

    out: dict[str, Any] = {
        "id": core.get("asset_id"),
        "kind": kind,
        "title": core.get("title") or core.get("name") or core.get("asset_id"),
        "type": core.get("asset_type") or core.get("type"),
        "status": core.get("status"),
        "trashed": in_trash(core),
    }
    thumb = thumbnail_path_from_rows(rows)
    if thumb:
        out["thumbnailPath"] = thumb
    proxy = proxy_path_from_rows(rows)
    if proxy:
        out["proxyPath"] = proxy
    duration = resolve_asset_duration_seconds(core, rows)
    if duration is not None:
        out["durationSeconds"] = duration
    return out


def _asset_metadata(core: dict, namespaces: set[str] | None) -> list[dict[str, Any]]:
    mirror: dict = core.get("metadata") or {}
    out = []
    for ns in sorted(mirror):
        if namespaces is not None and ns not in namespaces:
            continue
        out.append({"namespace": ns, "fields": mirror[ns]})
    return out


def _origin_ms(origin_ns: Any) -> int:
    return 0 if origin_ns is None else int(origin_ns) // 1_000_000


def _project(row: dict, origin: int, *, start_ms: int, end_ms: int | None) -> dict[str, Any]:
    """The public row projection (relative times), plus its coverage of the extent."""
    payload = row.get("payload") or {}
    r_start = int(row.get("start_ms") or 0) - origin
    r_end = int(row.get("end_ms") or 0) - origin
    within = end_ms is None or (r_start >= start_ms and r_end <= end_ms)
    return {
        "id": row.get("segment_id"),
        "timeRange": payload.get("timerange"),
        "startMs": r_start,
        "endMs": r_end,
        "payload": payload,
        "createdBy": row.get("created_by"),
        "createdByType": row.get("created_by_type"),
        "createdByRunId": row.get("run_id"),
        "version": int(row["ver"]) if row.get("ver") is not None else None,
        "coverage": "within" if within else "partial",
    }


def _overlay(
    lanes_repo: LaneReader,
    *,
    tenant_id: str,
    asset_id: str,
    extent: TimeRangeExtent | TimePointExtent | PageRangeExtent | RegionExtent,
    namespaces: set[str] | None,
    alias: str,
    versions: dict[str, int] | None,
    max_lanes: int,
    max_rows: int,
) -> list[OverlayLane]:
    window = extent_window_ms(extent)
    if window is None:
        return []  # nothing time-bound to overlay (page range; region on a still)
    start_ms, end_ms = window
    # A time point is the row that contains it: a 1 ms read, then containment.
    read_end = start_ms + 1 if end_ms is None else end_ms

    states = {
        str(s.get("namespace")): s
        for s in lanes_repo.list_lane_states(tenant_id, asset_id) or []
        if s.get("namespace") and not s.get("purged_at")
    }
    selected = [ns for ns in versions if ns in states] if versions else list(states)
    if namespaces is not None:
        selected = [ns for ns in selected if ns in namespaces]

    out: list[OverlayLane] = []
    for namespace in sorted(selected)[:max_lanes]:
        state = states[namespace]
        origin = _origin_ms(state.get("origin_ns"))
        lo, hi = origin + start_ms, origin + read_end
        if versions:
            version = int(versions[namespace])
            read = lanes_repo.read_range(tenant_id, asset_id, namespace, lo, hi, version=version)
        elif alias == "candidate":
            newest, _ = lanes_repo.list_pending(tenant_id, asset_id, namespace, limit=1)
            if not newest:
                continue  # no candidate on this lane
            version = int(newest[0]["version"])
            read = lanes_repo.read_range_with_pending(
                tenant_id, asset_id, namespace, lo, hi, pending=version
            )
        else:
            if not int(state.get("production_count") or 0):
                continue  # nothing in production on this lane
            version = int(state.get("latest") or 0)
            read = lanes_repo.read_range(tenant_id, asset_id, namespace, lo, hi)
        rows = list(read.rows)
        if end_ms is None:
            rows = [
                r
                for r in rows
                if int(r["start_ms"]) <= lo < int(r["end_ms"])
                or int(r["start_ms"]) == int(r["end_ms"]) == lo
            ]
        projected = [_project(r, origin, start_ms=start_ms, end_ms=end_ms) for r in rows]
        out.append(OverlayLane(namespace, version, projected[:max_rows], len(projected) > max_rows))
    return out


def resolve_ref(
    repo: SegmentRepository,
    ref: AssetRef | AssetSegmentRef | EntityRef,
    *,
    tenant_id: str,
    lanes: LaneReader | None = None,
    include: set[Include],
    namespaces: set[str] | None = None,
    alias: str = "production",
    versions: dict[str, int] | None = None,
    max_lanes: int = DEFAULT_MAX_LANES_PER_REF,
    max_rows: int = DEFAULT_MAX_ROWS_PER_LANE,
    can_read: bool = True,
) -> RefResolution:
    """Resolve one reference. Never raises for a bad ref; the decision says what happened.

    ``can_read`` is the caller's ``assets:read``. Without it nothing is looked up, so a
    caller who may not read assets cannot tell a missing asset from an existing one. A
    purging asset is reported as not found, as the entity activity feed does.
    """
    if isinstance(ref, EntityRef):
        return RefResolution(
            "unsupported",
            "entity refs resolve through the Entities service, not the Assets service",
        )
    if not can_read:
        return RefResolution("denied", f"no access to asset {ref.asset_id}")
    core = repo.find_meta_core(tenant_id, ref.asset_id)
    if core is None or state_of(core) is LifecycleState.PURGING:
        return RefResolution("no_match", f"asset {ref.asset_id} not found")

    rows = repo.get_asset_tree(tenant_id, ref.asset_id) if "display" in include else []
    asset = _display(core, rows, ref.kind) if "display" in include else None
    asset_metadata = _asset_metadata(core, namespaces) if "assetMetadata" in include else None
    segment_metadata = None
    if "segmentMetadata" in include and isinstance(ref, AssetSegmentRef):
        if lanes is None:
            raise ValueError("segmentMetadata needs a lane reader")
        segment_metadata = _overlay(
            lanes,
            tenant_id=tenant_id,
            asset_id=ref.asset_id,
            extent=ref.extent,
            namespaces=namespaces,
            alias=alias,
            versions=versions,
            max_lanes=max_lanes,
            max_rows=max_rows,
        )
    return RefResolution(
        "resolved", asset=asset, asset_metadata=asset_metadata, segment_metadata=segment_metadata
    )

"""1.0.0 test doubles: snapshot-shaped fake stores with segments, a recording publisher
that checks every event against the contract's schemas, and seeded state rows."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from shared_utilities.tams import TamsSegment, TamsTimeRange, TamsTimestamp
from shared_utilities.tams import rendition_fixtures as rf

from tests._store import PK

NANOS = 1_000_000_000
#: The live root's media starts here on the fixtures' timeline (seconds).
T0 = rf._T0
SEGMENT_SECONDS = 7

#: Copies of the contract's TAMS event schemas (and the shared defs they reference),
#: kept beside the tests because a connector package is built and tested on its own; the
#: contracts suite fails if a copy differs from its original.
EVENTS_DIR = Path(__file__).resolve().parent / "contract" / "events"
_SCHEMAS = {
    path.name: json.loads(path.read_text()) for path in sorted(EVENTS_DIR.glob("*.schema.json"))
}
_REGISTRY = Registry().with_resources(
    (schema["$id"], Resource.from_contents(schema, default_specification=DRAFT202012))
    for schema in _SCHEMAS.values()
)
SCHEMA_OF = {
    schema["title"]: schema
    for name, schema in _SCHEMAS.items()
    if name not in ("common.defs.schema.json", "tams-event-envelope.schema.json")
}


def validate(detail_type: str, detail: dict[str, Any]) -> None:
    """Raise unless ``detail`` is a valid ``detail_type`` event of the contract."""
    Draft202012Validator(
        SCHEMA_OF[detail_type], registry=_REGISTRY, format_checker=FormatChecker()
    ).validate({"detail-type": detail_type, "source": "media-lake.connectors", "detail": detail})


class Publisher:
    """``publish_ordered_events`` as EventBridge would see it: each event's ``detail``,
    validated against its schema, recorded; ``fail`` refuses entries (by detail type, or
    every one when ``True``)."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.refused: list[dict[str, Any]] = []
        self.fail: bool | set[str] = False

    def __call__(self, entries: list[Any]) -> list[str | None]:
        out: list[str | None] = []
        for entry in entries:
            event = replace(
                entry.event,
                event_group_id=entry.event_group_id,
                deduplication_id=entry.deduplication_id,
            )
            detail = asdict(event)
            detail_type = detail.pop("detail_type")
            assert detail.pop("source") == "media-lake.connectors"
            detail["event_id"] = f"e-{len(self.events) + len(self.refused) + 1}"
            detail["timestamp"] = "2026-11-10T18:00:00Z"
            validate(detail_type, detail)
            record = {"detail_type": detail_type, **detail}
            refuse = self.fail is True or (isinstance(self.fail, set) and detail_type in self.fail)
            if refuse:
                self.refused.append(record)
                out.append(None)
            else:
                self.events.append(record)
                out.append(detail["event_id"])
        return out

    def of(self, detail_type: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["detail_type"] == detail_type]

    def types(self) -> list[str]:
        return [e["detail_type"] for e in self.events]


def segment(flow_id: str, index: int, *, seconds: int = SEGMENT_SECONDS) -> TamsSegment:
    start = (T0 + index * seconds) * NANOS
    object_id = f"{flow_id[:8]}-{index:05d}"
    return TamsSegment(
        flow_id=flow_id,
        object_id=object_id,
        timerange=TamsTimeRange(
            start=TamsTimestamp(start), end=TamsTimestamp(start + seconds * NANOS)
        ),
        media_url=f"https://store-bucket.s3.example.test/media/{object_id}",
        ts_offset=TamsTimestamp.parse("0:0"),
    )


def ns(index: int, seconds: int = SEGMENT_SECONDS) -> int:
    """The end of segment ``index - 1`` (the start of ``index``)."""
    return (T0 + index * seconds) * NANOS


def timerange(index: int) -> str:
    """The TAMS timerange of segment ``index``."""
    start = T0 + index * SEGMENT_SECONDS
    return f"[{start}:0_{start + SEGMENT_SECONDS}:0)"


def muxed(count: int = 10, *, first: int = 0) -> tuple[Any, str]:
    """The reference store's muxed shape, its live root holding ``first..count-1``."""
    store, source = rf.user_muxed()
    for index in range(first, count):
        store.put_segment(segment(rf.LIVE_ROOT, index))
    return store, source


def split(video: int = 10, audio: int = 10) -> tuple[Any, str]:
    """A split collector (no segments) over one video and two audio flows."""
    store, source = rf.split_two_languages()
    for index in range(video):
        store.put_segment(segment(rf.SPLIT_V, index))
    for index in range(audio):
        store.put_segment(segment(rf.SPLIT_EN, index))
        store.put_segment(segment(rf.SPLIT_FR, index))
    return store, source


def watch(table: Any, ref: str, *, label: str | None = "Example News", status="watching") -> None:
    table.put_item(
        Item={
            "PK": PK,
            "SK": f"SOURCE#{ref}",
            "source_ref": ref,
            "label": label,
            "status": status,
            "added_at": "2026-11-10T17:00:00Z",
            "added_by": "user-1",
        }
    )


def registered(
    table: Any,
    ref: str,
    *,
    asset_id: str = "asset-1",
    playing: tuple[str, ...] = (rf.LIVE_ROOT,),
    flow_ids: tuple[str, ...] | None = None,
    scope: tuple[str, ...] = (),
    **extra: Any,
) -> None:
    """A ``SOURCESTATE#`` row as registration leaves it (plus ``extra``)."""
    item: dict[str, Any] = {
        "PK": PK,
        "SK": f"SOURCESTATE#{ref}",
        "source_ref": ref,
        "asset_id": asset_id,
        "store": "tams.example.test",
        "clock": "epoch_tai",
        "renditions_scope_source_ids": list(scope or (ref,)),
        "flow_ids": list(flow_ids if flow_ids is not None else playing),
        "playing_external_id": playing[0],
        "playing_flow_ids": list(playing),
        "renditions_requested_at": "2026-11-10T17:59:00Z",
        "rev": 1,
    }
    for key, value in extra.items():
        item[key] = str(value) if isinstance(value, int) and not isinstance(value, bool) else value
    table.put_item(Item=item)

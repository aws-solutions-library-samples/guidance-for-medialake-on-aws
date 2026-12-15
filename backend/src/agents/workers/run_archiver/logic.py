"""Agent Fabric — run archiver worker, pure decision.

When a terminal run's hot row expires, the stream dispatcher forwards the TTL
REMOVE to this worker's queue. Two idempotent steps, after the erased check:

0. **erased check** — a tenant whose ``ERASED#`` marker stands is dropped before
   anything is written;
1. **tombstone** — write the run's tombstone so the documents route
   keeps answering ``retained:false`` after the row is gone;
2. **delete** — remove ``agent-runs/{tenant_id}/{run_id}/`` from the run store, LAST.

There is no cold-table write here: the run reached the
invocation cold export while it ran (the invocations projector reads the run
row), so that export is the one cold copy.

The decision is pure: it extracts the run record from the stream record and
drives the injected ports. No boto3.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

#: The record type of a run row (fabric_repositories ``_run_item``).
_RUN_RECORD_TYPE = "fabric_run"


class RunRepoPort(Protocol):
    """Writes a run tombstone for a tenant/run."""

    def put_tombstone_for(self, tenant_id: str, run_id: str, **kwargs: Any) -> None: ...


class RunStorePort(Protocol):
    """Deletes the ``agent-runs/{tenant}/{run}/`` prefix from the run store."""

    def delete_prefix(self, tenant_id: str, run_id: str) -> int: ...


@dataclass
class ArchiveOutcome:
    """What archiving one run did."""

    archived: bool
    skipped_erased: bool = False
    objects_deleted: int = 0


def _plain(image: dict[str, Any]) -> dict[str, Any]:
    """Shallow-deserialise a DynamoDB stream image to plain scalars.

    The archiver needs only the top-level run attributes (ids and status);
    nested maps are left as the stream shape.
    """
    out: dict[str, Any] = {}
    for key, value in image.items():
        if not isinstance(value, dict):
            out[key] = value
            continue
        if "S" in value:
            out[key] = value["S"]
        elif "N" in value:
            num = value["N"]
            out[key] = int(num) if num.isdigit() else float(num)
        elif "BOOL" in value:
            out[key] = value["BOOL"]
        elif "NULL" in value:
            out[key] = None
        # maps/lists are left out of the flat cold record.
    return out


def run_record_from_stream(record: dict[str, Any]) -> dict[str, Any] | None:
    """Extract a terminal run's cold record from a TTL REMOVE, or None to skip.

    Only a REMOVE of a run row (``SK == "META"``, ``record_type ==
    "fabric_run"``) is archived; a tombstone, cost fact or other row on the same
    queue (the dispatcher fans every TTL REMOVE to three queues) is not a run and
    is skipped.
    """
    if record.get("eventName") != "REMOVE":
        return None
    dynamodb = record.get("dynamodb") or {}
    keys = dynamodb.get("Keys") or {}
    sk = (keys.get("SK") or {}).get("S", "")
    if sk != "META":
        return None
    old_image = dynamodb.get("OldImage")
    if not old_image:
        return None
    flat = _plain(old_image)
    if flat.get("record_type") != _RUN_RECORD_TYPE:
        return None
    if not flat.get("tenant_id") or not flat.get("run_id"):
        return None
    return flat


def archive_run(
    record: dict[str, Any],
    *,
    erased: Callable[[str], bool],
    runs: RunRepoPort,
    run_store: RunStorePort,
) -> ArchiveOutcome:
    """Run the idempotent archive steps for one run record.

    Skips an erased tenant before any write. Otherwise it writes the
    tombstone, then deletes the run-store prefix, so a mid-way crash leaves
    content behind rather than a run with no tombstone.
    """
    tenant_id = record["tenant_id"]
    run_id = record["run_id"]
    if erased(tenant_id):
        return ArchiveOutcome(archived=False, skipped_erased=True)
    runs.put_tombstone_for(tenant_id, run_id, status=record.get("status"))
    objects_deleted = run_store.delete_prefix(tenant_id, run_id)
    return ArchiveOutcome(archived=True, objects_deleted=objects_deleted)

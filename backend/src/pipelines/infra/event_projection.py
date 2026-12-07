"""Create-only event-stream projection — shared by the live writer and the
journal replay tool.

One implementation of the convergence rule: deterministic ``_id`` +
``op_type=create`` means a duplicate delivery (or a replayed journal batch)
is a per-item 409 counted as a duplicate — never an overwrite, never data
loss. The live path (``playback_event_writer``) and the rebuild path
(``playback_journal_replay``) MUST project identically or a rebuilt stream
would not be the stream the journal describes.
"""

from __future__ import annotations

import json
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

__all__ = ["ProjectionHardFailure", "project_events_create_only"]


class ProjectionHardFailure(RuntimeError):
    """A bulk item failed with something other than a duplicate 409.

    The caller decides delivery semantics (SQS redelivery on the live path,
    abort-and-report on the replay path) — but a hard failure is never
    silently absorbed on either.
    """


def project_events_create_only(
    events: list[dict[str, Any]],
    os_client: Any,
    *,
    target_alias: str,
    raise_on_hard_failure: bool = True,
) -> dict[str, int]:
    """Create-only bulk projection of canonical events.

    In-batch dedup by ``event_id`` first (one delivery/journal read can
    legitimately carry the same event twice), then ``op_type=create`` with
    the deterministic id as ``_id``:

    * 200/201 → created
    * 409 (version conflict) → duplicate — the expected at-least-once
      outcome AND the integrity signal
    * anything else → hard failure (raised by default)

    Returns ``{"created": int, "duplicates": int, "hard_failures": int}``.
    """
    if not events:
        return {"created": 0, "duplicates": 0, "hard_failures": 0}

    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for event in events:
        if event["event_id"] in seen:
            continue
        seen.add(event["event_id"])
        deduped.append(event)

    lines: list[str] = []
    for event in deduped:
        lines.append(json.dumps({"create": {"_index": target_alias, "_id": event["event_id"]}}))
        lines.append(json.dumps(event, default=str))
    resp = os_client.bulk(body="\n".join(lines) + "\n")

    created = 0
    duplicates = 0
    hard_failures: list[dict[str, Any]] = []
    for item in resp.get("items", []):
        result = item.get("create", {})
        status = int(result.get("status", 0))
        if status in (200, 201):
            created += 1
        elif status == 409:
            duplicates += 1
        else:
            hard_failures.append(result)

    if hard_failures:
        logger.error(
            "Event projection bulk failures",
            extra={"failures": hard_failures[:5], "count": len(hard_failures)},
        )
        if raise_on_hard_failure:
            raise ProjectionHardFailure(
                f"{len(hard_failures)} of {len(deduped)} events failed projection "
                f"to {target_alias!r} (first: {hard_failures[0]})"
            )

    return {
        "created": created,
        "duplicates": duplicates,
        "hard_failures": len(hard_failures),
    }

"""Deleting a connector anyway, when its worker cannot prepare for the deletion.

A type that declares ``cleanup`` is asked to stop and remove its own state before the
platform deletes the connector (``infra.delete_cleanup``). When that call keeps failing (the
worker is broken, or its sign-in is lost), ``DELETE /connectors/{id}`` with ``force: true``
skips it: the platform deletes the runtime resources and every row in the connector's
partition except its own record rows, registers what it could not delete for the sweeper,
and answers with what may be left outside the platform.

Only what the connector's declaration says decides that answer; nothing here knows a
connector type. Pure functions only (domain layer).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

#: The permission a forced delete needs on top of the route's ``connectors:delete``. An
#: ADMIN action no system set but tenant administrators (``*:*``) holds.
FORCE_DELETE_PERMISSION = "connectors:manage"

#: Rows of the connector's partition a forced delete keeps: the soft-deleted record and its
#: sync history.
KEPT_SORT_KEYS = frozenset({"INFO"})
KEPT_SORT_KEY_PREFIXES = ("SYNC#",)

#: ``kind`` values of the ``mayRemain`` list.
SOURCE_STATE = "source_state"
SOURCE_WEBHOOKS = "source_webhooks"
OPEN_UPLOADS = "open_uploads"


def keeps_row(sort_key: str) -> bool:
    """Whether a forced delete leaves the row with this ``SK`` in place."""
    return sort_key in KEPT_SORT_KEYS or sort_key.startswith(KEPT_SORT_KEY_PREFIXES)


def may_remain(capabilities: Iterable[str], *, copies: bool) -> list[dict[str, Any]]:
    """What a forced delete may leave outside the platform, from the declaration.

    ``capabilities`` are the type's declared capabilities; ``copies`` is whether it declares
    a ``landing_bucket`` (it copies into a bucket of its own, which a delete keeps).
    """
    declared = set(capabilities)
    left: list[dict[str, Any]] = []
    if "cleanup" in declared:
        left.append(
            {
                "kind": SOURCE_STATE,
                "message": (
                    "The worker's own clean-up was skipped. Anything it keeps in the "
                    "connected system for this connector was not removed there."
                ),
            }
        )
    if "notify" in declared:
        left.append(
            {
                "kind": SOURCE_WEBHOOKS,
                "message": (
                    "Webhooks the worker registered in the connected system may still be "
                    "there. Their endpoint is revoked, so they deliver nothing; remove them "
                    "in the connected system."
                ),
            }
        )
    if copies:
        left.append(
            {
                "kind": OPEN_UPLOADS,
                "message": (
                    "Unfinished multipart uploads in this connector's landing bucket were not "
                    "aborted. The bucket's lifecycle rule aborts incomplete uploads after "
                    "7 days."
                ),
            }
        )
    return left

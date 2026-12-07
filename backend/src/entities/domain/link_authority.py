"""Authority to change a relationship.

A relationship mutation needs link authority on BOTH entity endpoints. The check
runs before anything is read for the mutation or written, and a denial names only
the entity the caller addressed, never the other endpoint, so a caller cannot probe
what an entity is linked to.

Today link authority is tenant-wide: the ``entities:link`` permission, which the
edge authorizer also requires. There is no per-entity or per-type rule to consult,
so the per-endpoint check reduces to that permission. It is still evaluated for
each endpoint, through :func:`may_link`, so the day a per-entity rule exists it has
exactly one place to go, and the batch API (which calls the same ``apply_*``
functions) inherits it. Pure domain code: the caller passes its permission test.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Final

from shared_utilities.exceptions import ForbiddenError

__all__ = ["LINK_PERMISSION", "authorize_link", "may_link"]

LINK_PERMISSION: Final[str] = "entities:link"


def may_link(has_permission: Callable[[str], bool], entity_id: str) -> bool:  # noqa: ARG001
    """Whether the caller may add or remove a link on *entity_id*."""
    return bool(has_permission(LINK_PERMISSION))


def authorize_link(
    has_permission: Callable[[str], bool], entity_ids: Iterable[str], *, addressed: str
) -> None:
    """Require link authority on every entity endpoint, or raise a 403.

    ``addressed`` is the entity the request named; it is the only id the error
    may carry.
    """
    for entity_id in dict.fromkeys(entity_ids):
        if not may_link(has_permission, entity_id):
            raise ForbiddenError(f"not authorized to change relationships of entity '{addressed}'")

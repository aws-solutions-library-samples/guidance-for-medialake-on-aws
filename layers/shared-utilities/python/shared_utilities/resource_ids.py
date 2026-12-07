"""Stable resource identities — the one minter every owner service uses.

Every independently addressable resource a tenant creates at runtime gets an id
of the form ``{prefix}_{ULID}`` from :func:`new_resource_id`. The prefix makes
an id self-describing in logs and in DynamoDB keys; nothing is allowed to
*parse* it for authorization — the ``kind`` always travels beside the id
(``ResourceRef {kind, id}`` in the provenance contract).

What does NOT get a random id here, deliberately:

* **Versions** — identified by ``(resource_id, version)``.
* **Graph edges** — deterministic from their endpoints so a redelivered event
  cannot duplicate them (``entities.domain.lineage_ids``).
* **Pipeline versions** — keyed by manifest digest.
* **Model invocations** — the Models service job id is already durable.
* **Package coordinates** — a node's ``name@version`` or a model's
  ``provider/providerModelId`` are immutable *coordinates* carried alongside
  the registry id, never replaced by it.

**Supplied ids.** The seeded platform catalog must keep the same ids across
redeploys, and a template import must round-trip the ids it exported, so an
owner may accept a caller-supplied id — but only one that is already opaque
(:func:`accept_supplied_id`), and only from a caller the owner has decided is
allowed to (platform authority for the system partition; an import engine for
its own exports). A human-chosen string is never an identity.
"""

from __future__ import annotations

import re
from typing import Final

from shared_utilities.ulid import is_valid_ulid, new_ulid

#: Closed map of resource kind -> id prefix. Matches ``resourceKind`` in
#: ``contracts/events/provenance.defs.schema.json``. Kinds whose owner already
#: mints an opaque id of another shape (assets, prompts, users) are listed so a
#: reader can still recognise the kind, but their owners keep their own shape.
KIND_PREFIXES: Final[dict[str, str]] = {
    "prompt": "prm",
    "pipeline": "pip",
    "node": "nod",
    "model": "mdl",
    "block": "blk",
    "connector": "con",
    "asset": "ast",
    "entity": "ent",
    "collection": "col",
    "user": "usr",
    "api_key": "key",
    "service": "svc",
}

_PREFIX_RE: Final = re.compile(r"^[a-z]{3}$")
#: A supplied id is acceptable only when it is already opaque: a bare UUID
#: (the pre-existing seeded catalog shape), a bare ULID, or ``{prefix}_{ULID}``
#: / ``{prefix}-{UUID}``. Anything that reads as a human name is refused.
_UUID_RE: Final = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_OPAQUE_HEX_RE: Final = re.compile(r"^[0-9a-f]{32}$")


class InvalidResourceIdError(ValueError):
    """A supplied id is not an acceptable opaque identity."""


def prefix_for(kind: str) -> str:
    """The id prefix for ``kind``; raises :class:`KeyError` for an unknown kind."""
    return KIND_PREFIXES[kind]


def new_resource_id(kind: str) -> str:
    """Mint ``{prefix}_{ULID}`` for ``kind``.

    Monotonic within a millisecond (see :func:`shared_utilities.ulid.new_ulid`),
    so ids created in a burst still sort by creation order.
    """
    return f"{prefix_for(kind)}_{new_ulid()}"


def is_minted_id(value: str, kind: str | None = None) -> bool:
    """Whether ``value`` is a ``{prefix}_{ULID}`` this minter could have produced.

    With ``kind`` the prefix must match that kind's; without it any registered
    prefix is accepted.
    """
    if not isinstance(value, str) or len(value) != 3 + 1 + 26 or value[3] != "_":
        return False
    prefix, ulid = value[:3], value[4:]
    if kind is not None:
        return prefix == KIND_PREFIXES.get(kind) and is_valid_ulid(ulid)
    return prefix in KIND_PREFIXES.values() and is_valid_ulid(ulid)


def is_opaque_id(value: str) -> bool:
    """Whether ``value`` is opaque enough to be accepted as a supplied identity.

    Accepts the shapes the platform has ever minted: ``{prefix}_{ULID}``,
    ``{prefix}-{UUID}`` (the pre-ULID schema catalog), a bare UUID, a bare ULID
    or 32 hex chars. Refuses everything else — in particular anything with a
    letter-only run longer than a prefix, which is how a human name looks.
    """
    if not isinstance(value, str) or not value:
        return False
    if is_minted_id(value):
        return True
    if is_valid_ulid(value) or _UUID_RE.match(value) or _OPAQUE_HEX_RE.match(value):
        return True
    if len(value) > 4 and value[3] in "-_" and _PREFIX_RE.match(value[:3]):
        rest = value[4:]
        return bool(_UUID_RE.match(rest)) or is_valid_ulid(rest)
    return False


def accept_supplied_id(value: str, *, kind: str) -> str:
    """Validate a caller-supplied id for ``kind`` and return it unchanged.

    The owner decides *who* may supply (platform authority, import engine);
    this decides *what* may be supplied: an opaque identity, never a name.
    Raises :class:`InvalidResourceIdError` otherwise.
    """
    if not is_opaque_id(value):
        raise InvalidResourceIdError(
            f"{value!r} is not an acceptable {kind} id: identities are minted "
            f"({prefix_for(kind)}_<ULID>); a supplied id must already be opaque."
        )
    return value

"""Supplied-or-minted opaque ids for the records.

An id may be **supplied** at creation — the seeded catalog needs stable ids
across redeploys, and a caller importing a definition needs its ids to survive
the round trip — or **minted** when absent. What it may never be is *derivable*:
The retired model minted ``fld-{schema-stem}-{name}`` in the seeder and ``fld-{uuid4}``
everywhere else, and once a readable id exists somebody eventually parses it,
which is what makes a rename a breaking change again.

So a supplied id is checked twice:

* **format** — the right prefix, and a body that is well-formed;
* **opacity** — the body must be a UUID, not a readable slug.

The second check is the load-bearing one. Without it, slug ids creep back in
through the catalog one field at a time and the portable-id rule is quietly lost — the format
check alone happily accepts ``fld-system-asset-base-title``.

Two things this module deliberately does **not** do:

* **Uniqueness.** That is a conditional put in the repository, never a
  check-then-write here: two concurrent creates supplying one id would both pass
  a read-based check and both succeed.
* **Composing or parsing an id.** Nothing anywhere may build an id from a name
  or read a name out of one. :func:`mint_id` is the only constructor and there
  is no inverse.

"""

from __future__ import annotations

import re
import uuid

from domain.vocabulary import Origin

from shared_utilities.id_utils import is_valid_uuid

__all__ = [
    "AXIS_PREFIX",
    "BLOCK_PREFIX",
    "FIELD_PREFIX",
    "ID_PREFIXES",
    "MOUNT_PREFIX",
    "PROFILE_PREFIX",
    "mint_id",
    "resolve_supplied_id",
    "validate_supplied_id",
]

FIELD_PREFIX = "fld-"
BLOCK_PREFIX = "blk-"
MOUNT_PREFIX = "mnt-"
PROFILE_PREFIX = "prf-"
AXIS_PREFIX = "axs-"

#: Every prefix this service mints. A supplied id must carry one of these —
#: an id with an unknown prefix is an id from somewhere else, and accepting it
#: would put a foreign namespace inside ours.
ID_PREFIXES: frozenset[str] = frozenset(
    {FIELD_PREFIX, BLOCK_PREFIX, MOUNT_PREFIX, PROFILE_PREFIX, AXIS_PREFIX}
)

#: ``{prefix}{uuid}``. The length is pinned by the UUID, so there is no separate
#: length rule to drift from the charset rule.
_ID_PATTERN = re.compile(r"^(?P<prefix>[a-z]{3}-)(?P<body>[0-9a-fA-F-]{36})$")


def mint_id(prefix: str) -> str:
    """Mint a fresh opaque id.

    The single construction point for every id, so swapping UUID4 for
    something else later is one edit rather than a search.
    """
    if prefix not in ID_PREFIXES:
        raise ValueError(f"Unknown id prefix {prefix!r}; expected one of {sorted(ID_PREFIXES)}")
    return f"{prefix}{uuid.uuid4()}"


def validate_supplied_id(
    supplied: str,
    *,
    expected_prefix: str,
    origin: Origin = Origin.TENANT,
    has_platform_authority: bool = False,
) -> str:
    """Validate a caller-supplied id, returning it verbatim.

    Args:
        supplied: The id the caller asked for.
        expected_prefix: Which record kind this id is for.
        origin: Whether the record lands in the system or tenant partition.
        has_platform_authority: Whether the caller satisfies
            ``require_platform_schema_authority``. Only that principal may
            supply an id in the **system** partition; otherwise a tenant can
            mint an id that impersonates a system field.

    Raises:
        OpaqueIdRequiredError: ``SCHEMA-040`` — the id is malformed, carries the
            wrong prefix, has a readable (non-UUID) body, or was supplied in the
            system partition without authority. One code for all four because
            they are one mistake: reaching past the id contract.
    """
    from domain.errors import OpaqueIdRequiredError

    if origin is Origin.SYSTEM and not has_platform_authority:
        raise OpaqueIdRequiredError(
            "A supplied id is accepted in the system partition only from the "
            "platform plane. Supplying one from a tenant would let a tenant field "
            "impersonate a system field (SCHEMA-040)."
        )

    match = _ID_PATTERN.match(supplied)
    if match is None:
        raise OpaqueIdRequiredError(
            f"Supplied id {supplied!r} is not well-formed. Expected "
            f"{expected_prefix}<uuid> — an id must be opaque, because an id "
            "derivable from a block and a field name is one that code will "
            "eventually parse (SCHEMA-040)."
        )
    if match.group("prefix") != expected_prefix:
        raise OpaqueIdRequiredError(
            f"Supplied id {supplied!r} carries prefix {match.group('prefix')!r} but "
            f"this record requires {expected_prefix!r} (SCHEMA-040)."
        )
    if not is_valid_uuid(match.group("body")):
        raise OpaqueIdRequiredError(
            f"Supplied id {supplied!r} has a readable body. The body must be a "
            "UUID, not a slug: a readable id invites code to compose or parse it, "
            "which ties stored data to a spelling (SCHEMA-040)."
        )
    return supplied


def resolve_supplied_id(
    supplied: str | None,
    *,
    expected_prefix: str,
    origin: Origin = Origin.TENANT,
    has_platform_authority: bool = False,
) -> str:
    """Return a validated supplied id, or mint one when none was supplied.

    The single entry point every create path uses, so "supplied is validated,
    absent is minted" cannot be implemented two different ways. There is no
    update-path counterpart on purpose: **no update accepts an id**, because a
    create-time parameter that also appears on update reads as an
    edit-the-id affordance.
    """
    if supplied is None or supplied == "":
        return mint_id(expected_prefix)
    return validate_supplied_id(
        supplied,
        expected_prefix=expected_prefix,
        origin=origin,
        has_platform_authority=has_platform_authority,
    )

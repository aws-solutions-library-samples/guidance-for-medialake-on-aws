"""``If-Match`` enforcement for the mutating routes.

AC: *"``If-Match`` is enforced on every mutating profile, mount and
block-config operation — missing is ``SCHEMA-061`` (428), stale is ``SCHEMA-060`` (412)."*

**Why the two are different codes and not one.** A missing header and a stale one are
different mistakes with different remedies, and collapsing them costs a caller a round trip
each time:

* **428** — the client never sent a precondition. It has to *read first*, then retry with
  the ETag it got. Nothing has changed underneath it.
* **412** — the client did everything right and lost a race. Something *did* change
  underneath it, and the remedy is to re-read, re-decide, and possibly not retry at all
  because the change may have made the edit wrong.

Returning 412 for a missing header (the common shortcut, since both are "precondition
problem") tells a caller it lost a race it never entered — so a client that retries on 412
retries forever, never learning it must send the header.

**Why this is required rather than optional.** The mount table is the thing being guarded.
A lost update there is not a merge conflict a user notices: two admins editing one profile
concurrently both succeed, the second silently discards the first's mount, and the only
symptom is a compiled artifact missing a block — which looks like a schema modelling
mistake, not a concurrency bug, and is diagnosed as one. Optional preconditions mean the
guard is present exactly when the client remembers, which is not a guarantee.

**Weak ETags are refused, not tolerated.** ``W/"abc"`` asserts semantic equivalence rather
than byte equality, which is precisely the wrong comparison for a lost-update guard: two
mount tables that are "semantically equivalent" by some client's notion are still two
different tables. A weak validator on a state-changing request is a client error, so it is
refused with the same 428 as an absent one rather than silently strengthened.

Traceability: SCHEMA-060, SCHEMA-061.
"""

from __future__ import annotations

from typing import Any

from domain.hashing import canonical_hash

__all__ = [
    "ANY_ETAG",
    "assert_if_match",
    "compute_etag",
    "etag_matches",
    "read_if_match",
]

#: ``If-Match: *`` — "this resource must exist, but I do not care which version".
#:
#: Honoured because it is what RFC 9110 defines it to mean, and refusing it would make a
#: standard header a special case. It is a WEAKER guarantee than an ETag and callers should
#: know that: it prevents a create-by-accident, not a lost update.
ANY_ETAG = "*"


def compute_etag(payload: Any) -> str:
    """A strong ETag over a record's serialisable form.

    Deterministic across processes and Python versions: keys sorted, no whitespace. A hash
    over ``repr`` or over unsorted JSON would change between two servers holding identical
    records, which turns every concurrent edit into a spurious 412 — a guard that fires on
    correct requests gets disabled.

    Truncated to 32 hex characters, matching the existing namespace-config ETag so the two
    read the same in a log. Quoted, because an unquoted validator is not a valid
    ``If-Match`` value and some clients will echo back exactly what they were given.
    """
    digest = canonical_hash(payload)[:32]
    return f'"{digest}"'


def read_if_match(headers: dict[str, str] | None) -> str | None:
    """The ``If-Match`` value, or ``None``.

    Case-insensitive on the header NAME because HTTP header names are, and API Gateway does
    not normalise them: a client sending ``if-match`` and one sending ``If-Match`` must be
    treated identically or the guard is bypassable by lowercasing.

    An empty or whitespace-only value is ``None``, not an empty precondition. ``If-Match:``
    with nothing after it is an absent precondition expressed clumsily, and treating it as a
    present-but-unmatchable one would answer 412 where 428 is the honest reply.
    """
    for key, value in (headers or {}).items():
        if key.lower() == "if-match":
            stripped = (value or "").strip()
            return stripped or None
    return None


def etag_matches(supplied: str, current: str) -> bool:
    """Whether a supplied ``If-Match`` value matches the current ETag.

    Handles the list form (``If-Match: "a", "b"``) because RFC 9110 permits it and a
    proxy may legitimately produce it; a match against ANY member is a match. Also
    tolerates a client that dropped the quotes, since the comparison is about identity and
    rejecting a correct-but-unquoted validator would fail a request that named the right
    version.
    """
    if supplied.strip() == ANY_ETAG:
        return True
    wanted = current.strip().strip('"')
    return any(candidate.strip().strip('"') == wanted for candidate in supplied.split(","))


def assert_if_match(headers: dict[str, str] | None, current_etag: str) -> str:
    """Enforce the precondition, returning the matched value.

    Args:
        headers: The request headers, in whatever casing they arrived.
        current_etag: The resource's current ETag, from :func:`compute_etag`.

    Returns:
        The supplied ``If-Match`` value, so a caller can echo it or log it.

    Raises:
        PreconditionRequiredError: ``SCHEMA-061`` (**428**) — no ``If-Match``, or a weak
            validator. The client must read first and retry with the ETag.
        StalePreconditionError: ``SCHEMA-060`` (**412**) — the value does not match. The
            client lost a race; re-read before deciding whether to retry at all.
    """
    from domain.errors import PreconditionRequiredError, StalePreconditionError

    supplied = read_if_match(headers)
    if supplied is None:
        raise PreconditionRequiredError(
            "If-Match is required on this operation. Read the resource, then retry with "
            "the ETag it returned: a lost update on a mount table is silent — the second "
            "writer discards the first's mount and the only symptom is a compiled "
            "artifact missing a block (SCHEMA-061)."
        )

    if supplied.strip().upper().startswith("W/"):
        raise PreconditionRequiredError(
            'If-Match must be a STRONG validator; a weak one (W/"…") asserts semantic '
            "equivalence, which is the wrong comparison for a lost-update guard — two "
            "'equivalent' mount tables are still two different tables. Send the ETag "
            "verbatim as returned (SCHEMA-061)."
        )

    if not etag_matches(supplied, current_etag):
        raise StalePreconditionError(
            f"If-Match {supplied} does not match the current ETag {current_etag}. Someone "
            "else changed this resource since you read it, so re-read before deciding "
            "whether the edit is still the one you want (SCHEMA-060)."
        )

    return supplied

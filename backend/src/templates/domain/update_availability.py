"""Version update availability — is a newer source version visible to this tenant? Pure.

The question sounds like arithmetic and is actually governance. "Newer" is the
easy half (SemVer order over the entry's versions); the load-bearing half is
**which versions this tenant may be told about**, and that is the availability
specification's job, evaluated with the **browse verb**:

* a *hidden* entry is importable by direct reference but absent from browse, so
  it must never produce a newer-version nudge — the nudge would advertise a
  catalog page the tenant cannot see;
* a tenant excluded by targeting *after* importing keeps the resource it has,
  and learns nothing further — not even that newer versions exist.

This module owns the closed vocabulary and the per-plane version-eligibility
rules; the route composes them with lineage reads and the availability
evaluation. Both halves stay out of every consumer: any domain that wants this
fact calls the endpoint — a denormalised ``update_available`` flag in
another store would have to re-implement targeting to stay correct, and would
not.

"""

from __future__ import annotations

from collections.abc import Iterable
from enum import StrEnum
from typing import Any

from domain.semver import Version

__all__ = [
    "SourceState",
    "UpdateAvailabilityState",
    "compare_update_availability",
    "newest_eligible_version",
    "source_state_for_root",
]

#: The one ``publication_state`` value that is a lifecycle fact rather than a
#: visibility decision. Spelled here rather than imported from ``models`` so this
#: module keeps its pure-domain dependency set (``domain.semver`` only); the
#: literal is pinned against ``PublicationState`` by a test.
_PUBLICATION_DEPRECATED = "deprecated"


class UpdateAvailabilityState(StrEnum):
    """Per-reference outcomes. Closed, and every one is a plain answer.

    ``NO_LINEAGE`` and ``SOURCE_UNAVAILABLE`` are deliberately statuses rather
    than errors: a list annotates a whole page in one call, and one row with no
    template provenance must not 4xx the other forty-nine.
    """

    #: Running the newest version this tenant may see.
    CURRENT = "current"
    #: A newer eligible version is visible — the only status that nudges.
    UPDATE_AVAILABLE = "update_available"
    #: No lineage item: not created by an import, or provenance never recorded.
    NO_LINEAGE = "no_lineage"
    #: The source entry no longer resolves for this tenant — deleted, unpublished,
    #: hidden, or excluded by targeting. Says so plainly; carries NO version facts,
    #: because "there is a newer version" is exactly the disclosure the browse
    #: verb refused. :class:`SourceState` says as much about *why* as may be said.
    SOURCE_UNAVAILABLE = "source_unavailable"


class SourceState(StrEnum):
    """Why a ``SOURCE_UNAVAILABLE`` source stopped resolving — as much as may be said.

    The browse verb refuses to disclose *existence*, which is why
    ``SOURCE_UNAVAILABLE`` carries no version facts. But a tenant holding an
    imported resource demonstrably already knows the entry exists — the route
    returns its ``entry`` coordinates for exactly that reason (lineage: "where did
    this come from" is theirs to see). So the two classes of reason are not
    equally protected:

    * :attr:`DEPRECATED` is a **lifecycle transition of content this tenant
      holds**. Withholding it is the one option with a cost: the tenant keeps
      building on a source its author has abandoned, and the platform knew.
    * :attr:`UNAVAILABLE` covers unpublished, hidden, disabled, deleted and
      targeting-excluded — every one of which is a **governance decision about
      visibility**. Naming any of them discloses precisely what the browse
      evaluation refused, so they collapse into one undifferentiated answer.

    Deliberately NOT a mirror of ``publication_state``/``availability_state``:
    this enum is what may be *said*, not what is *true*, and the two must be
    allowed to differ.
    """

    DEPRECATED = "deprecated"
    UNAVAILABLE = "unavailable"


def source_state_for_root(publication_state: str | None) -> str:
    """Classify an unresolvable entry root into what its importer may be told.

    Takes the root's ``publication_state`` rather than the whole record so the
    caller cannot accidentally widen the disclosure by passing more facts than
    the rule reads.
    """
    if str(publication_state or "") == _PUBLICATION_DEPRECATED:
        return SourceState.DEPRECATED.value
    return SourceState.UNAVAILABLE.value


def _parse(version: str) -> Version | None:
    try:
        return Version.parse(version)
    except Exception:  # noqa: BLE001 — stored garbage must not 500 a bulk read
        return None


def newest_eligible_version(
    versions: Iterable[Any],
    *,
    version_field: str,
) -> str | None:
    """The highest SemVer among records that are published and not deprecated.

    "Newest" is SemVer order, never write order — already established
    that a back-port must not move "latest" backwards, and an update-availability answer that
    disagreed with the catalog's own pointer would nudge users toward a version
    the catalog calls old.

    Eligibility reads two facts, each defaulted to its permissive value because
    the three planes model them differently (releases carry ``publication_state``;
    internal template versions carry ``is_deprecated``; standalone releases carry
    neither):

    * ``publication_state`` — must be ``published`` when present. A draft or
      deprecated release is not something to nudge anyone toward.
    * ``is_deprecated`` — must be falsy. Deprecation means "stop building on
      this", which is the opposite of an update recommendation.
    """
    best: Version | None = None
    best_text: str | None = None
    for record in versions:
        state = str(getattr(record, "publication_state", "published") or "published")
        if state != "published":
            continue
        if getattr(record, "is_deprecated", False):
            continue
        text = str(getattr(record, version_field, "") or "")
        parsed = _parse(text)
        if parsed is None:
            continue
        if best is None or parsed > best:
            best = parsed
            best_text = text
    return best_text


def compare_update_availability(imported_version: str, newest_visible: str | None) -> str:
    """``UPDATE_AVAILABLE`` iff the newest visible version is strictly newer.

    Malformed or missing inputs resolve to ``CURRENT`` — the calm answer. A parse
    failure here means the stored lineage or catalog data is damaged, which is a
    fact for logs, not a nudge chip; and "you should update" is the one claim
    this endpoint must never make without being able to defend it.
    """
    if not newest_visible:
        return UpdateAvailabilityState.CURRENT.value
    newest = _parse(newest_visible)
    current = _parse(imported_version)
    if newest is None or current is None:
        return UpdateAvailabilityState.CURRENT.value
    if newest > current:
        return UpdateAvailabilityState.UPDATE_AVAILABLE.value
    return UpdateAvailabilityState.CURRENT.value

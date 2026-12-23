"""What a copying worker asks of one object store.

A provider implements :class:`ObjectStore` (four questions) and the worker does the rest.
The store answers about a *bucket or container the connector reads*; it never writes there.

An object is told apart by its ``name`` and the ``version`` its store gives it (a
generation, a version id, an ETag). Both come from the store, never from a hint.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

from shared_utilities.checksum import Checksum
from shared_utilities.remote_copy.source import ByteSource, SourceChanged, SourceObject

from .errors import ObjectGone

#: A version travels in a copy tag, a ledger key and a queue message: 1 to 256 of these.
_VERSION = re.compile(r"^[A-Za-z0-9._:@+=-]{1,256}$")
_HEX_PREFIX = "x-"
_REASON = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def encode_version(raw: str) -> str:
    """An opaque version string (a store's entity tag, say) in the form a version must have.

    A string that already fits is kept as it is; any other becomes ``x-`` and the hex of its
    UTF-8 bytes. :func:`decode_version` gives the original back, so a store can pin a read
    to exactly what the source named. Raises :class:`ValueError` for an empty string or one
    that does not fit even encoded.
    """
    if not raw:
        raise ValueError("a version is not empty")
    if _VERSION.match(raw) and not raw.startswith(_HEX_PREFIX):
        return raw
    encoded = _HEX_PREFIX + raw.encode("utf-8").hex()
    if not _VERSION.match(encoded):
        raise ValueError("a version is at most 256 characters once encoded")
    return encoded


def decode_version(version: str) -> str:
    """The original string of an :func:`encode_version` result."""
    if version.startswith(_HEX_PREFIX):
        try:
            return bytes.fromhex(version[len(_HEX_PREFIX) :]).decode("utf-8")
        except ValueError:
            raise ValueError("not an encoded version") from None
    return version


@dataclass(frozen=True)
class ObjectFacts:
    """What the store says about one object right now.

    ``version`` is opaque: a number, a timestamp or an entity tag, as long as it changes
    whenever the object's bytes do. It must fit :data:`_VERSION` (use :func:`encode_version`
    for a string that does not). ``checksum`` may be absent: the copy is then checked by its
    size, with every read pinned to ``version``. ``skip_reason`` names why the object cannot
    be copied (a kind of object, a tier, a name too long for the landing bucket): the worker
    records it as skipped, counts it, and never tries it again until its version changes.
    """

    name: str
    version: str
    size: int
    checksum: Checksum | None = None
    #: ISO 8601 UTC time of the object's last write at the source, when the store says.
    modified: str | None = None
    content_type: str | None = None
    #: A short lower-case reason code, or ``None`` for an object that can be copied.
    skip_reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.version, str) or not _VERSION.match(self.version):
            raise ValueError("version must be 1 to 256 of [A-Za-z0-9._:@+=-]")
        if self.skip_reason is not None and not _REASON.match(self.skip_reason):
            raise ValueError("skip_reason must be a short lower-case code")


@dataclass(frozen=True)
class AccessCheck:
    """One row of ``check_setup``: ``status`` is ``pass``, ``warn`` or ``fail``."""

    name: str
    status: str
    code: str = ""
    message: str = ""

    def as_wire(self) -> dict[str, str]:
        return {
            "name": self.name,
            "status": self.status,
            "code": self.code,
            "message": self.message[:500],
        }


class ObjectStore(Protocol):
    """One bucket or container, read-only."""

    def describe(self, name: str) -> ObjectFacts | None:
        """The object's facts, or ``None`` when the store says it is not there."""

    def list_page(self, token: str | None) -> tuple[list[ObjectFacts], str | None]:
        """One page of the listing (the store's own order), and the token of the next page
        or ``None`` at the end. ``None`` as the token starts a listing."""

    def read_range(self, facts: ObjectFacts, start: int, end: int) -> Iterator[bytes]:
        """Bytes ``[start, end)`` of exactly ``facts.version``. Raises
        :class:`~shared_utilities.remote_copy.source.SourceChanged` when the store no longer
        has that version."""

    def check_access(self) -> list[AccessCheck]:
        """The ``sign_in`` and ``read`` rows of ``check_setup``. Bounded and read-only."""


class StoreByteSource:
    """The copy engine's :class:`ByteSource`, on top of an :class:`ObjectStore`."""

    def __init__(self, store: ObjectStore) -> None:
        self._store = store
        self._facts: dict[tuple[str, str], ObjectFacts] = {}

    def describe(self, ref: str) -> SourceObject:
        facts = self._store.describe(ref)
        if facts is None:
            raise ObjectGone("the object is not in the store", status=404)
        self._facts[(facts.name, facts.version)] = facts
        return source_object(facts)

    def read_range(self, obj: SourceObject, start: int, end: int) -> Iterator[bytes]:
        if start < 0 or end < start or end > obj.size:
            raise ValueError("range outside the object")
        if start == end:
            return iter(())
        facts = self._facts.get((obj.ref, obj.version_id)) or ObjectFacts(
            name=obj.ref, version=obj.version_id, size=obj.size, checksum=obj.checksum
        )
        return self._store.read_range(facts, start, end)


def source_object(facts: ObjectFacts) -> SourceObject:
    """The copy engine's view of an object: the name is the engine's ``ref``."""
    return SourceObject(
        ref=facts.name,
        version_id=facts.version,
        size=facts.size,
        name=facts.name,
        checksum=facts.checksum,
    )


__all__ = [
    "AccessCheck",
    "ByteSource",
    "ObjectFacts",
    "ObjectStore",
    "SourceChanged",
    "StoreByteSource",
    "decode_version",
    "encode_version",
    "source_object",
]

"""The byte-source interface the copy engine reads from.

The engine knows nothing about any one source system. A connector supplies an adapter
that implements ``ByteSource``; the engine asks it for the size and version of a file
and for byte ranges of exactly that version.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Protocol

from ..checksum import Checksum


@dataclass(frozen=True)
class SourceObject:
    ref: str  # the source system's id for the file (Box: file id)
    version_id: str  # the source's version id (Box: file_version.id)
    size: int  # bytes
    name: str  # file name at the source
    checksum: Checksum | None = None  # sha1 | crc32c | md5, when the source supplies one


class SourceChanged(Exception):  # noqa: N818 - name fixed by the shared interface
    """The object's version changed while it was being copied."""


class ByteSource(Protocol):
    def describe(self, ref: str) -> SourceObject: ...

    def read_range(self, obj: SourceObject, start: int, end: int) -> Iterator[bytes]:
        """Bytes [start, end) of exactly obj's version. Raises SourceChanged if the
        source now serves another version."""


__all__ = ["ByteSource", "Checksum", "SourceChanged", "SourceObject"]

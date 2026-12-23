"""The S3 object tags a connector writes on each copy of a file from another system.

The contract is ``contracts/source-copy-tags``. A connector that copies a file out of a
file-sharing service or drive into a bucket an S3 connector watches tags the object with
where it came from; the S3 connector's worker forwards the tags at registration and the
Assets service records them on the asset. The writer and the reader import this one
module, so the tag names exist once.

Nothing here names a source system: the system is a tag value (``box``, ``dropbox``).
Pure Python, no AWS imports.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from .checksum import Checksum, parse_checksum

#: Every key of the contract starts with this. No other Media Lake tag does.
TAG_PREFIX = "medialake-copy-"

TAG_SOURCE_SYSTEM = "medialake-copy-source-system"
TAG_CONNECTOR_ID = "medialake-copy-connector-id"
TAG_FILE_ID = "medialake-copy-file-id"
TAG_VERSION_ID = "medialake-copy-version-id"
#: ``{algorithm}:{value}``; algorithm is sha1, crc32c or md5 and the value has its shape.
TAG_CHECKSUM = "medialake-copy-checksum"

REQUIRED_TAGS: tuple[str, ...] = (
    TAG_SOURCE_SYSTEM,
    TAG_CONNECTOR_ID,
    TAG_FILE_ID,
    TAG_VERSION_ID,
)
ALL_TAGS: tuple[str, ...] = (*REQUIRED_TAGS, TAG_CHECKSUM)

#: How many of S3's 10 tags per object the contract uses.
TAGS_USED = len(ALL_TAGS)

_SYSTEM = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_CONNECTOR_ID = re.compile(r"^[A-Za-z0-9._:@+=-]{1,128}$")
_REF = re.compile(r"^[A-Za-z0-9._:@+=-]{1,256}$")


@dataclass(frozen=True)
class SourceCopyTags:
    """The facts the tags carry. ``checksum`` is ``None`` when the source reported none."""

    source_system: str
    connector_id: str
    file_id: str
    version_id: str
    checksum: Checksum | None = None


def build_source_copy_tags(tags: SourceCopyTags) -> dict[str, str]:
    """The tag set to write on a copy. Raises ``ValueError`` for a value S3 or the
    contract would not accept, so a bad value fails at the writer, not at registration."""
    tag_set = {
        TAG_SOURCE_SYSTEM: tags.source_system,
        TAG_CONNECTOR_ID: tags.connector_id,
        TAG_FILE_ID: tags.file_id,
        TAG_VERSION_ID: tags.version_id,
    }
    if tags.checksum is not None:
        if not tags.checksum.is_valid():
            raise ValueError("the checksum does not satisfy contracts/source-copy-tags")
        tag_set[TAG_CHECKSUM] = tags.checksum.encode()
    if parse_source_copy_tags(tag_set) is None:
        raise ValueError("the source copy tags do not satisfy contracts/source-copy-tags")
    return tag_set


def parse_source_copy_tags(object_tags: Mapping[str, str] | None) -> SourceCopyTags | None:
    """The copy tags of an object's tag set, or ``None`` unless the four required tags are
    all present and valid. A malformed checksum is dropped, not fatal: it is advisory."""
    if not object_tags:
        return None
    system = object_tags.get(TAG_SOURCE_SYSTEM)
    connector_id = object_tags.get(TAG_CONNECTOR_ID)
    file_id = object_tags.get(TAG_FILE_ID)
    version_id = object_tags.get(TAG_VERSION_ID)
    if not (
        isinstance(system, str)
        and _SYSTEM.match(system)
        and isinstance(connector_id, str)
        and _CONNECTOR_ID.match(connector_id)
        and isinstance(file_id, str)
        and _REF.match(file_id)
        and isinstance(version_id, str)
        and _REF.match(version_id)
    ):
        return None
    return SourceCopyTags(
        source_system=system,
        connector_id=connector_id,
        file_id=file_id,
        version_id=version_id,
        checksum=parse_checksum(object_tags.get(TAG_CHECKSUM)),
    )

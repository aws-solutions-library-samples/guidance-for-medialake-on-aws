"""Deterministic ZIP layout for server-side download archives — pure Python.

A download zip is assembled IN S3 as a multipart upload whose parts are written in
parallel by independent workers. That only works if every worker can compute, on its
own, exactly which bytes belong in its part. This module makes the archive's byte
layout a pure function of its entry list:

* **STORE only** (no compression). Media is already compressed; deflate is pure CPU
  cost for a few percent, and it would make an entry's stored size unknowable until
  the bytes are read.
* **CRC-32 and sizes are written in the local headers** (no data descriptors, bit 3
  clear). The CRC is therefore needed BEFORE assembly — computed in a parallel pass
  over byte ranges and joined with :func:`crc32_combine` — which is what lets the
  file bodies be copied server-side with ``UploadPartCopy`` without ever passing
  through compute. It also produces the most widely readable archive: macOS Archive
  Utility and Windows Explorer are the readers that mishandle descriptors.
* **ZIP64 only where needed** — per entry when a size or offset overflows 32 bits,
  and for the end records when the central directory does. Small archives stay
  plain ZIP, as Python's ``zipfile`` does.
* **UTF-8 names** (general-purpose flag bit 11).

:func:`plan_parts` then cuts the byte stream into S3 multipart parts: header-carrying
parts are uploaded as bytes (``UploadPart``), and long runs of file body become
server-side copies (``UploadPartCopy``). Every part except the last is at least
5 MiB, as S3 requires.

No AWS imports: this module is shared verbatim by the API (sizing a job), the fast
in-process zipper and the fan-out part workers.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field

#: S3 multipart constraints.
S3_MIN_PART = 5 * 1024 * 1024
S3_MAX_PART = 5 * 1024 * 1024 * 1024
S3_MAX_PARTS = 10_000

#: A plain ZIP field holds at most this; at or above it the ZIP64 form is used.
_ZIP32_LIMIT = 0xFFFFFFFF
_ZIP16_LIMIT = 0xFFFF

_SIG_LOCAL = 0x04034B50
_SIG_CENTRAL = 0x02014B50
_SIG_EOCD = 0x06054B50
_SIG_EOCD64 = 0x06064B50
_SIG_EOCD64_LOCATOR = 0x07064B50

_FLAG_UTF8 = 0x0800
_METHOD_STORE = 0
_VERSION_DEFAULT = 20
_VERSION_ZIP64 = 45
#: "Made by" UNIX (3) so the external attributes below are read as POSIX mode bits.
_MADE_BY_UNIX = 3 << 8
#: Regular file, rw-r--r--.
_EXTERNAL_ATTR_FILE = (0o100644 & 0xFFFF) << 16
_ZIP64_EXTRA_ID = 0x0001


# ---------------------------------------------------------------------------
# CRC-32 combination (zlib's crc32_combine, in pure Python)
# ---------------------------------------------------------------------------

_GF2_DIM = 32
_CRC32_POLY = 0xEDB88320


def _gf2_times(matrix: list[int], vec: int) -> int:
    total = 0
    i = 0
    while vec:
        if vec & 1:
            total ^= matrix[i]
        vec >>= 1
        i += 1
    return total


def _gf2_square(matrix: list[int]) -> list[int]:
    return [_gf2_times(matrix, matrix[n]) for n in range(_GF2_DIM)]


def crc32_combine(crc1: int, crc2: int, len2: int) -> int:
    """CRC-32 of ``A + B`` given ``crc32(A)``, ``crc32(B)`` and ``len(B)``.

    The zlib algorithm: appending ``len2`` zero bytes to ``A`` is a linear operator over
    GF(2), applied here by repeated squaring, so the cost is ``O(log len2)`` and no byte
    of either range is read again. This is what lets the CRC pass split a file into
    ranges read in parallel.
    """
    if len2 <= 0:
        return crc1 & 0xFFFFFFFF

    odd = [_CRC32_POLY] + [1 << (n - 1) for n in range(1, _GF2_DIM)]
    even = _gf2_square(odd)  # 2 zero bits
    odd = _gf2_square(even)  # 4 zero bits

    crc1 &= 0xFFFFFFFF
    while True:
        even = _gf2_square(odd)  # first pass: 1 zero byte
        if len2 & 1:
            crc1 = _gf2_times(even, crc1)
        len2 >>= 1
        if not len2:
            break
        odd = _gf2_square(even)
        if len2 & 1:
            crc1 = _gf2_times(odd, crc1)
        len2 >>= 1
        if not len2:
            break
    return (crc1 ^ crc2) & 0xFFFFFFFF


def combine_range_crcs(ranges: list[tuple[int, int]]) -> int:
    """Join ordered ``(crc, length)`` range results into the whole-file CRC-32."""
    total = 0  # crc32 of the empty string
    for crc, length in ranges:
        total = crc32_combine(total, crc, length)
    return total & 0xFFFFFFFF


def crc32_of(data: bytes, start: int = 0) -> int:
    """``zlib.crc32`` normalised to an unsigned 32-bit value."""
    return zlib.crc32(data, start) & 0xFFFFFFFF


# ---------------------------------------------------------------------------
# Entries and layout
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ZipEntry:
    """One file in the archive. ``source`` is opaque to this module (an S3 ref)."""

    name: str
    size: int
    crc32: int
    #: Local modification time as ``(year, month, day, hour, minute, second)``.
    mtime: tuple[int, int, int, int, int, int] = (1980, 1, 1, 0, 0, 0)
    source: dict = field(default_factory=dict, compare=False)


def _dos_datetime(mtime: tuple[int, int, int, int, int, int]) -> tuple[int, int]:
    year, month, day, hour, minute, second = mtime
    year = min(max(year, 1980), 2107)
    dos_date = ((year - 1980) << 9) | (month << 5) | day
    dos_time = (hour << 11) | (minute << 5) | (second // 2)
    return dos_time & 0xFFFF, dos_date & 0xFFFF


def _needs_zip64(entry: ZipEntry, offset: int) -> bool:
    return entry.size >= _ZIP32_LIMIT or offset >= _ZIP32_LIMIT


def local_header(entry: ZipEntry, *, offset: int) -> bytes:
    """The local file header for ``entry`` placed at archive ``offset``."""
    name = entry.name.encode("utf-8")
    dos_time, dos_date = _dos_datetime(entry.mtime)
    zip64 = entry.size >= _ZIP32_LIMIT
    extra = b""
    if zip64:
        # Both sizes move to the extra field; the header carries the 0xFFFFFFFF marker.
        extra = struct.pack("<HHQQ", _ZIP64_EXTRA_ID, 16, entry.size, entry.size)
    size_field = _ZIP32_LIMIT if zip64 else entry.size
    version = _VERSION_ZIP64 if _needs_zip64(entry, offset) else _VERSION_DEFAULT
    header = struct.pack(
        "<IHHHHHIIIHH",
        _SIG_LOCAL,
        version,
        _FLAG_UTF8,
        _METHOD_STORE,
        dos_time,
        dos_date,
        entry.crc32 & 0xFFFFFFFF,
        size_field,
        size_field,
        len(name),
        len(extra),
    )
    return header + name + extra


def central_header(entry: ZipEntry, *, offset: int) -> bytes:
    """The central directory record for ``entry`` whose local header is at ``offset``."""
    name = entry.name.encode("utf-8")
    dos_time, dos_date = _dos_datetime(entry.mtime)
    size_overflow = entry.size >= _ZIP32_LIMIT
    offset_overflow = offset >= _ZIP32_LIMIT
    extra_fields = b""
    # Field order is fixed by the spec: uncompressed, compressed, then offset — and only
    # the ones whose 32-bit slot carries the 0xFFFFFFFF marker are present.
    if size_overflow:
        extra_fields += struct.pack("<QQ", entry.size, entry.size)
    if offset_overflow:
        extra_fields += struct.pack("<Q", offset)
    extra = (
        struct.pack("<HH", _ZIP64_EXTRA_ID, len(extra_fields)) + extra_fields
        if extra_fields
        else b""
    )
    version = _VERSION_ZIP64 if extra else _VERSION_DEFAULT
    header = struct.pack(
        "<IHHHHHHIIIHHHHHII",
        _SIG_CENTRAL,
        _MADE_BY_UNIX | version,
        version,
        _FLAG_UTF8,
        _METHOD_STORE,
        dos_time,
        dos_date,
        entry.crc32 & 0xFFFFFFFF,
        _ZIP32_LIMIT if size_overflow else entry.size,
        _ZIP32_LIMIT if size_overflow else entry.size,
        len(name),
        len(extra),
        0,  # comment length
        0,  # disk number start
        0,  # internal attributes
        _EXTERNAL_ATTR_FILE,
        _ZIP32_LIMIT if offset_overflow else offset,
    )
    return header + name + extra


def end_records(*, entry_count: int, cd_offset: int, cd_size: int) -> bytes:
    """EOCD, preceded by the ZIP64 EOCD record and locator when any field overflows."""
    zip64 = entry_count >= _ZIP16_LIMIT or cd_offset >= _ZIP32_LIMIT or cd_size >= _ZIP32_LIMIT
    out = b""
    if zip64:
        eocd64_offset = cd_offset + cd_size
        out += struct.pack(
            "<IQHHIIQQQQ",
            _SIG_EOCD64,
            44,  # size of the remaining record
            _MADE_BY_UNIX | _VERSION_ZIP64,
            _VERSION_ZIP64,
            0,
            0,
            entry_count,
            entry_count,
            cd_size,
            cd_offset,
        )
        out += struct.pack("<IIQI", _SIG_EOCD64_LOCATOR, 0, eocd64_offset, 1)
    out += struct.pack(
        "<IHHHHIIH",
        _SIG_EOCD,
        0,
        0,
        min(entry_count, _ZIP16_LIMIT),
        min(entry_count, _ZIP16_LIMIT),
        min(cd_size, _ZIP32_LIMIT),
        min(cd_offset, _ZIP32_LIMIT),
        0,
    )
    return out


@dataclass(frozen=True)
class EntryPlacement:
    """Where one entry sits in the archive."""

    index: int
    header_offset: int
    header: bytes
    data_offset: int


@dataclass(frozen=True)
class Layout:
    """The complete byte layout of one archive."""

    entries: tuple[ZipEntry, ...]
    placements: tuple[EntryPlacement, ...]
    central_directory_offset: int
    tail: bytes  # central directory + end records

    @property
    def total_size(self) -> int:
        return self.central_directory_offset + len(self.tail)


def build_layout(entries: list[ZipEntry]) -> Layout:
    """Place every entry and compute the central directory and end records."""
    placements: list[EntryPlacement] = []
    offset = 0
    for index, entry in enumerate(entries):
        header = local_header(entry, offset=offset)
        placements.append(
            EntryPlacement(
                index=index,
                header_offset=offset,
                header=header,
                data_offset=offset + len(header),
            )
        )
        offset += len(header) + entry.size
    cd_offset = offset
    central = b"".join(
        central_header(entry, offset=placement.header_offset)
        for entry, placement in zip(entries, placements, strict=True)
    )
    tail = central + end_records(
        entry_count=len(entries), cd_offset=cd_offset, cd_size=len(central)
    )
    return Layout(
        entries=tuple(entries),
        placements=tuple(placements),
        central_directory_offset=cd_offset,
        tail=tail,
    )


def archive_size(entries: list[ZipEntry]) -> int:
    """Total archive size without materialising anything but headers."""
    return build_layout(entries).total_size


# ---------------------------------------------------------------------------
# Multipart part plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Literal:
    """Bytes the archive owns (headers, central directory)."""

    data: bytes

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class SourceRange:
    """``[start, end)`` of entry ``entry_index``'s source bytes."""

    entry_index: int
    start: int
    end: int

    @property
    def size(self) -> int:
        return self.end - self.start


@dataclass(frozen=True)
class Part:
    """One S3 multipart part.

    ``copy`` parts hold exactly one :class:`SourceRange` and are written with
    ``UploadPartCopy`` (S3-side, no bytes through compute). Other parts are assembled
    in memory from literals and ranged GETs and written with ``UploadPart``.
    """

    number: int
    segments: tuple[Literal | SourceRange, ...]
    copy: bool = False

    @property
    def size(self) -> int:
        return sum(segment.size for segment in self.segments)


@dataclass(frozen=True)
class PartPolicy:
    """Sizing knobs for :func:`plan_parts`."""

    #: An in-memory part is closed once it reaches this size.
    inline_target: int = 16 * 1024 * 1024
    #: A run of source bytes at least this long becomes copy parts instead of being read.
    copy_threshold: int = 16 * 1024 * 1024
    #: Preferred copy-part size; raised automatically to stay under 10,000 parts.
    copy_target: int = 512 * 1024 * 1024

    def __post_init__(self) -> None:
        if self.inline_target < S3_MIN_PART:
            raise ValueError("inline_target must be at least the S3 minimum part size")
        if self.copy_threshold < S3_MIN_PART:
            raise ValueError("copy_threshold must be at least the S3 minimum part size")


class TooManyPartsError(ValueError):
    """The archive cannot be expressed in S3's 10,000 parts with these entries."""


def _effective_copy_target(layout: Layout, policy: PartPolicy) -> int:
    # Leave headroom for inline parts (at most one per entry plus the tail).
    budget = max(1, S3_MAX_PARTS - len(layout.entries) - 2)
    needed = -(-layout.total_size // budget)
    return min(S3_MAX_PART, max(policy.copy_target, needed, S3_MIN_PART))


def plan_parts(layout: Layout, policy: PartPolicy | None = None) -> list[Part]:
    """Cut the archive byte stream into S3 multipart parts.

    The stream is ``header_0, body_0, header_1, body_1, …, tail``. A body run of at
    least ``copy_threshold`` bytes, with nothing pending in the current in-memory part,
    becomes copy parts. Whenever bytes are pending, enough of the next body is pulled in
    to bring the in-memory part to the 5 MiB minimum before the rest is copied. Every
    part but the last is therefore ≥ 5 MiB, and the bytes that pass through compute are
    the headers plus at most ``inline_target`` of each file.
    """
    policy = policy or PartPolicy()
    copy_target = _effective_copy_target(layout, policy)
    parts: list[Part] = []
    pending: list[Literal | SourceRange] = []
    pending_size = 0

    def flush() -> None:
        nonlocal pending, pending_size
        if pending:
            parts.append(Part(number=len(parts) + 1, segments=tuple(pending)))
            pending = []
            pending_size = 0

    def add(segment: Literal | SourceRange) -> None:
        nonlocal pending_size
        pending.append(segment)
        pending_size += segment.size

    for entry, placement in zip(layout.entries, layout.placements, strict=True):
        add(Literal(placement.header))
        position = 0
        remaining = entry.size
        while remaining > 0:
            if pending_size == 0 and remaining >= policy.copy_threshold:
                chunk = min(remaining, copy_target)
                # Never leave a sub-minimum tail when a slightly larger copy can absorb it
                # and still stay a legal part.
                tail = remaining - chunk
                if 0 < tail < S3_MIN_PART and chunk + tail <= S3_MAX_PART:
                    chunk += tail
                parts.append(
                    Part(
                        number=len(parts) + 1,
                        segments=(SourceRange(placement.index, position, position + chunk),),
                        copy=True,
                    )
                )
                position += chunk
                remaining -= chunk
                continue

            need_for_minimum = max(0, S3_MIN_PART - pending_size)
            if need_for_minimum and remaining - need_for_minimum >= policy.copy_threshold:
                take = need_for_minimum
            else:
                take = min(remaining, max(1, policy.inline_target - pending_size))
            add(SourceRange(placement.index, position, position + take))
            position += take
            remaining -= take
            if pending_size >= policy.inline_target or (
                pending_size >= S3_MIN_PART and remaining >= policy.copy_threshold
            ):
                flush()

    add(Literal(layout.tail))
    flush()

    if len(parts) > S3_MAX_PARTS:
        raise TooManyPartsError(
            f"archive needs {len(parts)} parts; S3 allows at most {S3_MAX_PARTS}"
        )
    return parts


def _entry_footprint(entry: ZipEntry, offset: int) -> int:
    """Bytes ``entry`` adds to an archive when its local header lands at ``offset``."""
    return (
        len(local_header(entry, offset=offset))
        + entry.size
        + len(central_header(entry, offset=offset))
    )


#: Largest end-record block (ZIP64 EOCD + locator + EOCD).
_MAX_END_RECORDS = 56 + 20 + 22


def split_into_volumes(
    entries: list[ZipEntry], *, max_archive_bytes: int
) -> tuple[list[list[ZipEntry]], list[ZipEntry]]:
    """Greedily pack entries into independent archives no larger than ``max_archive_bytes``.

    A browser download is ONE GET, and a single S3 GET returns at most 5 TB, so an
    archive larger than that cannot be downloaded by a browser no matter how it is
    built. Each volume is a complete, standalone zip. Returns ``(volumes, too_large)``
    where ``too_large`` are entries that do not fit in any archive on their own.

    Sizes are accumulated incrementally (header + body + central record per entry, plus
    the largest possible end records), so packing is linear in the entry count.
    """
    volumes: list[list[ZipEntry]] = []
    current: list[ZipEntry] = []
    used = 0
    too_large: list[ZipEntry] = []
    for entry in entries:
        if _entry_footprint(entry, 0) + _MAX_END_RECORDS > max_archive_bytes:
            too_large.append(entry)
            continue
        footprint = _entry_footprint(entry, used)
        if current and used + footprint + _MAX_END_RECORDS > max_archive_bytes:
            volumes.append(current)
            current = []
            used = 0
            footprint = _entry_footprint(entry, 0)
        current.append(entry)
        used += footprint
    if current:
        volumes.append(current)
    return volumes, too_large

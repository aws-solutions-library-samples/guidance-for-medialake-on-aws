"""Deterministic zip layout: real archives open, CRCs combine, parts obey S3's rules."""

from __future__ import annotations

import io
import os
import random
import struct
import zipfile
import zlib

import pytest
from domain.zip_layout import (
    S3_MAX_PART,
    S3_MAX_PARTS,
    S3_MIN_PART,
    Literal,
    PartPolicy,
    SourceRange,
    ZipEntry,
    archive_size,
    build_layout,
    central_header,
    combine_range_crcs,
    crc32_combine,
    end_records,
    local_header,
    plan_parts,
    split_into_volumes,
)

MiB = 1024 * 1024
GiB = 1024 * MiB


def _assemble(
    entries: list[ZipEntry], sources: list[bytes], policy: PartPolicy | None = None
) -> bytes:
    """Execute a part plan in memory exactly as the workers do."""
    layout = build_layout(entries)
    out = []
    for part in plan_parts(layout, policy):
        for segment in part.segments:
            if isinstance(segment, Literal):
                out.append(segment.data)
            else:
                out.append(sources[segment.entry_index][segment.start : segment.end])
    data = b"".join(out)
    assert len(data) == layout.total_size
    return data


def _entry(name: str, data: bytes) -> ZipEntry:
    return ZipEntry(
        name=name,
        size=len(data),
        crc32=zlib.crc32(data) & 0xFFFFFFFF,
        mtime=(2026, 11, 2, 19, 30, 10),
    )


class TestCrcCombine:
    def test_matches_zlib_over_random_splits(self) -> None:
        rng = random.Random(7)
        data = os.urandom(200_000)
        expected = zlib.crc32(data) & 0xFFFFFFFF
        for _ in range(25):
            cuts = sorted(rng.sample(range(1, len(data)), 4))
            bounds = [0, *cuts, len(data)]
            ranges = [
                (zlib.crc32(data[a:b]) & 0xFFFFFFFF, b - a)
                for a, b in zip(bounds, bounds[1:], strict=False)
            ]
            assert combine_range_crcs(ranges) == expected

    def test_empty_second_range_is_identity(self) -> None:
        assert crc32_combine(0x1234ABCD, 0, 0) == 0x1234ABCD

    def test_empty_file(self) -> None:
        assert combine_range_crcs([]) == zlib.crc32(b"") & 0xFFFFFFFF


class TestRealArchives:
    def test_small_files_open_and_verify(self) -> None:
        sources = [b"hello world", os.urandom(3000), b""]
        entries = [
            _entry("a.txt", sources[0]),
            _entry("dir/b.bin", sources[1]),
            _entry("empty.dat", sources[2]),
        ]
        data = _assemble(entries, sources)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            assert zf.testzip() is None
            assert zf.namelist() == ["a.txt", "dir/b.bin", "empty.dat"]
            assert zf.read("dir/b.bin") == sources[1]
            info = zf.getinfo("a.txt")
            assert info.compress_type == zipfile.ZIP_STORED
            assert info.date_time == (2026, 11, 2, 19, 30, 10)

    def test_unicode_names_use_the_utf8_flag(self) -> None:
        sources = [b"x"]
        data = _assemble([_entry("Café — 日本.mov", sources[0])], sources)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            assert zf.namelist() == ["Café — 日本.mov"]
            assert zf.getinfo("Café — 日本.mov").flag_bits & 0x0800

    def test_multi_part_archive_with_copy_parts_round_trips(self) -> None:
        """Files big enough to become UploadPartCopy parts still produce a valid zip."""
        sources = [os.urandom(40 * MiB), os.urandom(7 * MiB), b"tail", os.urandom(21 * MiB)]
        entries = [_entry(f"f{i}.bin", s) for i, s in enumerate(sources)]
        layout = build_layout(entries)
        parts = plan_parts(layout)
        assert any(p.copy for p in parts), "the 40 MiB body should be copied server-side"
        data = _assemble(entries, sources)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            assert zf.testzip() is None
            for i, src in enumerate(sources):
                assert zf.read(f"f{i}.bin") == src


def _assert_legal(parts, total: int) -> None:
    assert len(parts) <= S3_MAX_PARTS
    assert [p.number for p in parts] == list(range(1, len(parts) + 1))
    for part in parts[:-1]:
        assert S3_MIN_PART <= part.size <= S3_MAX_PART, part
    assert parts[-1].size <= S3_MAX_PART
    assert sum(p.size for p in parts) == total
    for part in parts:
        if part.copy:
            assert len(part.segments) == 1 and isinstance(part.segments[0], SourceRange)


class TestPartPlanInvariants:
    @pytest.mark.parametrize(
        "sizes",
        [
            [1],
            [5 * MiB],
            [5 * MiB + 1, 3, 16 * MiB, 17 * MiB],
            [300 * GiB],
            [6 * MiB] * 50,
            [1 * MiB] * 2000,
            [12 * GiB, 1, 2 * GiB, 9 * MiB, 4 * GiB + 17],
        ],
    )
    def test_every_part_is_legal_and_coverage_is_exact(self, sizes: list[int]) -> None:
        entries = [ZipEntry(name=f"f{i}", size=s, crc32=0) for i, s in enumerate(sizes)]
        layout = build_layout(entries)
        _assert_legal(plan_parts(layout), layout.total_size)

    def test_large_file_bytes_mostly_bypass_compute(self) -> None:
        entries = [ZipEntry(name="huge.mxf", size=200 * GiB, crc32=0)]
        parts = plan_parts(build_layout(entries))
        inline = sum(p.size for p in parts if not p.copy)
        assert inline < 32 * MiB

    def test_part_count_stays_under_the_s3_cap_for_a_very_large_file(self) -> None:
        entries = [ZipEntry(name="x", size=40 * 1024 * GiB, crc32=0)]  # 40 TiB
        layout = build_layout(entries)
        parts = plan_parts(layout)
        _assert_legal(parts, layout.total_size)

    def test_policy_rejects_sub_minimum_inline_target(self) -> None:
        with pytest.raises(ValueError):
            PartPolicy(inline_target=1 * MiB)


class TestZip64Records:
    def test_large_entry_uses_zip64_extra_in_both_headers(self) -> None:
        entry = ZipEntry(name="big", size=5 * GiB, crc32=1)
        local = local_header(entry, offset=0)
        assert struct.unpack_from("<I", local, 18)[0] == 0xFFFFFFFF
        assert struct.unpack_from("<HH", local, 30 + 3) == (0x0001, 16)
        central = central_header(entry, offset=6 * GiB)
        assert struct.unpack_from("<I", central, 42)[0] == 0xFFFFFFFF  # offset marker
        # extra: id, size=24 (uncompressed + compressed + offset)
        assert struct.unpack_from("<HH", central, 46 + 3) == (0x0001, 24)

    def test_end_records_switch_to_zip64_only_when_needed(self) -> None:
        small = end_records(entry_count=3, cd_offset=100, cd_size=50)
        assert len(small) == 22
        big = end_records(entry_count=3, cd_offset=5 * GiB, cd_size=50)
        assert struct.unpack_from("<I", big, 0)[0] == 0x06064B50
        assert len(big) == 56 + 20 + 22

    def test_archive_size_matches_layout(self) -> None:
        entries = [ZipEntry(name=f"n{i}", size=i * 1000, crc32=0) for i in range(10)]
        assert archive_size(entries) == build_layout(entries).total_size


class TestVolumes:
    def test_entries_pack_into_volumes_under_the_cap(self) -> None:
        entries = [ZipEntry(name=f"f{i}", size=40 * MiB, crc32=0) for i in range(10)]
        volumes, too_large = split_into_volumes(entries, max_archive_bytes=100 * MiB)
        assert not too_large
        assert [len(v) for v in volumes] == [2, 2, 2, 2, 2]
        for vol in volumes:
            assert archive_size(vol) <= 100 * MiB

    def test_a_file_bigger_than_any_archive_is_reported(self) -> None:
        entries = [
            ZipEntry(name="huge", size=200 * MiB, crc32=0),
            ZipEntry(name="ok", size=1, crc32=0),
        ]
        volumes, too_large = split_into_volumes(entries, max_archive_bytes=100 * MiB)
        assert [e.name for e in too_large] == ["huge"]
        assert [[e.name for e in v] for v in volumes] == [["ok"]]

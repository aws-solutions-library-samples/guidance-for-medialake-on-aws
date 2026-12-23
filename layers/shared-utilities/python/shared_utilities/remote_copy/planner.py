"""Part-size planning for S3 uploads."""

from __future__ import annotations

from dataclasses import dataclass

MIB = 1024 * 1024
GIB = 1024 * MIB

S3_MAX_PARTS = 10_000
#: The most parts a plan uses. Below S3's own limit so that the ledger row, which holds one
#: packed record per part (with a CRC for a CRC32C source), stays well under DynamoDB's
#: 400 KB row cap: 8,192 parts measure under 400,000 bytes, 10,000 would not.
MAX_PARTS = 8_192
S3_MIN_PART_SIZE = 5 * MIB
S3_MAX_PART_SIZE = 5 * GIB
DEFAULT_PART_SIZE = 128 * MIB


@dataclass(frozen=True)
class CopyPlan:
    size: int
    part_size: int
    part_count: int  # 0 means a single PutObject

    @property
    def multipart(self) -> bool:
        return self.part_count > 0

    def part_range(self, number: int) -> tuple[int, int]:
        """Byte range [start, end) of part ``number`` (1-based)."""
        if not 1 <= number <= self.part_count:
            raise ValueError(f"part {number} outside 1..{self.part_count}")
        start = (number - 1) * self.part_size
        return start, min(start + self.part_size, self.size)


def plan_copy(size: int, part_size: int = DEFAULT_PART_SIZE) -> CopyPlan:
    """Single PutObject below one part; otherwise multipart.

    The part size is raised (in whole MiB) until the file fits ``MAX_PARTS`` (8,192) parts.
    1 TiB fits at the 128 MiB default (8,192 parts). Raises ValueError for a part size S3
    refuses or a file too large for 8,192 parts of 5 GiB.
    """
    if size < 0:
        raise ValueError("size must not be negative")
    if not S3_MIN_PART_SIZE <= part_size <= S3_MAX_PART_SIZE:
        raise ValueError("part_size must be between 5 MiB and 5 GiB")
    if size < part_size:
        return CopyPlan(size=size, part_size=part_size, part_count=0)
    needed = -(-size // MAX_PARTS)
    if needed > part_size:
        part_size = -(-needed // MIB) * MIB
    if part_size > S3_MAX_PART_SIZE:
        raise ValueError("file too large for 8,192 parts of at most 5 GiB")
    return CopyPlan(size=size, part_size=part_size, part_count=-(-size // part_size))

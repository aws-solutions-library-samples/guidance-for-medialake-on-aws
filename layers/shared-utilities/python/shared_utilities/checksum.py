"""A source system's checksum of a file: which algorithm, and the value.

Pure Python. ``Checksum`` is re-exported by ``remote_copy.source`` (the byte-source
interface) and used by ``source_copy_tags`` (the copy tag contract), so it lives in a module
that imports neither.

Values: ``sha1`` and ``md5`` are lowercase hex digests (40 and 32 characters). ``crc32c`` is
the 8 lowercase hex characters of the big-endian 32-bit value.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

SHA1 = "sha1"
CRC32C = "crc32c"
MD5 = "md5"
ALGORITHMS: tuple[str, ...] = (SHA1, CRC32C, MD5)

_VALUE = {
    SHA1: re.compile(r"^[0-9a-f]{40}$"),
    CRC32C: re.compile(r"^[0-9a-f]{8}$"),
    MD5: re.compile(r"^[0-9a-f]{32}$"),
}


@dataclass(frozen=True)
class Checksum:
    algorithm: str  # sha1 | crc32c | md5
    value: str  # lowercase hex

    def is_valid(self) -> bool:
        """True when the algorithm is known and the value has its shape."""
        pattern = _VALUE.get(self.algorithm)
        return bool(pattern and isinstance(self.value, str) and pattern.match(self.value))

    def encode(self) -> str:
        """``{algorithm}:{value}``, the form a tag carries."""
        return f"{self.algorithm}:{self.value}"


def parse_checksum(text: object) -> Checksum | None:
    """The ``Checksum`` of an ``{algorithm}:{value}`` string, or ``None`` when it is not one
    or the value does not have the algorithm's shape."""
    if not isinstance(text, str) or text.count(":") != 1:
        return None
    algorithm, value = text.split(":")
    found = Checksum(algorithm, value)
    return found if found.is_valid() else None


# CRC-32C (Castagnoli), reflected polynomial 0x82F63B78.
def _make_table() -> tuple[int, ...]:
    table = []
    for i in range(256):
        crc = i
        for _ in range(8):
            crc = (crc >> 1) ^ 0x82F63B78 if crc & 1 else crc >> 1
        table.append(crc)
    return tuple(table)


_TABLE = _make_table()


def _crc32c_py(data: Any, crc: int = 0) -> int:
    crc ^= 0xFFFFFFFF
    table = _TABLE
    for byte in bytes(data):
        crc = table[(crc ^ byte) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


try:  # awscrt ships with the runtime image; tests may run without it
    from awscrt.checksums import crc32c as _crc32c
except ImportError:  # pragma: no cover - exercised where awscrt is absent
    _crc32c = _crc32c_py


def crc32c_update(data: Any, previous: int = 0) -> int:
    """CRC-32C of ``data`` continuing from ``previous`` (0 to start)."""
    return int(_crc32c(bytes(data) if isinstance(data, memoryview) else data, previous))


def _gf2_times(mat: tuple[int, ...], vec: int) -> int:
    """Multiply the 32x32 GF(2) matrix ``mat`` (one int per column) by the bit vector."""
    total = 0
    i = 0
    while vec:
        if vec & 1:
            total ^= mat[i]
        vec >>= 1
        i += 1
    return total


def _gf2_square(mat: tuple[int, ...]) -> tuple[int, ...]:
    return tuple(_gf2_times(mat, col) for col in mat)


def _shift_operators() -> list[tuple[int, ...]]:
    """``ops[k]`` advances a CRC over 2**k zero bytes."""
    odd = [0x82F63B78] + [1 << n for n in range(31)]  # one zero bit
    mat = _gf2_square(_gf2_square(tuple(odd)))  # 4 bits
    mat = _gf2_square(mat)  # 8 bits = one zero byte
    ops = [mat]
    for _ in range(63):
        ops.append(_gf2_square(ops[-1]))
    return ops


_SHIFT_OPS = _shift_operators()


def crc32c_combine(crc_a: int, crc_b: int, len_b: int) -> int:
    """CRC-32C of ``A + B`` from ``crc32c(A)``, ``crc32c(B)`` and ``len(B)``, without the
    bytes. O(log len_b). Same method as zlib's ``crc32_combine``, with the Castagnoli
    polynomial."""
    if len_b < 0:
        raise ValueError("len_b must not be negative")
    if len_b >= 1 << 64:
        raise ValueError("len_b too large")
    crc = crc_a & 0xFFFFFFFF
    k = 0
    while len_b:
        if len_b & 1:
            crc = _gf2_times(_SHIFT_OPS[k], crc)
        len_b >>= 1
        k += 1
    return crc ^ (crc_b & 0xFFFFFFFF)


class _Crc32cHasher:
    def __init__(self) -> None:
        self._crc = 0

    def update(self, data: Any) -> None:
        self._crc = crc32c_update(data, self._crc)

    def hexdigest(self) -> str:
        return f"{self._crc & 0xFFFFFFFF:08x}"


def new_hasher(algorithm: str) -> Any:
    """An object with ``update(bytes)`` and ``hexdigest()`` for the algorithm."""
    if algorithm == SHA1:
        # nosemgrep: insecure-hash-algorithm-sha1 -- compares with the source's own value
        return hashlib.sha1()
    if algorithm == MD5:
        # nosemgrep: insecure-hash-algorithm-md5 -- compares with the source's own value
        return hashlib.md5()
    if algorithm == CRC32C:
        return _Crc32cHasher()
    raise ValueError(f"unknown checksum algorithm: {algorithm}")


def digest_of(algorithm: str, data: Any) -> str:
    """The checksum value of ``data`` in one call."""
    hasher = new_hasher(algorithm)
    hasher.update(data)
    return hasher.hexdigest()

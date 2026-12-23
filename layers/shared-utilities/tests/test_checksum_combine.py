"""crc32c_combine: CRC-32C of a concatenation from the parts' CRCs and the last length."""

from __future__ import annotations

import os
import random
from itertools import pairwise

import pytest
from shared_utilities.checksum import crc32c_combine, crc32c_update


def _crc(data: bytes) -> int:
    return crc32c_update(data, 0)


def test_known_check_value():
    assert _crc(b"123456789") == 0xE3069283
    assert crc32c_combine(_crc(b"1234"), _crc(b"56789"), 5) == 0xE3069283


def test_random_splits_match_the_direct_crc():
    rng = random.Random(7)
    for _ in range(200):
        data = rng.randbytes(rng.randint(0, 600))
        cut = rng.randint(0, len(data))
        a, b = data[:cut], data[cut:]
        assert crc32c_combine(_crc(a), _crc(b), len(b)) == _crc(data)


def test_empty_parts():
    data = os.urandom(100)
    assert crc32c_combine(_crc(data), _crc(b""), 0) == _crc(data)
    assert crc32c_combine(_crc(b""), _crc(data), len(data)) == _crc(data)
    assert crc32c_combine(0, 0, 0) == 0


def test_many_parts_folded_in_order():
    rng = random.Random(11)
    parts = [rng.randbytes(rng.randint(0, 300)) for _ in range(40)]
    total = 0
    for part in parts:
        total = crc32c_combine(total, _crc(part), len(part))
    assert total == _crc(b"".join(parts))


def test_real_multi_part_buffers():
    big = os.urandom(3 * 1024 * 1024 + 17)
    cuts = [0, 1_000_000, 2_000_001, len(big)]
    total = 0
    for lo, hi in pairwise(cuts):
        total = crc32c_combine(total, _crc(big[lo:hi]), hi - lo)
    assert total == _crc(big)


@pytest.mark.parametrize("length", [2**32 - 1, 2**32, 2**32 + 1, 5 * 2**30, 2**40 + 3, 2**63])
def test_lengths_over_4_gib_are_associative(length):
    # With synthetic lengths there are no bytes: check the algebra instead. Combining in
    # either grouping gives one value, and a zero-length tail changes nothing.
    a, b, c = _crc(os.urandom(50)), _crc(os.urandom(70)), _crc(os.urandom(90))
    left = crc32c_combine(crc32c_combine(a, b, length), c, 90)
    right = crc32c_combine(a, crc32c_combine(b, c, 90), length + 90)
    assert left == right
    assert crc32c_combine(a, b, length) == crc32c_combine(a, b, length)
    assert crc32c_combine(a, 0, 0) == a


def test_shift_by_a_long_run_equals_shift_by_two_halves():
    a = _crc(os.urandom(64))
    half = 3 * 2**31 + 5
    once = crc32c_combine(a, 0, 2 * half)
    twice = crc32c_combine(crc32c_combine(a, 0, half), 0, half)
    assert once == twice


def test_shift_by_zero_bytes_matches_the_real_zero_run():
    data = os.urandom(40)
    zeros = bytes(70_000)
    assert crc32c_combine(_crc(data), _crc(zeros), len(zeros)) == _crc(data + zeros)


def test_negative_length_is_refused():
    with pytest.raises(ValueError):
        crc32c_combine(1, 2, -1)

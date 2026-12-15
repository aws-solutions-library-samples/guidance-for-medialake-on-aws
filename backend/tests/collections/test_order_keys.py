"""Fractional order keys: ordering, bounds, growth and the random suffix."""

from __future__ import annotations

import random

import pytest
from domain import order_keys as ok
from hypothesis import given, settings
from hypothesis import strategies as st


@st.composite
def key_lists(draw):
    """Sorted key lists built the only way callers can: by a sequence of inserts."""
    keys: list[str] = []
    for _ in range(draw(st.integers(1, 40))):
        position = draw(st.integers(0, len(keys)))
        before = keys[position - 1] if position else None
        after = keys[position] if position < len(keys) else None
        keys.insert(position, ok.key_between(before, after))
    return keys


def _insert_at(rng: random.Random, count: int, *, always_at: int | None = None) -> list[str]:
    keys: list[str] = []
    for _ in range(count):
        position = rng.randint(0, len(keys)) if always_at is None else min(always_at, len(keys))
        before = keys[position - 1] if position else None
        after = keys[position] if position < len(keys) else None
        keys.insert(position, ok.key_between(before, after))
    return keys


class TestKeyBetween:
    def test_first_key(self):
        assert ok.key_between(None, None) == "a0"

    def test_append_prepend_and_middle(self):
        first = ok.key_after(None)
        second = ok.key_after(first)
        before = ok.key_between(None, first)
        middle = ok.key_between(first, second)
        assert before < first < middle < second

    def test_known_values(self):
        assert ok.key_between("a0", "a1") == "a0V"
        assert ok.key_between("a0", None) == "a1"
        assert ok.key_between(None, "a0") == "Zz"

    def test_rejects_unordered_and_equal_bounds(self):
        with pytest.raises(ok.OrderKeyError):
            ok.key_between("a1", "a0")
        with pytest.raises(ok.OrderKeyError):
            ok.key_between("a0", "a0")

    @pytest.mark.parametrize("bad", ["", "a", "a00", "!x", ok.SMALLEST_INTEGER, "a0 "])
    def test_rejects_malformed_keys(self, bad):
        with pytest.raises(ok.OrderKeyError):
            ok.validate(bad)

    def test_every_issued_key_is_valid(self):
        for key in _insert_at(random.Random(1), 300):
            ok.validate(key)

    @settings(max_examples=200, deadline=None)
    @given(key_lists())
    def test_random_inserts_keep_strict_order(self, keys):
        assert keys == sorted(keys)
        assert len(set(keys)) == len(keys)

    @settings(max_examples=200, deadline=None)
    @given(key_lists(), st.integers(0, 40))
    def test_a_key_between_any_adjacent_pair_sorts_between(self, keys, index):
        index %= len(keys)
        low = keys[index]
        high = keys[index + 1] if index + 1 < len(keys) else None
        new = ok.key_between(low, high)
        assert new > low
        assert high is None or new < high
        ok.validate(new)

    @settings(max_examples=100, deadline=None)
    @given(key_lists())
    def test_a_key_before_the_first_sorts_first(self, keys):
        new = ok.key_between(None, keys[0])
        assert new < keys[0]
        ok.validate(new)


class TestGrowth:
    def test_appending_grows_logarithmically(self):
        last = None
        for _ in range(20_000):
            last = ok.key_after(last)
        assert len(last) <= 5
        assert not ok.needs_rebalance(last)

    def test_prepending_grows_logarithmically(self):
        first = None
        for _ in range(5_000):
            first = ok.key_between(None, first)
        assert len(first) <= 5

    def test_repeated_insertion_at_one_spot_stays_ordered_but_grows(self):
        keys = _insert_at(random.Random(0), 400, always_at=1)
        assert keys == sorted(keys)
        assert max(map(len, keys)) > 50

    def test_needs_rebalance_threshold(self):
        assert not ok.needs_rebalance("a" * ok.MAX_KEY_LENGTH)
        assert ok.needs_rebalance("a" * (ok.MAX_KEY_LENGTH + 1))

    @settings(max_examples=50, deadline=None)
    @given(st.integers(1, 80))
    def test_appends_are_strictly_increasing(self, count):
        last = None
        for _ in range(count):
            new = ok.key_after(last)
            assert last is None or new > last
            last = new


class TestRandomSuffix:
    def test_suffix_extends_the_key_and_sorts_after_it(self):
        key = ok.key_after("a0")
        suffixed = ok.with_random_suffix(key)
        assert suffixed.startswith(key)
        assert suffixed > key
        assert len(suffixed) == len(key) + ok.SUFFIX_LENGTH
        ok.validate(suffixed)

    def test_suffix_never_ends_in_zero(self):
        for seed in range(200):
            rng = random.Random(seed)
            assert not ok.with_random_suffix("a0", randbelow=rng.randrange).endswith("0")

    def test_two_appends_after_the_same_last_key_differ(self):
        keys = {ok.with_random_suffix(ok.key_after("a0")) for _ in range(100)}
        assert len(keys) == 100

    def test_suffix_that_would_pass_the_upper_bound_is_dropped(self):
        assert ok.with_random_suffix("a0", upper="a01", randbelow=lambda n: n - 1) == "a0"

    @settings(max_examples=200, deadline=None)
    @given(key_lists(), st.integers(0, 40), st.integers(0, 2**32))
    def test_randomised_key_stays_strictly_between_neighbours(self, keys, index, seed):
        index %= len(keys)
        low = keys[index]
        high = keys[index + 1] if index + 1 < len(keys) else None
        rng = random.Random(seed)
        new = ok.key_between_randomized(low, high, randbelow=rng.randrange)
        assert new > low
        assert high is None or new < high
        ok.validate(new)


class TestTimeOrderedKeys:
    def test_a_later_time_sorts_after_an_earlier_one_whatever_the_suffix(self):
        low = ok.key_for_time(1_700_000_000_000, randbelow=lambda n: n - 1)
        high = ok.key_for_time(1_700_000_000_001, randbelow=lambda n: 1)
        assert low < high

    def test_the_keys_are_valid_and_sort_by_time(self):
        rng = random.Random(7)
        times = sorted(rng.randrange(1_600_000_000_000, 3_500_000_000_000) for _ in range(200))
        keys = [ok.key_for_time(t, randbelow=rng.randrange) for t in times]
        for key in keys:
            ok.validate(key)
        assert keys == sorted(keys)

    def test_the_same_millisecond_gets_distinct_keys(self):
        keys = {ok.key_for_time(1_700_000_000_000) for _ in range(50)}
        assert len(keys) > 1

    def test_the_key_sorts_after_hand_made_first_keys(self):
        first = ok.key_after(None)
        appended = ok.key_after(ok.key_after(first))
        assert max(first, appended) < ok.key_for_time(1_700_000_000_000)

    def test_a_hand_made_append_goes_after_a_time_key(self):
        key = ok.key_for_time(1_700_000_000_000)
        after = ok.key_after(key)
        assert key < after
        ok.validate(after)

    def test_a_time_that_does_not_fit_is_refused(self):
        with pytest.raises(ok.OrderKeyError):
            ok.key_for_time(-1)
        with pytest.raises(ok.OrderKeyError):
            ok.key_for_time(ok.BASE**ok.TIME_DIGITS)


class TestEvenlySpaced:
    def test_ascending_valid_and_short(self):
        keys = ok.evenly_spaced(5000)
        assert keys == sorted(keys) and len(set(keys)) == 5000
        for key in keys:
            ok.validate(key)
        assert max(len(k) for k in keys) <= 5

    def test_there_is_always_room_between_neighbours(self):
        a, b = ok.evenly_spaced(2)
        assert a < ok.key_between(a, b) < b

    def test_empty(self):
        assert ok.evenly_spaced(0) == []

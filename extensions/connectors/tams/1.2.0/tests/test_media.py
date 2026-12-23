"""Bit-rate units: TAMS declares kbit/s; some stores write bits/s."""

from media import bits_per_second


def test_a_declared_rate_in_kbit_per_second_becomes_bits_per_second():
    assert bits_per_second(6000) == 6_000_000


def test_a_store_writing_bits_per_second_is_taken_at_its_word():
    # The AWS reference store declares a 1080p feed as 5,929,880 (bits/s).
    assert bits_per_second(5_929_880) == 5_929_880


def test_no_declared_rate_is_no_bandwidth():
    assert bits_per_second(None) is None
    assert bits_per_second(0) is None

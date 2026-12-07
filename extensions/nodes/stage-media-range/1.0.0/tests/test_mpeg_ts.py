from __future__ import annotations

import pytest
from mpeg_ts import PACKET_SIZE, SYNC_BYTE, InvalidMpegTs, packet_count


def _packets(n: int) -> bytes:
    return (bytes([SYNC_BYTE]) + b"\x00" * (PACKET_SIZE - 1)) * n


def test_whole_packets_are_counted():
    assert packet_count(_packets(3)) == 3


@pytest.mark.parametrize(
    "data",
    [
        b"",
        _packets(2)[:-1],
        _packets(1) + b"<html>",
        b"\x00" * PACKET_SIZE,
        _packets(1) + b"\x46" + b"\x00" * (PACKET_SIZE - 1),
    ],
    ids=["empty", "partial-packet", "trailing-junk", "no-sync", "second-packet-unsynced"],
)
def test_anything_else_is_refused(data):
    with pytest.raises(InvalidMpegTs):
        packet_count(data)

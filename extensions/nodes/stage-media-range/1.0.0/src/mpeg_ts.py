"""Whole-packet MPEG-TS validation for a downloaded TAMS object.

A Segment object is handed to ffmpeg only when it is a whole number of 188-byte
packets, each opening with the 0x47 sync byte. That is the check the deleted
``tams-window-stage`` node made (and the reason it existed there): a truncated or
foreign object — an HTML error page behind a presigned URL, a partial upload — must
fail the window loudly instead of becoming a silent gap in the remux.

Only the sync byte is checked; PIDs and continuity counters are ffmpeg's business.
"""

from __future__ import annotations

PACKET_SIZE = 188
SYNC_BYTE = 0x47


class InvalidMpegTs(ValueError):
    """The object is not whole MPEG-TS packets."""


def packet_count(data: bytes) -> int:
    """The number of packets in ``data``; raises :class:`InvalidMpegTs` otherwise."""
    if not data:
        raise InvalidMpegTs("no packets")
    if len(data) % PACKET_SIZE:
        raise InvalidMpegTs(
            f"{len(data)} bytes is not a whole number of {PACKET_SIZE}-byte packets"
        )
    count = len(data) // PACKET_SIZE
    # Every 188th byte, sliced in C: a 60 MB object is checked in milliseconds.
    if data[::PACKET_SIZE].count(SYNC_BYTE) != count:
        raise InvalidMpegTs("a packet is missing its sync byte")
    return count

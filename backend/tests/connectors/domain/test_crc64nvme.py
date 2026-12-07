"""CRC64NVME streaming digest."""

from __future__ import annotations

import base64

from connectors.domain.crc64nvme import crc64nvme_available, crc64nvme_base64


def _fake_crc(data: bytes, previous: int) -> int:
    """Deterministic stand-in for awscrt.crc64nvme (accumulates byte-sum), for testing
    the streaming accumulation + base64 encoding without the native library."""
    return (previous + sum(data)) & 0xFFFFFFFFFFFFFFFF


class TestAvailability:
    def test_injected_fn_is_available(self):
        assert crc64nvme_available(_fake_crc) is True

    def test_no_fn_returns_none_when_crt_absent(self):
        # In this environment awscrt is not installed → no default implementation.
        if not crc64nvme_available():
            assert crc64nvme_base64([b"abc"]) is None


class TestStreamingCompute:
    def test_chunked_accumulation_matches_single_pass(self):
        data = b"the quick brown fox"
        one = crc64nvme_base64([data], crc_fn=_fake_crc)
        many = crc64nvme_base64([b"the quick ", b"brown fox"], crc_fn=_fake_crc)
        assert one == many

    def test_output_is_base64_of_8_byte_bigendian(self):
        # _fake_crc over b"\x01\x02" from crc=0 → 3.
        out = crc64nvme_base64([b"\x01\x02"], crc_fn=_fake_crc)
        assert out == base64.b64encode((3).to_bytes(8, "big")).decode()

    def test_empty_chunks_are_skipped(self):
        assert crc64nvme_base64([b"", b"\x01", b""], crc_fn=_fake_crc) == crc64nvme_base64(
            [b"\x01"], crc_fn=_fake_crc
        )

    def test_empty_stream_encodes_zero(self):
        assert (
            crc64nvme_base64([], crc_fn=_fake_crc)
            == base64.b64encode((0).to_bytes(8, "big")).decode()
        )

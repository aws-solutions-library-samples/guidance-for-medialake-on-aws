"""CRC64NVME digest computation — the async generate-on-absent path.

S3 exposes an object's native ``ChecksumCRC64NVME`` (base64) via ``GetObjectAttributes``.
When it is absent, the digest is computed here by streaming the object in chunks. We use the
**AWS CRT** implementation (``awscrt.checksums.crc64nvme``) so the computed value matches S3's
native checksum exactly — a hand-rolled polynomial risks a subtly-wrong value that would
corrupt dedup. If AWS CRT is unavailable at runtime the functions return ``None`` (graceful:
the object simply stays hashless — a wrong value is never produced).

Pure/streaming — the caller supplies the byte-chunk iterable (e.g. an S3 ``StreamingBody``),
so this never holds the whole object in memory (chunked streaming, heavy-profile safe).
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Iterable

try:  # AWS CRT ships the canonical CRC64NVME; present in the Lambda runtime.
    from awscrt import checksums as _crt_checksums
except Exception:  # pragma: no cover - awscrt not importable in this environment
    _crt_checksums = None


def crc64nvme_available(crc_fn: Callable[[bytes, int], int] | None = None) -> bool:
    """True if a CRC64NVME implementation is available (AWS CRT, or an injected one)."""
    if crc_fn is not None:
        return True
    return _crt_checksums is not None and hasattr(_crt_checksums, "crc64nvme")


def crc64nvme_base64(
    chunks: Iterable[bytes],
    *,
    crc_fn: Callable[[bytes, int], int] | None = None,
) -> str | None:
    """Compute the base64-encoded CRC64NVME over a stream of byte chunks.

    Matches S3's ``ChecksumCRC64NVME`` format (base64 of the 8-byte big-endian digest).
    Returns ``None`` when no CRC64NVME implementation is available. ``crc_fn`` (``(data,
    previous) -> int``) is injectable for testing; it defaults to ``awscrt`` at runtime.
    """
    fn = crc_fn
    if fn is None:
        if not crc64nvme_available():
            return None
        fn = _crt_checksums.crc64nvme  # type: ignore[union-attr]

    crc = 0
    for chunk in chunks:
        if chunk:
            crc = fn(chunk, crc)
    return base64.b64encode(crc.to_bytes(8, "big")).decode("ascii")


def crc64nvme_function() -> Callable[[bytes, int], int] | None:
    """The CRT ``(data, previous) -> crc`` function, or ``None`` when it is unavailable.

    Feeding each chunk the previous value gives the digest of the whole stream, so a
    computation can stop after any chunk and resume later from ``(offset, crc)``: the
    object's size never has to fit one invocation.
    """
    if not crc64nvme_available():
        return None
    return _crt_checksums.crc64nvme  # type: ignore[union-attr]


def crc64nvme_encode(crc: int) -> str:
    """S3's ``ChecksumCRC64NVME`` form of a running CRC: base64 of 8 big-endian bytes."""
    return base64.b64encode(int(crc).to_bytes(8, "big")).decode("ascii")

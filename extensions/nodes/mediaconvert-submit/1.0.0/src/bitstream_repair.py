"""Repair an H.264 picture parameter set MediaConvert refuses to decode (2.8.1 to 2.8.3).

**The defect.** Some Blackmagic Design AVC encodes (``encoder=Blackmagic Design AVC``, brand
``iso4``) store a PPS in the MP4 ``avcC`` box whose RBSP has two zero bits between the last base
field (``redundant_pic_cnt_present_flag``) and the stop bit. A conforming reader sees "more RBSP
data", reads ``transform_8x8_mode_flag = 0`` and ``pic_scaling_matrix_present_flag = 0``, and then
reads the stop bit itself as ``second_chroma_qp_index_offset`` (ue ``1`` = 0), leaving no stop bit.
ffmpeg tolerates it. MediaConvert fails every job on such a file in seconds with error 1060
"Decoder closed. No pictures decoded". On a set of festival concert linecuts that was 72 of 72
files from that encoder, and no file from any other.

**The repair.** Set the bit after the one consumed as ``second_chroma_qp_index_offset``, so that
bit becomes the stop bit. The PPS keeps its length and every field keeps its value. It is only
applied when that is provably true: no slice groups, ``transform_8x8_mode_flag = 0``, no scaling
matrix, ``chroma_qp_index_offset = 0`` (so the explicit ``second_chroma_qp_index_offset = 0``
equals the value a decoder infers when the extension is absent), no emulation-prevention bytes,
and a zero bit to set. Verified on a real file: the patched copy decodes to byte-identical frames
in ffmpeg and MediaConvert completes it.

**Where the bytes go.** The original is never modified. The repaired copy is assembled in the
pipeline data bucket with a multipart upload whose parts are server-side copies of the source,
except one small part around each patched byte, so a 6 GB file uploads a few MiB. The copy is
tagged :data:`TRANSIENT_TAG`, and the bucket's ``ExpireTransientWorkingCopies`` lifecycle rule
removes it after two days (2.8.2). A node role may tag objects in that bucket but not delete
them, so 2.8.1's delete from the completion leg was refused and left each copy for 90 days.

Detection costs a few ranged GETs of box headers and one read of ``moov`` (about 3 MB for an
hour-long file). Anything unexpected while detecting means "no repair", never a failed job.
"""

from __future__ import annotations

import struct
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

__all__ = [
    "Patch",
    "RepairPlan",
    "TRANSIENT_TAG",
    "find_pps_patches",
    "plan_parts",
    "repair_pps",
    "write_repaired_copy",
]

#: Container boxes walked on the way to ``stsd``.
_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}
#: Visual sample entries whose children may hold an ``avcC``.
_AVC_ENTRIES = {b"avc1", b"avc3"}
#: Bytes of VisualSampleEntry fields between the box header and its child boxes.
_VISUAL_ENTRY_FIELDS = 78
#: ``moov`` larger than this is not read; a repair is skipped rather than risk the memory.
MAX_MOOV_BYTES = 64 * 1024 * 1024
#: Top-level boxes inspected before giving up on finding ``moov``.
_MAX_TOP_LEVEL_BOXES = 64

#: Object tag the pipeline data bucket's ``ExpireTransientWorkingCopies`` rule expires on
#: (``infra/constructs/data/pipeline_data_bucket.py``). The two must match.
TRANSIENT_TAG = ("medialake:transient", "true")

#: S3 multipart limits: every part but the last is at least 5 MiB.
MIN_PART = 5 * 1024 * 1024
#: Server-side copy parts. 512 MiB keeps a 25 GiB file at 50 parts.
COPY_PART = 512 * 1024 * 1024
#: Size of the uploaded part that carries a patched byte.
PATCH_WINDOW = 8 * 1024 * 1024
_COPY_THREADS = 16


@dataclass(frozen=True)
class Patch:
    """One byte to change in the source, by absolute file offset."""

    offset: int
    old: int
    new: int


@dataclass
class RepairPlan:
    """What a source needs: the byte patches, and why (for the journal)."""

    patches: list[Patch] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    @property
    def needed(self) -> bool:
        return bool(self.patches)


# ---------------------------------------------------------------------------
# PPS bit parsing
# ---------------------------------------------------------------------------


class _Bits:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0
        self.size = len(data) * 8

    def u(self, n: int) -> int:
        value = 0
        for _ in range(n):
            if self.pos >= self.size:
                raise ValueError("read past the end")
            byte = self.data[self.pos >> 3]
            value = (value << 1) | ((byte >> (7 - (self.pos & 7))) & 1)
            self.pos += 1
        return value

    def ue(self) -> int:
        zeros = 0
        while self.u(1) == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("ue too long")
        return (1 << zeros) - 1 + (self.u(zeros) if zeros else 0)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k % 2 else -(k // 2)


def _last_set_bit(data: bytes) -> int:
    for i in range(len(data) - 1, -1, -1):
        if data[i]:
            byte = data[i]
            for b in range(8):
                if byte & (1 << b):
                    return i * 8 + (7 - b)
    return -1


def repair_pps(nal: bytes) -> tuple[int, int] | None:
    """``(byte_index, new_byte)`` that fixes this PPS NAL, or ``None`` when it needs none.

    ``None`` also covers every PPS this function does not fully understand: it only repairs
    the one shape described in the module docstring.
    """
    if len(nal) < 2 or nal[0] & 0x1F != 8 or b"\x00\x00\x03" in nal:
        return None
    try:
        bits = _Bits(nal)
        bits.u(8)  # NAL header
        bits.ue()  # pic_parameter_set_id
        bits.ue()  # seq_parameter_set_id
        bits.u(1)  # entropy_coding_mode_flag
        bits.u(1)  # bottom_field_pic_order_in_frame_present_flag
        if bits.ue() != 0:  # num_slice_groups_minus1
            return None
        bits.ue()  # num_ref_idx_l0_default_active_minus1
        bits.ue()  # num_ref_idx_l1_default_active_minus1
        bits.u(1)  # weighted_pred_flag
        bits.u(2)  # weighted_bipred_idc
        bits.se()  # pic_init_qp_minus26
        bits.se()  # pic_init_qs_minus26
        chroma_qp_index_offset = bits.se()
        bits.u(3)  # deblocking / constrained_intra_pred / redundant_pic_cnt_present
        stop = _last_set_bit(nal)
        if stop <= bits.pos:
            return None  # no extension (well formed), or malformed in a way not handled
        transform_8x8 = bits.u(1)
        scaling = bits.u(1)
        second_start = bits.pos
        if transform_8x8 or scaling or chroma_qp_index_offset != 0:
            return None
        bits.se()  # second_chroma_qp_index_offset
        if bits.pos <= stop:
            return None  # a stop bit follows the extension: well formed
        # The extension's last field consumed the only set bit: it is the defect only when
        # that field is exactly the one-bit codeword "1" sitting on the stop bit.
        if second_start != stop:
            return None
    except ValueError:
        return None
    new_stop = stop + 1
    if new_stop >= len(nal) * 8:
        return None  # no zero bit left to become the stop bit
    index = new_stop >> 3
    return index, nal[index] | (0x80 >> (new_stop & 7))


# ---------------------------------------------------------------------------
# MP4 box walking
# ---------------------------------------------------------------------------


def _boxes(buf: bytes, start: int, end: int):
    """``(type, payload_start, box_end)`` for each box in ``buf[start:end]``."""
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack(">I4s", buf[pos : pos + 8])
        header = 8
        if size == 1:
            if pos + 16 > end:
                return
            size = struct.unpack(">Q", buf[pos + 8 : pos + 16])[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield kind, pos + header, pos + size
        pos += size


def _avcc_patches(moov: bytes, moov_offset: int, plan: RepairPlan) -> None:
    def walk(start: int, end: int) -> None:
        for kind, body, box_end in _boxes(moov, start, end):
            if kind in _CONTAINERS:
                walk(body, box_end)
            elif kind == b"stsd":
                for entry, entry_body, entry_end in _boxes(moov, body + 8, box_end):
                    if entry in _AVC_ENTRIES:
                        for child, child_body, child_end in _boxes(
                            moov, entry_body + _VISUAL_ENTRY_FIELDS, entry_end
                        ):
                            if child == b"avcC":
                                _scan_avcc(child_body, child_end)

    def _scan_avcc(start: int, end: int) -> None:
        pos = start + 5
        if pos >= end:
            return
        num_sps = moov[pos] & 0x1F
        pos += 1
        for _ in range(num_sps):
            length = struct.unpack(">H", moov[pos : pos + 2])[0]
            pos += 2 + length
        if pos >= end:
            return
        num_pps = moov[pos]
        pos += 1
        for _ in range(num_pps):
            length = struct.unpack(">H", moov[pos : pos + 2])[0]
            nal = moov[pos + 2 : pos + 2 + length]
            fix = repair_pps(nal)
            if fix is not None:
                index, new = fix
                at = pos + 2 + index
                plan.patches.append(Patch(moov_offset + at, moov[at], new))
                plan.reasons.append(
                    "avcC PPS has no rbsp_stop_one_bit after second_chroma_qp_index_offset"
                )
            pos += 2 + length

    walk(0, len(moov))


def find_pps_patches(client: Any, bucket: str, key: str, size: int) -> RepairPlan:
    """Locate ``moov`` with ranged reads and return the PPS patches it needs."""
    plan = RepairPlan()
    pos = 0
    for _ in range(_MAX_TOP_LEVEL_BOXES):
        if pos + 8 > size:
            return plan
        head = _range(client, bucket, key, pos, min(pos + 16, size))
        box_size, kind = struct.unpack(">I4s", head[:8])
        header = 8
        if box_size == 1:
            box_size = struct.unpack(">Q", head[8:16])[0]
            header = 16
        elif box_size == 0:
            box_size = size - pos
        if box_size < header:
            return plan
        if kind == b"moov":
            if box_size > MAX_MOOV_BYTES:
                return plan
            moov = _range(client, bucket, key, pos, pos + box_size)
            # Walk from the moov box itself so the container rule finds its children.
            _avcc_patches(moov, pos, plan)
            return plan
        pos += box_size
    return plan


def _range(client: Any, bucket: str, key: str, start: int, end: int) -> bytes:
    """Bytes ``[start, end)``."""
    response = client.get_object(Bucket=bucket, Key=key, Range=f"bytes={start}-{end - 1}")
    return response["Body"].read()


# ---------------------------------------------------------------------------
# Writing the repaired copy
# ---------------------------------------------------------------------------


def plan_parts(size: int, patch_offsets: list[int]) -> list[tuple[int, int, bool]]:
    """``(start, end, patched)`` parts covering ``[0, size)``.

    A patched part is a small window around patched bytes, uploaded; every other part is a
    server-side copy of at most :data:`COPY_PART`. Every part but the last is at least
    :data:`MIN_PART`, which S3 requires.
    """
    windows: list[list[int]] = []
    for offset in sorted(patch_offsets):
        start = max(0, offset - PATCH_WINDOW // 2)
        end = min(size, start + PATCH_WINDOW)
        start = max(0, end - PATCH_WINDOW)
        if windows and start <= windows[-1][1]:
            windows[-1][1] = max(windows[-1][1], end)
        else:
            windows.append([start, end])

    parts: list[list[Any]] = []
    cursor = 0
    for w_start, w_end in windows:
        while cursor < w_start:
            step = min(COPY_PART, w_start - cursor)
            parts.append([cursor, cursor + step, False])
            cursor += step
        parts.append([w_start, w_end, True])
        cursor = w_end
    while cursor < size:
        step = min(COPY_PART, size - cursor)
        parts.append([cursor, cursor + step, False])
        cursor += step

    # Every part but the last must be at least MIN_PART. An undersized part only appears
    # beside a patched window (the remainder before it) or as a window near the start, so it
    # is folded into a patched neighbour: that part is uploaded anyway and grows by under
    # MIN_PART, while a copy part is never turned into one that has to be downloaded.
    i = 0
    while i < len(parts) - 1:
        start, end, patched = parts[i]
        if end - start >= MIN_PART:
            i += 1
            continue
        nxt = parts[i + 1]
        prev = parts[i - 1] if i > 0 else None
        if nxt[2] or not patched:
            # Into the next part: a patched window, or (both copies) a copy part that stays
            # far under the 5 GiB copy limit.
            if not nxt[2] and prev is not None and prev[2]:
                prev[1] = end
            else:
                nxt[0] = start
            del parts[i]
            i = max(i - 1, 0)
        elif prev is not None and prev[2]:
            prev[1] = end
            del parts[i]
        else:
            # A patched window too small, followed by a copy part: take MIN_PART from it.
            take = min(nxt[1], start + MIN_PART)
            parts[i][1] = take
            nxt[0] = take
            if nxt[0] >= nxt[1]:
                del parts[i + 1]
            i += 1
    return [(int(s), int(e), bool(p)) for s, e, p in parts]


def write_repaired_copy(
    client: Any,
    *,
    source_bucket: str,
    source_key: str,
    size: int,
    patches: list[Patch],
    dest_bucket: str,
    dest_key: str,
    source_etag: str,
) -> None:
    """Assemble ``dest`` as ``source`` with ``patches`` applied. Aborts the upload on failure."""
    parts = plan_parts(size, [p.offset for p in patches])
    upload = client.create_multipart_upload(
        Bucket=dest_bucket,
        Key=dest_key,
        Metadata={
            # S3 user metadata must be ASCII and keys need not be (Cafe\u0301 Set.mp4).
            "repaired-from": quote(f"s3://{source_bucket}/{source_key}", safe="/:"),
            "source-etag": source_etag,
        },
        ContentType="video/mp4",
        Tagging=f"{TRANSIENT_TAG[0]}={TRANSIENT_TAG[1]}",
    )
    upload_id = upload["UploadId"]
    copy_source = {"Bucket": source_bucket, "Key": source_key}

    def one(numbered: tuple[int, tuple[int, int, bool]]) -> dict:
        number, (start, end, patched) = numbered
        if patched:
            body = bytearray(_range(client, source_bucket, source_key, start, end))
            for patch in patches:
                if start <= patch.offset < end:
                    if body[patch.offset - start] != patch.old:
                        raise RuntimeError(
                            f"source changed under the repair at offset {patch.offset}"
                        )
                    body[patch.offset - start] = patch.new
            response = client.upload_part(
                Bucket=dest_bucket,
                Key=dest_key,
                UploadId=upload_id,
                PartNumber=number,
                Body=bytes(body),
            )
            return {"PartNumber": number, "ETag": response["ETag"]}
        response = client.upload_part_copy(
            Bucket=dest_bucket,
            Key=dest_key,
            UploadId=upload_id,
            PartNumber=number,
            CopySource=copy_source,
            CopySourceRange=f"bytes={start}-{end - 1}",
            CopySourceIfMatch=source_etag,
        )
        return {"PartNumber": number, "ETag": response["CopyPartResult"]["ETag"]}

    try:
        with ThreadPoolExecutor(_COPY_THREADS) as pool:
            done = list(pool.map(one, enumerate(parts, start=1)))
        client.complete_multipart_upload(
            Bucket=dest_bucket,
            Key=dest_key,
            UploadId=upload_id,
            MultipartUpload={"Parts": sorted(done, key=lambda p: p["PartNumber"])},
        )
    except Exception:
        client.abort_multipart_upload(Bucket=dest_bucket, Key=dest_key, UploadId=upload_id)
        raise

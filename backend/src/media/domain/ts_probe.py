"""What an MPEG-TS segment's elementary streams are, read from its first bytes.

Used by the store preview (``routes.tams_preview``) for a muxed TAMS Flow that describes
none of its media (no codec, no ``essence_parameters``, no member Flows): Omakase needs a
video member with a frame rate to build its player, and such a Flow gives it nothing.

Pure Python over bytes the caller already holds (no I/O, no binaries):

* the PAT and the PMT, for each elementary stream's type and PID;
* an H.264 SPS, for the coded size (cropping applied) and the exact frame rate of its VUI
  timing, ``time_scale / (2 · num_units_in_tick)`` (``30000/1001`` for 29.97);
* an AAC ADTS header, for the sample rate and channels; an sync frame likewise.

**Nothing is guessed.** A value that cannot be read is left out; a stream whose type is
known but whose parameters are not is reported with ``codec`` only. HEVC is recognised
but its SPS is not parsed, so it carries no frame rate.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from math import gcd
from typing import Any

PACKET_SIZE = 188
SYNC_BYTE = 0x47

#: PMT ``stream_type`` → (essence, codec).
STREAM_TYPES: dict[int, tuple[str, str]] = {
    0x1B: ("video", "video/h264"),
    0x24: ("video", "video/h265"),
    0x0F: ("audio", "audio/aac"),
    0x81: ("audio", "audio/ac3"),
}

_ADTS_RATES = (
    96000,
    88200,
    64000,
    48000,
    44100,
    32000,
    24000,
    22050,
    16000,
    12000,
    11025,
    8000,
    7350,
)
_AC3_RATES = (48000, 44100, 32000)
_AC3_CHANNELS = (2, 1, 2, 3, 3, 4, 4, 5)  # acmod → full-band channels
#: How much elementary-stream payload is kept per stream: an SPS or an ADTS header sits in
#: the first access unit.
_MAX_ES_BYTES = 256 * 1024


@dataclass
class Stream:
    essence: str
    codec: str
    pid: int
    width: int | None = None
    height: int | None = None
    frame_rate: tuple[int, int] | None = None
    sample_rate: int | None = None
    channels: int | None = None

    def essence_parameters(self) -> dict[str, Any]:
        """The TAMS ``essence_parameters`` of what was read (nothing that was not)."""
        out: dict[str, Any] = {}
        if self.essence == "video":
            if self.width and self.height:
                out["frame_width"], out["frame_height"] = self.width, self.height
            if self.frame_rate:
                out["frame_rate"] = {
                    "numerator": self.frame_rate[0],
                    "denominator": self.frame_rate[1],
                }
        else:
            if self.sample_rate:
                out["sample_rate"] = self.sample_rate
            if self.channels:
                out["channels"] = self.channels
        return out


@dataclass
class Probe:
    streams: list[Stream] = field(default_factory=list)

    def first(self, essence: str) -> Stream | None:
        return next((s for s in self.streams if s.essence == essence), None)


class _Bits:
    """An MSB-first bit reader with Exp-Golomb codes (H.264 7.2, 9.1)."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def bit(self) -> int:
        byte = self.pos >> 3
        if byte >= len(self.data):
            raise ValueError("SPS truncated")
        value = (self.data[byte] >> (7 - (self.pos & 7))) & 1
        self.pos += 1
        return value

    def bits(self, n: int) -> int:
        value = 0
        for _ in range(n):
            value = (value << 1) | self.bit()
        return value

    def ue(self) -> int:
        zeros = 0
        while self.bit() == 0:
            zeros += 1
            if zeros > 31:
                raise ValueError("bad Exp-Golomb code")
        return (1 << zeros) - 1 + self.bits(zeros)

    def se(self) -> int:
        k = self.ue()
        return (k + 1) // 2 if k & 1 else -(k // 2)


def _unescape(nal: bytes) -> bytes:
    """Drop the emulation-prevention bytes (``00 00 03`` → ``00 00``)."""
    out = bytearray()
    zeros = 0
    for b in nal:
        if zeros >= 2 and b == 3:
            zeros = 0
            continue
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def _nal_units(es: bytes):
    i, n = 0, len(es)
    starts = []
    while i + 3 <= n:
        if es[i] == 0 and es[i + 1] == 0 and es[i + 2] == 1:
            starts.append(i + 3)
            i += 3
        else:
            i += 1
    for k, start in enumerate(starts):
        end = starts[k + 1] - 3 if k + 1 < len(starts) else n
        yield es[start:end].rstrip(b"\x00")


def _scaling_list(r: _Bits, size: int) -> None:
    last, nxt = 8, 8
    for _ in range(size):
        if nxt:
            nxt = (last + r.se() + 256) % 256
        last = nxt or last


def parse_h264_sps(nal: bytes) -> tuple[int | None, int | None, tuple[int, int] | None]:
    """``(width, height, frame_rate)`` of one SPS NAL (header byte included)."""
    r = _Bits(_unescape(nal[1:]))
    profile = r.bits(8)
    r.bits(16)  # constraint flags, level
    r.ue()  # seq_parameter_set_id
    chroma = 1
    if profile in (100, 110, 122, 244, 44, 83, 86, 118, 128, 138, 139, 134, 135):
        chroma = r.ue()
        if chroma == 3:
            r.bit()  # separate_colour_plane_flag
        r.ue()
        r.ue()  # bit depths
        r.bit()  # qpprime_y_zero_transform_bypass_flag
        if r.bit():  # seq_scaling_matrix_present_flag
            for i in range(8 if chroma != 3 else 12):
                if r.bit():
                    _scaling_list(r, 16 if i < 6 else 64)
    r.ue()  # log2_max_frame_num_minus4
    poc_type = r.ue()
    if poc_type == 0:
        r.ue()
    elif poc_type == 1:
        r.bit()
        r.se()
        r.se()
        for _ in range(r.ue()):
            r.se()
    r.ue()  # max_num_ref_frames
    r.bit()  # gaps_in_frame_num_value_allowed_flag
    mbs_w = r.ue() + 1
    map_units_h = r.ue() + 1
    frame_mbs_only = r.bit()
    if not frame_mbs_only:
        r.bit()  # mb_adaptive_frame_field_flag
    r.bit()  # direct_8x8_inference_flag
    width, height = mbs_w * 16, map_units_h * 16 * (2 - frame_mbs_only)
    if r.bit():  # frame_cropping_flag
        left, right, top, bottom = r.ue(), r.ue(), r.ue(), r.ue()
        crop_x = {0: 1, 1: 2, 2: 2, 3: 1}.get(chroma, 1)
        crop_y = ({0: 1, 1: 2, 2: 1, 3: 1}.get(chroma, 1)) * (2 - frame_mbs_only)
        width -= (left + right) * crop_x
        height -= (top + bottom) * crop_y
    frame_rate = None
    if r.bit():  # vui_parameters_present_flag
        if r.bit() and r.bits(8) == 255:  # aspect_ratio_info_present_flag, Extended_SAR
            r.bits(32)
        if r.bit():  # overscan_info_present_flag
            r.bit()
        if r.bit():  # video_signal_type_present_flag
            r.bits(4)
            if r.bit():
                r.bits(24)
        if r.bit():  # chroma_loc_info_present_flag
            r.ue()
            r.ue()
        if r.bit():  # timing_info_present_flag
            units, scale = r.bits(32), r.bits(32)
            if units and scale:
                num, den = scale, 2 * units
                g = gcd(num, den)
                frame_rate = (num // g, den // g)
    return (width if width > 0 else None), (height if height > 0 else None), frame_rate


def parse_adts(es: bytes) -> tuple[int | None, int | None]:
    """``(sample_rate, channels)`` of the first ADTS header in ``es``."""
    for i in range(max(0, len(es) - 7)):
        if es[i] == 0xFF and (es[i + 1] & 0xF6) == 0xF0:
            index = (es[i + 2] >> 2) & 0x0F
            config = ((es[i + 2] & 0x01) << 2) | (es[i + 3] >> 6)
            rate = _ADTS_RATES[index] if index < len(_ADTS_RATES) else None
            # channel_configuration 0 is "defined in the stream": not read here.
            channels = {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6, 7: 8}.get(config)
            return rate, channels
    return None, None


def parse_ac3(es: bytes) -> tuple[int | None, int | None]:
    """``(sample_rate, channels)`` of the first sync frame in ``es``."""
    for i in range(max(0, len(es) - 7)):
        if es[i] == 0x0B and es[i + 1] == 0x77:
            fscod = es[i + 4] >> 6
            rate = _AC3_RATES[fscod] if fscod < 3 else None
            acmod = es[i + 6] >> 5
            r = _Bits(es[i + 6 : i + 8])
            r.bits(3)
            if acmod & 1 and acmod != 1:
                r.bits(2)  # cmixlev
            if acmod & 4:
                r.bits(2)  # surmixlev
            if acmod == 2:
                r.bits(2)  # dsurmod
            lfe = r.bit()
            return rate, _AC3_CHANNELS[acmod] + lfe
    return None, None


def _packets(data: bytes):
    """``(pid, payload_unit_start, payload)`` of each well-formed packet."""
    start = data.find(bytes([SYNC_BYTE]))
    while start >= 0 and start + PACKET_SIZE <= len(data):
        pkt = data[start : start + PACKET_SIZE]
        if pkt[0] != SYNC_BYTE:
            start = data.find(bytes([SYNC_BYTE]), start + 1)
            continue
        pusi = bool(pkt[1] & 0x40)
        pid = ((pkt[1] & 0x1F) << 8) | pkt[2]
        afc = (pkt[3] >> 4) & 0x3
        offset = 4
        if afc in (2, 3):
            offset += 1 + pkt[4]
        if afc in (1, 3) and offset < PACKET_SIZE:
            yield pid, pusi, pkt[offset:]
        start += PACKET_SIZE


def _section(payload: bytes) -> bytes:
    pointer = payload[0] if payload else 0
    return payload[1 + pointer :]


def _pmt_pid(pat: bytes) -> int | None:
    length = ((pat[1] & 0x0F) << 8) | pat[2]
    body = pat[8 : 3 + length - 4]
    for i in range(0, len(body) - 3, 4):
        program = (body[i] << 8) | body[i + 1]
        if program:
            return ((body[i + 2] & 0x1F) << 8) | body[i + 3]
    return None


def _pmt_streams(pmt: bytes) -> list[Stream]:
    length = ((pmt[1] & 0x0F) << 8) | pmt[2]
    info = ((pmt[10] & 0x0F) << 8) | pmt[11]
    i, end = 12 + info, 3 + length - 4
    streams = []
    while i + 5 <= end and i + 5 <= len(pmt):
        kind = pmt[i]
        pid = ((pmt[i + 1] & 0x1F) << 8) | pmt[i + 2]
        es_info = ((pmt[i + 3] & 0x0F) << 8) | pmt[i + 4]
        if kind in STREAM_TYPES:
            essence, codec = STREAM_TYPES[kind]
            streams.append(Stream(essence=essence, codec=codec, pid=pid))
        i += 5 + es_info
    return streams


def _pes_payload(chunk: bytes) -> bytes:
    if len(chunk) >= 9 and chunk[:3] == b"\x00\x00\x01":
        return chunk[9 + chunk[8] :]
    return b""


def probe(data: bytes) -> Probe:
    """The elementary streams of the MPEG-TS bytes ``data`` (a prefix of a segment)."""
    pmt_pid: int | None = None
    streams: list[Stream] = []
    payloads: dict[int, bytearray] = {}
    for pid, pusi, payload in _packets(data):
        if pid == 0 and pmt_pid is None and pusi:
            try:
                pmt_pid = _pmt_pid(_section(payload))
            except IndexError:
                continue
        elif pmt_pid is not None and pid == pmt_pid and not streams and pusi:
            try:
                streams = _pmt_streams(_section(payload))
            except IndexError:
                continue
            payloads = {s.pid: bytearray() for s in streams}
        elif pid in payloads and len(payloads[pid]) < _MAX_ES_BYTES:
            if pusi:
                payloads[pid].extend(_pes_payload(payload))
            elif payloads[pid]:
                payloads[pid].extend(payload)
    for stream in streams:
        es = bytes(payloads.get(stream.pid) or b"")
        try:
            if stream.codec == "video/h264":
                for nal in _nal_units(es):
                    if nal and nal[0] & 0x1F == 7:
                        stream.width, stream.height, stream.frame_rate = parse_h264_sps(nal)
                        break
            elif stream.codec == "audio/aac":
                stream.sample_rate, stream.channels = parse_adts(es)
            elif stream.codec == "audio/ac3":
                stream.sample_rate, stream.channels = parse_ac3(es)
        except (ValueError, IndexError):
            continue  # unreadable: the stream keeps its codec only
    return Probe(streams=streams)


__all__ = ["Probe", "Stream", "parse_ac3", "parse_adts", "parse_h264_sps", "probe"]

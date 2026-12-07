"""Subtitle format detection, parsing and WebVTT rendering.

One normalized :class:`Cue` for every supported format, with the SPEAKER preserved
wherever the source carries one:

* WebVTT ``<v Alice>`` voice spans — recovered from the raw text before pysubs2 strips
  tags.
* TTML / iTunes Timed Text (.itt) / DFXP ``ttm:agent`` references — resolved to the
  agent's ``ttm:name`` through our own stdlib-XML parser (pysubs2's TTML reader drops
  agents, and ITT leans on them).
* SSA/ASS ``Name`` column — pysubs2 exposes it as ``event.name``.
* SBV / LRC / SRT ``NAME:`` or ``- `` line prefixes — a best-effort convention parse.

``detect_format`` sniffs bytes when the declared extension is generic or missing, so a
misnamed ``.txt`` that is really an SRT still parses.
"""

from __future__ import annotations

import contextlib
import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import pysubs2

__all__ = [
    "Cue",
    "ParsedSubtitle",
    "UnsupportedSubtitleFormatError",
    "detect_format",
    "parse_subtitle",
    "render_webvtt",
    "SUPPORTED_FORMATS",
]


@dataclass
class Cue:
    start_ms: int
    end_ms: int
    text: str
    speaker: str | None = None


@dataclass
class ParsedSubtitle:
    format: str
    cues: list[Cue] = field(default_factory=list)
    language: str | None = None


class UnsupportedSubtitleFormatError(ValueError):
    """The bytes are not a subtitle format this node can parse."""


#: Canonical format tokens this node understands (also the trigger sub_type vocabulary).
SUPPORTED_FORMATS = frozenset(
    {
        "srt",
        "vtt",
        "ttml",
        "itt",
        "dfxp",
        "sbv",
        "lrc",
        "scc",
        "smi",
        "sami",
        "ass",
        "ssa",
        "sub",
        "stl",
    }
)

#: Formats whose bytes are not text. They are parsed like any other, but nothing that
#: renders the ORIGINAL as text (the verbatim viewing proxy) can take them.
BINARY_FORMATS = frozenset({"stl"})

_PYSUBS2_FORMATS = {
    "srt": "srt",
    "vtt": "vtt",
    "ass": "ass",
    "ssa": "ssa",
    "smi": "sami",
    "sami": "sami",
    "sub": "microdvd",
}
_TTML_FAMILY = {"ttml", "itt", "dfxp"}

# Best-effort speaker conventions in plain-text formats: "NAME: text", "[NAME] text".
#: A speaker label at the head of a cue, in the two conventions deliverables use:
#: ``[announcer] …`` (SDH brackets) and ``HARPER: …`` / ``Narrator: …``.
#:
#: The colon is REQUIRED for the second form. Optional, it swallowed the first word of
#: any cue starting with a capital: ``M. Blackwood se cache…`` yielded speaker ``M.`` and
#: ``I want you to hear…`` yielded ``I`` — 4 bogus speakers on a real ITT, and the cue
#: text silently lost its first word. Case is NOT constrained to all-caps here (that
#: missed every mixed-case label a streaming SDH file carries); ``_is_label_case`` does
#: the discriminating instead.
_PREFIX_SPEAKER = re.compile(
    r"^\s*(?:\[([^\]]{1,40})\]\s*|([^\s:(][^:\n(]{0,39}?)(\s*\([^)\n]{1,40}\))?\s*:\s+)(?=\S)"
)
#: A dialogue line that itself opens with a label: ``-MAVIS: Jesus.`` on line 2 of a cue
#: whose line 1 belonged to someone else. The dash is optional — some houses write the
#: second speaker's label without one.
_LINE_LABEL = re.compile(r"^\s*[-–—]?\s*(?=\S)")

#: Bracketed non-speech that is a SOUND, not a speaker. ``[groaning]`` alone is already
#: excluded (the pattern needs text after the label), but ``[Laughs] Come on`` is not, and
#: it put ``Laughs`` and ``Grunts`` in a real file's speaker legend beside the cast.
_NON_SPEECH_LABELS = frozenset(
    (
        "applause",
        "beep",
        "beeping",
        "bell",
        "birds",
        "breathing",
        "chatter",
        "cheering",
        "chuckles",
        "chuckling",
        "clanging",
        "clattering",
        "coughing",
        "crying",
        "door",
        "engine",
        "explosion",
        "footsteps",
        "gasps",
        "gasping",
        "groaning",
        "groans",
        "grunting",
        "grunts",
        "gunshot",
        "horn",
        "humming",
        "knocking",
        "laughing",
        "laughs",
        "laughter",
        "music",
        "phone",
        "ringing",
        "screaming",
        "screams",
        "shouting",
        "sigh",
        "sighing",
        "sighs",
        "silence",
        "singing",
        "siren",
        "sirens",
        "snoring",
        "sobbing",
        "static",
        "thunder",
        "tires",
        "whispering",
        "whistle",
        "wind",
        "yelling",
        # verbs, third person and gerund, as SDH writes a named person's sound
        "barks",
        "clapping",
        "clicking",
        "coughs",
        "cries",
        "exhales",
        "gasps",
        "giggles",
        "giggling",
        "growls",
        "grunts",
        "gulps",
        "hums",
        "inhales",
        "moans",
        "mumbles",
        "murmurs",
        "pants",
        "scoffs",
        "screams",
        "shouts",
        "shrieks",
        "sings",
        "sniffs",
        "snores",
        "sobs",
        "spits",
        "weeps",
        "wheezes",
        "whimpers",
        "whispers",
        "whistles",
        "yells",
    )
)


def _is_label_case(name: str) -> bool:
    """Whether a colon-form candidate reads as a NAME rather than a sentence clause.

    Every word must start with an uppercase letter or a digit — ``ANCHOR``,
    ``Narrator``, ``Dr. Ellis`` and ``Speaker 2`` pass; ``Here's the thing`` does not,
    which is what keeps a mid-sentence colon from minting a speaker.

    Sentence punctuation may only TRAIL a word (the abbreviating dot of ``Dr.``). Inside
    one, it means the candidate spans a sentence boundary: a two-line cue whose second
    line opens ``-WOMAN:`` produced the speaker ``Goddammit.-WOMAN`` on a real file.
    """
    words = name.split()
    if not words:
        return False
    return all(
        (w[:1].isupper() or w[:1].isdigit()) and not (set(".!?") & set(w.rstrip(".")))
        for w in words
    )


_VTT_VOICE = re.compile(r"<v(?:\.[^\s>]*)?\s+([^>]+)>")
# Private-use marker that survives pysubs2's tag stripping so a WebVTT voice reaches
# the cue as a speaker instead of being lost with the other tags.
_VOICE_SENTINEL = "\ue000"
_TAG = re.compile(r"<[^>]+>")


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def detect_format(raw: bytes, declared: str) -> str:
    """The format to parse as: the declared extension when it is a known format,
    otherwise a byte sniff. Sniffing also corrects a WRONG extension for the two
    cases that matter (an .xml that is TTML, a .txt that is SRT/VTT)."""
    declared = (declared or "").lower()
    # EBU STL is binary: decided on the raw GSI bytes before any text decoding.
    if len(raw) >= 11 and _EBU_DFC.match(raw[3:11]):
        return "stl"
    head = _decode(raw[:4096]).lstrip("\ufeff \r\n\t")
    if head.startswith("WEBVTT"):
        return "vtt"
    if head.startswith("<") and ("http://www.w3.org/ns/ttml" in head or "<tt" in head[:200]):
        # ITT is TTML; keep the declared token when it is a TTML-family member so the
        # format axis stays honest about what was delivered.
        return declared if declared in _TTML_FAMILY else "ttml"
    if head.upper().startswith("<SAMI"):
        return "smi"
    if head.startswith("Scenarist_SCC"):
        return "scc"
    if head.startswith("[Script Info]"):
        return declared if declared in ("ass", "ssa") else "ass"
    if declared in SUPPORTED_FORMATS:
        return declared
    if re.match(r"^\d+\s*\r?\n\d\d:\d\d:\d\d,\d{3}\s*-->", head):
        return "srt"
    if re.match(r"^\d+:\d\d:\d\d\.\d{3},\d+:\d\d:\d\d\.\d{3}", head):
        return "sbv"
    if re.match(r"^\[\d\d:\d\d(?:\.\d{1,3})?\]", head):
        return "lrc"
    if re.match(r"^\{\d+\}\{\d+\}", head):
        return "sub"
    raise UnsupportedSubtitleFormatError(
        f"Cannot recognise a subtitle format (declared {declared or 'none'!r})."
    )


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------


def parse_subtitle(raw: bytes, fmt: str) -> ParsedSubtitle:
    fmt = fmt.lower()
    if fmt in _TTML_FAMILY:
        return _parse_ttml(raw, fmt)
    if fmt == "sbv":
        return _parse_sbv(raw)
    if fmt == "lrc":
        return _parse_lrc(raw)
    if fmt == "scc":
        return _parse_scc(raw)
    if fmt == "stl":
        return _parse_ebu_stl(raw)
    if fmt in _PYSUBS2_FORMATS:
        return _parse_with_pysubs2(raw, fmt)
    raise UnsupportedSubtitleFormatError(f"Unsupported subtitle format {fmt!r}.")


# ---------------------------------------------------------------------------
# EBU STL (EBU Tech 3264-E)
# ---------------------------------------------------------------------------

#: The GSI block's Disk Format Code, bytes 3-10: STL25.01 (25 fps) or STL30.01 (30 fps).
_EBU_DFC = re.compile(rb"^STL(\d\d)\.01$")
_EBU_GSI = 1024
_EBU_TTI = 128
#: TTI Extension Block Number marking the last block of a subtitle / a user-data block.
_EBN_LAST, _EBN_USER = 0xFF, 0xFE
#: Text-field control codes: CR/LF, and unused space (padding after the text).
_TF_NEWLINE, _TF_UNUSED = 0x8A, 0x8F
#: GSI Language Code (Tech 3264 Appendix 5) -> BCP 47, for the languages delivered most.
#: An unlisted code leaves the language unset rather than guessed.
_EBU_LANGUAGES = {
    "08": "de", "09": "en", "0A": "es", "0F": "fr", "15": "it", "1D": "nl", "1E": "no",
    "20": "pl", "21": "pt", "27": "fi", "28": "sv", "07": "da", "29": "tr", "06": "cs",
}  # fmt: skip
#: ISO 6937 non-spacing diacritics (0xC1-0xCF) -> the combining mark that follows a letter.
_ISO6937_COMBINING = {
    0xC1: "\u0300", 0xC2: "\u0301", 0xC3: "\u0302", 0xC4: "\u0303", 0xC5: "\u0304",
    0xC6: "\u0306", 0xC7: "\u0307", 0xC8: "\u0308", 0xC9: "\u0308", 0xCA: "\u030a",
    0xCB: "\u0327", 0xCD: "\u030b", 0xCE: "\u0328", 0xCF: "\u030c",
}  # fmt: skip
#: ISO 6937 spacing characters (the G2 set). Dropping these lost real text: a sampled file
#: carried ♪ (0xD5) 89 times, ° (0xB0) 300 times and $ (0xA4) 48 times, all missing.
_ISO6937_G2 = {
    0xA0: "\u00a0", 0xA1: "¡", 0xA2: "¢", 0xA3: "£", 0xA4: "$", 0xA5: "¥", 0xA6: "#",
    0xA7: "§", 0xA8: "¤", 0xA9: "‘", 0xAA: "“", 0xAB: "«", 0xAC: "←", 0xAD: "↑", 0xAE: "→",
    0xAF: "↓", 0xB0: "°", 0xB1: "±", 0xB2: "²", 0xB3: "³", 0xB4: "×", 0xB5: "µ", 0xB6: "¶",
    0xB7: "·", 0xB8: "÷", 0xB9: "’", 0xBA: "”", 0xBB: "»", 0xBC: "¼", 0xBD: "½", 0xBE: "¾",
    0xBF: "¿", 0xD0: "―", 0xD1: "¹", 0xD2: "®", 0xD3: "©", 0xD4: "™", 0xD5: "♪", 0xD6: "¬",
    0xD7: "¦", 0xDC: "⅛", 0xDD: "⅜", 0xDE: "⅝", 0xDF: "⅞", 0xE0: "Ω", 0xE1: "Æ", 0xE2: "Đ",
    0xE3: "ª", 0xE4: "Ħ", 0xE6: "Ĳ", 0xE7: "Ŀ", 0xE8: "Ł", 0xE9: "Ø", 0xEA: "Œ", 0xEB: "º",
    0xEC: "Þ", 0xED: "Ŧ", 0xEE: "Ŋ", 0xEF: "ŉ", 0xF0: "ĸ", 0xF1: "æ", 0xF2: "đ", 0xF3: "ð",
    0xF4: "ħ", 0xF5: "ı", 0xF6: "ĳ", 0xF7: "ŀ", 0xF8: "ł", 0xF9: "ø", 0xFA: "œ", 0xFB: "ß",
    0xFC: "þ", 0xFD: "ŧ", 0xFE: "ŋ", 0xFF: "\u00ad",
}  # fmt: skip


def _ebu_timecode_ms(tc: bytes, fps: int) -> int:
    """A TTI time code (four bytes: hours, minutes, seconds, frames) in milliseconds."""
    h, m, s_, f = tc[0], tc[1], tc[2], tc[3]
    return int(round(((h * 3600 + m * 60 + s_) + f / fps) * 1000))


def _ebu_text(field: bytes) -> str:
    """Decode a subtitle's text field: ISO 6937, CR/LF as newline.

    Called ONCE on the concatenated text fields of every TTI block of a subtitle, because
    an extension block continues the same stream — a line can break across the 112-byte
    boundary mid-word. Joining blocks with a newline split words in sampled files
    (``…1234567812345`` / ``6781234…``).

    Teletext control codes 0x00-0x1F are SPACING attributes: each occupies a character
    cell, so each decodes as a space. Dropped, they ran words together
    (``aaasd<colour>blue`` -> ``aaasdblue``). The open-subtitle style codes 0x80-0x85
    (italic, underline, boxing) take no cell and are dropped.
    """
    import unicodedata  # noqa: PLC0415 - only EBU files need it

    out: list[str] = []
    pending_mark = ""
    for byte in field:
        if byte == _TF_UNUSED:
            continue  # padding: the rest of THIS block is unused, the next block continues
        if byte == _TF_NEWLINE:
            out.append("\n")
            pending_mark = ""
            continue
        if byte in _ISO6937_COMBINING:
            pending_mark = _ISO6937_COMBINING[byte]
            continue
        if byte < 0x20:
            out.append(" ")
        elif byte < 0x7F:
            out.append(unicodedata.normalize("NFC", chr(byte) + pending_mark))
        elif byte in _ISO6937_G2:
            out.append(_ISO6937_G2[byte])
        # else: 0x7F, 0x80-0x9F style/unused codes, unassigned G2 cells — no character.
        pending_mark = ""
    lines = (re.sub(r"[ \u00a0]+", " ", line).strip() for line in "".join(out).split("\n"))
    return "\n".join(line for line in lines if line)


def _parse_ebu_stl(raw: bytes) -> ParsedSubtitle:
    """EBU Tech 3264 STL: a 1024-byte GSI header, then 128-byte TTI blocks.

    Blocks sharing a subtitle number are concatenated until the one marked last (EBN
    0xFF); comment blocks (CF=1) and user-data blocks are skipped. Times are made
    asset-relative by subtracting the programme start (GSI TCP), which broadcast files
    commonly set to 10:00:00:00 — without it every cue would sit ten hours in.
    """
    dfc = _EBU_DFC.match(raw[3:11]) if len(raw) >= _EBU_GSI else None
    if dfc is None:
        raise UnsupportedSubtitleFormatError("Not an EBU STL file (no STLnn.01 disk format code).")
    fps = int(dfc.group(1))
    gsi = raw[:_EBU_GSI]
    language = _EBU_LANGUAGES.get(gsi[14:16].decode("ascii", "replace").strip().upper())
    tcp = gsi[256:264].decode("ascii", "replace")
    offset_ms = 0
    if tcp.isdigit():
        offset_ms = _ebu_timecode_ms(bytes(int(tcp[i : i + 2]) for i in range(0, 8, 2)), fps)

    cues: list[Cue] = []
    current: tuple[int, int, int, list[bytes]] | None = None  # (sn, start, end, fields)
    for pos in range(_EBU_GSI, len(raw) - _EBU_TTI + 1, _EBU_TTI):
        tti = raw[pos : pos + _EBU_TTI]
        sn = int.from_bytes(tti[1:3], "little")
        ebn, comment = tti[3], tti[15]
        if ebn == _EBN_USER or comment == 1:
            continue
        if current is None or current[0] != sn:
            start = _ebu_timecode_ms(tti[5:9], fps) - offset_ms
            end = _ebu_timecode_ms(tti[9:13], fps) - offset_ms
            current = (sn, start, end, [])
        current[3].append(tti[16:128])
        if ebn == _EBN_LAST:
            text = _ebu_text(b"".join(current[3]))
            if text:
                cues.append(Cue(max(0, current[1]), max(0, current[2]), text))
            current = None
    return ParsedSubtitle(format="stl", cues=cues, language=language)


def _strip_speaker_prefix(text: str) -> tuple[str | None, str]:
    """Lift a leading speaker label off ``text``. Returns ``(speaker, body)``.

    Matched against the WHOLE text, not its first line: broadcast CC routinely puts the
    label alone on line 1 and the words on line 2 (``MAVIS:\\nNo.``) — 29 cues in one
    delivered episode, all of them unattributed when only line 1 was read.
    A manner note in parentheses (``MAVIS (quietly):``) is part of the label, not the
    name; it is kept, moved to the front of the body, so SDH readers still see it.
    """
    m = _PREFIX_SPEAKER.match(text)
    if not m:
        return None, text
    bracketed, colon_form, manner = m.group(1), m.group(2), m.group(3)
    speaker = (bracketed or colon_form or "").strip().strip("-—").strip()
    if not speaker or len(speaker.split()) > 4:
        return None, text
    if bracketed and any(w.strip(".!?,") in _NON_SPEECH_LABELS for w in speaker.lower().split()):
        # Any word, not the whole label: ``[Mavis exhales] Okay.`` and ``[player laughing]``
        # name a person AND a sound, and the sound is what makes it a descriptor.
        return None, text
    if bracketed and "\n" in text[: m.end()]:
        # A bracketed SPEAKER is followed by their words on the same line
        # (``[Coach] The quarterback is…``). A bracket alone on its line is a sound
        # descriptor — ``[spits]``, ``[quiet laugh]``, ``[Mavis exhales]``, ``[Verse 1]`` —
        # and matching across the newline made every one of them a speaker (seen in
        # delivered subtitle files with sound descriptors on their own line). The colon form is different:
        # ``MAVIS:`` alone on line 1 IS the label for line 2.
        return None, text
    if colon_form and not _is_label_case(speaker):
        return None, text
    body = text[m.end() :].strip()
    if colon_form and body[:1].islower():
        # A speaker's line starts a sentence; a clause after a colon does not.
        # ``Tonight: the harbour wall holds.`` is a headline, not a speaker named
        # Tonight (found on a test deployment). Across every deliverable sampled, no real label is
        # followed by a lowercase start.
        return None, text
    if manner:
        body = f"{manner.strip()} {body}".strip()
    return speaker, body


def speaker_parts(text: str, first_speaker: str | None) -> list[tuple[str | None, str]]:
    """Split one cue's text into ``(speaker, text)`` parts, one per labelled speaker.

    A cue is a display unit, not a speech unit: ``Well...\\n-MAVIS: Jesus.`` is Theo then
    Mavis on screen together. One row with one speaker either loses Mavis or files her
    line under Theo's turn (the reader saw MAVIS in the text and no MAVIS in
    the legend). So a line that opens with a label starts a new part; lines without one
    continue the current part. A cue with no later-line label is one part, unchanged.

    Lines that are only a dash exchange with no labels (``-Yes.\\n-No.``) stay one part:
    there is no speaker to give the second line, and inventing one would be worse than
    the viewer's own hanging-line rendering of the exchange.
    """
    parts: list[tuple[str | None, list[str]]] = [(first_speaker, [])]
    for line in text.split("\n"):
        stripped = line.strip()
        candidate = _LINE_LABEL.sub("", stripped, count=1) if stripped else ""
        speaker, body = _strip_speaker_prefix(candidate) if candidate else (None, "")
        if speaker and parts[0][1]:
            # A labelled line after some text: a new speaker takes over.
            parts.append((speaker, [body] if body else []))
            continue
        if speaker and not parts[0][1] and parts[0][0] is None and len(parts) == 1:
            # Label on the first content line and the parse missed it (dash-led).
            parts[0] = (speaker, [body] if body else [])
            continue
        if stripped:
            parts[-1][1].append(stripped)
    return [(spk, "\n".join(lines).strip()) for spk, lines in parts if lines]


def _parse_with_pysubs2(raw: bytes, fmt: str) -> ParsedSubtitle:
    text = _decode(raw)
    # WebVTT voice spans: pysubs2 strips tags, so lift the speaker out first, per cue
    # block, by rewriting "<v Name>" into a "Name: " prefix the convention parser reads.
    if fmt == "vtt":
        text = _VTT_VOICE.sub(
            lambda m: f"{_VOICE_SENTINEL}{m.group(1).strip()}{_VOICE_SENTINEL}", text
        )
        text = text.replace("</v>", "")
    try:
        subs = pysubs2.SSAFile.from_string(text, format_=_PYSUBS2_FORMATS[fmt])
    except Exception as exc:  # pysubs2 raises a family of format errors
        raise UnsupportedSubtitleFormatError(f"Failed to parse as {fmt}: {exc}") from exc

    # WebVTT header block: `Language: en` (a common authoring-tool header) is the file's
    # own language declaration, the VTT counterpart of TTML's xml:lang.
    language: str | None = None
    if fmt == "vtt":
        header = text.split("\n\n", 1)[0]
        lang = re.search(r"^Language:\s*([A-Za-z0-9-]+)\s*$", header, re.MULTILINE)
        language = lang.group(1) if lang else None

    cues: list[Cue] = []
    for ev in subs:
        if getattr(ev, "is_comment", False):
            continue
        body = ev.plaintext.strip()
        speaker = (ev.name or "").strip() or None
        if fmt == "vtt" and body.startswith(_VOICE_SENTINEL):
            _, voice, body = body.split(_VOICE_SENTINEL, 2)
            speaker, body = voice.strip() or None, body.strip()
        elif speaker is None and fmt in ("vtt", "srt", "sub", "smi", "sami"):
            speaker, body = _strip_speaker_prefix(body)
        cues.append(Cue(int(ev.start), int(ev.end), body, speaker))
    return ParsedSubtitle(format=fmt, cues=cues, language=language)


_TTML_NS = "{http://www.w3.org/ns/ttml}"
_TTM_NS = "{http://www.w3.org/ns/ttml#metadata}"
_TTP_NS = "{http://www.w3.org/ns/ttml#parameter}"
_XML_NS = "{http://www.w3.org/XML/1998/namespace}"


def _ttml_time_to_ms(value: str, frame_rate: float, tick_rate: float) -> int:
    value = value.strip()
    if value.endswith("t"):
        return int(round(float(value[:-1]) / tick_rate * 1000))
    for unit, mult in (("ms", 1), ("s", 1000), ("m", 60_000), ("h", 3_600_000)):
        if value.endswith(unit):
            return int(round(float(value[: -len(unit)]) * mult))
    if value.endswith("f"):
        return int(round(float(value[:-1]) / frame_rate * 1000))
    parts = value.split(":")
    if len(parts) == 4:  # hh:mm:ss:ff
        h, m, s, f = parts
        return int(round((int(h) * 3600 + int(m) * 60 + int(s) + int(f) / frame_rate) * 1000))
    if len(parts) == 3:  # hh:mm:ss(.fraction)
        h, m, s = parts
        return int(round((int(h) * 3600 + int(m) * 60 + float(s)) * 1000))
    raise ValueError(f"Unrecognised TTML time {value!r}")


def _ttml_text(el: ET.Element) -> str:
    """Element text with <br/> as newlines and <span> content inlined."""
    parts: list[str] = [el.text or ""]
    for child in el:
        tag = child.tag.split("}")[-1]
        if tag == "br":
            parts.append("\n")
        else:
            parts.append(_ttml_text(child))
        parts.append(child.tail or "")
    return re.sub(r"[ \t]+", " ", "".join(parts)).strip()


def _parse_ttml(raw: bytes, fmt: str) -> ParsedSubtitle:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise UnsupportedSubtitleFormatError(f"Malformed {fmt} XML: {exc}") from exc
    language = root.get(f"{_XML_NS}lang") or None
    frame_rate = float(root.get(f"{_TTP_NS}frameRate") or 30)
    multiplier = root.get(f"{_TTP_NS}frameRateMultiplier")
    if multiplier:
        num, _, den = multiplier.partition(" ")
        with contextlib.suppress(ValueError, ZeroDivisionError):
            frame_rate *= float(num) / float(den or 1)
    tick_rate = float(root.get(f"{_TTP_NS}tickRate") or 1)

    agents: dict[str, str] = {}
    for agent in root.iter(f"{_TTM_NS}agent"):
        agent_id = agent.get(f"{_XML_NS}id")
        name_el = agent.find(f"{_TTM_NS}name")
        if agent_id and name_el is not None and (name_el.text or "").strip():
            agents[agent_id] = name_el.text.strip()

    cues: list[Cue] = []
    for p in root.iter(f"{_TTML_NS}p"):
        begin, end = p.get("begin"), p.get("end")
        if begin is None:
            continue
        try:
            start_ms = _ttml_time_to_ms(begin, frame_rate, tick_rate)
            if end is not None:
                end_ms = _ttml_time_to_ms(end, frame_rate, tick_rate)
            else:
                end_ms = start_ms + _ttml_time_to_ms(p.get("dur") or "0s", frame_rate, tick_rate)
        except ValueError:
            continue
        agent_ref = p.get(f"{_TTM_NS}agent")
        speaker = agents.get(agent_ref) if agent_ref else None
        if speaker is None:
            # Agents may also sit on an inner span.
            for span in p.iter(f"{_TTML_NS}span"):
                ref = span.get(f"{_TTM_NS}agent")
                if ref and ref in agents:
                    speaker = agents[ref]
                    break
        body = html.unescape(_ttml_text(p))
        if speaker is None:
            # No ttm:agent. Real broadcast deliverables carry the speaker as a `Name:`
            # prefix instead (`Harper: All right.`) — every studio ITT sampled
            # does, and reading only agents left them all with zero speakers. Same
            # convention the SRT path already reads.
            speaker, body = _strip_speaker_prefix(body)
        cues.append(Cue(start_ms, end_ms, body, speaker))
    return ParsedSubtitle(format=fmt, cues=cues, language=language)


_SBV_TIME = re.compile(r"^(\d+):(\d\d):(\d\d)\.(\d{3}),(\d+):(\d\d):(\d\d)\.(\d{3})\s*$")


def _parse_sbv(raw: bytes) -> ParsedSubtitle:
    cues: list[Cue] = []
    block: list[str] = []
    for line in _decode(raw).splitlines() + [""]:
        if line.strip():
            block.append(line)
            continue
        if block:
            m = _SBV_TIME.match(block[0])
            if m:
                g = [int(x) for x in m.groups()]
                start = (g[0] * 3600 + g[1] * 60 + g[2]) * 1000 + g[3]
                end = (g[4] * 3600 + g[5] * 60 + g[6]) * 1000 + g[7]
                speaker, text = _strip_speaker_prefix("\n".join(block[1:]).strip())
                cues.append(Cue(start, end, text, speaker))
            block = []
    return ParsedSubtitle(format="sbv", cues=cues)


_LRC_LINE = re.compile(r"^((?:\[\d+:\d\d(?:\.\d{1,3})?\])+)(.*)$")
_LRC_TAG = re.compile(r"\[(\d+):(\d\d)(?:\.(\d{1,3}))?\]")


def _parse_lrc(raw: bytes) -> ParsedSubtitle:
    """LRC lines have a START only; each cue ends when the next begins (last: +4 s)."""
    stamped: list[tuple[int, str]] = []
    for line in _decode(raw).splitlines():
        m = _LRC_LINE.match(line.strip())
        if not m:
            continue
        text = m.group(2).strip()
        for t in _LRC_TAG.finditer(m.group(1)):
            frac = (t.group(3) or "0").ljust(3, "0")[:3]
            stamped.append(((int(t.group(1)) * 60 + int(t.group(2))) * 1000 + int(frac), text))
    stamped.sort(key=lambda x: x[0])
    cues: list[Cue] = []
    for i, (start, text) in enumerate(stamped):
        end = stamped[i + 1][0] if i + 1 < len(stamped) else start + 4000
        if text:
            cues.append(Cue(start, max(end, start + 1), text))
    return ParsedSubtitle(format="lrc", cues=cues)


_SCC_LINE = re.compile(r"^(\d\d):(\d\d):(\d\d)[:;](\d\d)\s+(.+)$")


def _scc_word_text(word: str) -> str:
    """Two bytes of basic North American characters, or '' for a control/PAC word.

    Text bytes are 0x20-0x7F with odd parity applied (so 0xA0-0xFF also appear);
    control codes, preamble address codes and padding (0x80) all have low seven bits
    below 0x20. Masking the parity bit and testing the range is the whole rule.
    """
    try:
        b1 = int(word[0:2], 16) & 0x7F
        b2 = int(word[2:4], 16) & 0x7F
    except ValueError:
        return ""
    if b1 < 0x20:
        return ""
    return "".join(chr(b) for b in (b1, b2) if 0x20 <= b < 0x7F)


def _parse_scc(raw: bytes) -> ParsedSubtitle:
    """Basic pop-on SCC: a caption is buffered off-screen and displayed when EOC (942f)
    swaps the buffers, until the next EOC or EDM (942c). Data is transmitted at one word
    (two bytes) per frame, so a word's time is its line's timecode plus its own frame
    offset — several captions may share one timecode line. Drop-frame vs non-drop is
    inferred from the ';' separator. Roll-up captions and extended character sets are out
    of scope for this validator."""
    cues: list[Cue] = []
    buffer: list[str] = []
    shown_at: int | None = None
    shown_text = ""

    def tc_ms(h: int, m: int, s: int, f: int, fps: float) -> int:
        return int(round(((h * 3600 + m * 60 + s) + f / fps) * 1000))

    prev_word = ""
    for line in _decode(raw).splitlines():
        m = _SCC_LINE.match(line.strip())
        if not m:
            continue
        fps = 29.97 if ";" in line[:12] else 30.0
        base = tc_ms(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), fps)
        # Caption data is transmitted at two bytes (one word) per FRAME, so a word's
        # display time is the line's timecode plus its own frame offset. Without this
        # every caption on a line landed on the line timecode: a real deliverable put
        # two captions on its first line and the first got a zero-length cue (flagged
        # `non_positive_duration` and dropped from the lane), while every later cue
        # started up to a second early.
        for offset, word in enumerate(m.group(5).split()):
            t = base + int(round(offset / fps * 1000))
            w = word.lower()
            # Control codes are always transmitted twice for redundancy; act once.
            if w == prev_word and (int(w[:2], 16) & 0x7F) < 0x20:
                continue
            prev_word = w
            b1 = int(w[:2], 16) & 0x7F if len(w) == 4 else 0xFF
            b2 = int(w[2:], 16) & 0x7F if len(w) == 4 else 0xFF
            if w == "9420":
                # RCL selects pop-on mode; it does NOT erase the off-screen buffer.
                # Real encoders emit `9420 942c 942f` at display time (RCL, then EDM+EOC),
                # so clearing here dropped every caption an instant before it was shown
                # (a delivered file gave 0 cues from 70 KB).
                continue
            elif w == "94ae":
                # ENM — erase non-displayed memory: THIS is the buffer clear.
                buffer = []
            elif w == "942c":
                # EDM — erase DISPLAYED memory: the on-screen caption ends now. The
                # off-screen buffer is untouched (encoders emit `942c 942f` back to back,
                # and EOC must still find the caption it is about to display).
                if shown_at is not None and shown_text:
                    cues.append(Cue(shown_at, t, shown_text))
                shown_at, shown_text = None, ""
            elif w == "942f":
                # EOC — swap buffers: the off-screen caption becomes visible at t.
                if shown_at is not None and shown_text:
                    cues.append(Cue(shown_at, t, shown_text))
                shown_at, shown_text = t, "\n".join(buffer).strip()
                buffer = []
            elif 0x10 <= b1 <= 0x17 and 0x40 <= b2 <= 0x7F:
                # Preamble address code: positions the next row. A second PAC in one
                # caption is a line break; two rows must not run together as one word.
                if buffer and buffer[-1]:
                    buffer.append("")
            else:
                txt = _scc_word_text(w)
                if txt:
                    if not buffer:
                        buffer.append("")
                    buffer[-1] += txt
    if shown_at is not None and shown_text:
        cues.append(Cue(shown_at, shown_at + 3000, shown_text))
    # Collapse runs of spaces within a row; rows stay separated by the newline.
    for c in cues:
        c.text = "\n".join(
            re.sub(r"[ \t]+", " ", row).strip() for row in c.text.split("\n")
        ).strip()
    return ParsedSubtitle(format="scc", cues=cues)


# ---------------------------------------------------------------------------
# WebVTT rendering
# ---------------------------------------------------------------------------


def _vtt_ts(ms: int) -> str:
    ms = max(ms, 0)
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{milli:03d}"


def render_webvtt(cues: list[Cue], *, language: str | None = None) -> str:
    """Normalized WebVTT with ``<v Speaker>`` voice spans; cues in time order."""
    out = ["WEBVTT"]
    if language:
        out.append(f"Language: {language}")
    out.append("")
    for i, cue in enumerate(sorted(cues, key=lambda c: (c.start_ms, c.end_ms)), start=1):
        text = cue.text.strip()
        if not text or cue.end_ms <= cue.start_ms:
            continue
        text = _TAG.sub("", text).replace("-->", "→")
        if cue.speaker:
            text = f"<v {cue.speaker}>{text}"
        out.extend([str(i), f"{_vtt_ts(cue.start_ms)} --> {_vtt_ts(cue.end_ms)}", text, ""])
    return "\n".join(out)

"""Screenplay formats — Fountain and Final Draft (FDX) read into one scene model.

A screenplay is a sequence of SCENES, each opened by a heading (``INT. LANTERN HOUSE -
KITCHEN - DAY``) and made of action paragraphs and dialogue. Both formats here say that
directly, which is why one model serves both:

* **Fountain** (https://fountain.io/syntax) is plain text with layout conventions: a
  heading is a line starting ``INT``/``EXT``/``EST``/``INT./EXT``/``I/E`` (or forced with a
  leading ``.``) with a blank line before it, optionally ending in a scene number
  ``#12A#``; a character cue is an upper-case line after a blank line with dialogue on the
  next line (or forced with ``@``); ``(parentheticals)`` sit between cue and speech.
* **FDX** (Final Draft XML) labels every ``Paragraph`` with its ``Type`` (``Scene
  Heading``, ``Character``, ``Parenthetical``, ``Dialogue``, ``Action`` …); dual dialogue
  is a ``DualDialogue`` element holding two speeches. Scene numbers ride the heading's
  ``Number`` attribute and the page its ``SceneProperties/@Page``.

What a scene keeps: the heading AS WRITTEN (the fact; everything else is derived from it),
its parts — INT/EXT and time of day normalised to the catalog's closed vocabularies, the
setting split into the story place and the part of it (``LANTERN HOUSE`` / ``KITCHEN``) —
and its dialogue in order, which is what a later step aligns against a cut's transcript.

PDF scripts are out of scope: no text-extraction node exists, and layout-from-PDF is a
different problem from reading a format that already labels its parts.
"""

from __future__ import annotations

import re
import string
import xml.etree.ElementTree as ET  # noqa: S405 — DTDs are refused before parsing (_refuse_dtd)
from dataclasses import dataclass, field

FOUNTAIN = "fountain"
FDX = "fdx"
FORMATS = (FOUNTAIN, FDX)

#: The catalog's ``intExt`` vocabulary (schema ``catalog._INT_EXT``), keyed by heading
#: spelling with whitespace and full stops removed.
INT_EXT_SPELLINGS: dict[str, str] = {
    "INT": "INT",
    "EXT": "EXT",
    "INT/EXT": "INT-EXT",
    "EXT/INT": "INT-EXT",
    "I/E": "INT-EXT",
    "EST": "EST",
}

#: The catalog's ``timeOfDay`` vocabulary (schema ``catalog._TIME_OF_DAY``) and the
#: heading spellings that mean one of its values.
TIME_OF_DAY_SPELLINGS: dict[str, str] = {
    "DAY": "DAY",
    "NIGHT": "NIGHT",
    "DAWN": "DAWN",
    "DUSK": "DUSK",
    "MORNING": "MORNING",
    "EVENING": "EVENING",
    "CONTINUOUS": "CONTINUOUS",
    "CONT": "CONTINUOUS",
    "LATER": "LATER",
    "MOMENTS LATER": "LATER",
    "SUNRISE": "DAWN",
    "SUNSET": "DUSK",
}

_HEADING = re.compile(
    r"^(?P<int_ext>INT\.?\s*/\s*EXT|EXT\.?\s*/\s*INT|I\s*/\s*E|INT|EXT|EST)\b\.?\s*(?P<rest>.*)$",
    re.IGNORECASE,
)
_SCENE_NUMBER = re.compile(r"\s*#(?P<number>[A-Za-z0-9.\-]+)#\s*$")
_PARTS = re.compile(r"\s+[-–—]\s+")
_PARENTHETICAL_TAIL = re.compile(r"\s*\([^)]*\)\s*")
_CUE_EXTENSION = re.compile(r"\s*\((?P<ext>[^)]*)\)\s*$")
_TITLE_KEY = re.compile(r"^(?P<key>[A-Za-z][A-Za-z ]*):\s*(?P<value>.*)$")
_BONEYARD = re.compile(r"/\*.*?\*/", re.DOTALL)
_NOTE = re.compile(r"\[\[.*?\]\]", re.DOTALL)
_EMPHASIS = re.compile(r"(?<!\\)[*_]+")


class UnsupportedScreenplayError(ValueError):
    """The bytes are not a screenplay in a format this module reads."""


@dataclass
class DialogueLine:
    """One speech: who speaks it, and the words."""

    character: str
    text: str
    parenthetical: str | None = None
    #: ``V.O.``, ``O.S.``, ``CONT'D`` — how the line is delivered, not who says it.
    extension: str | None = None
    dual: bool = False


@dataclass
class Scene:
    """One scene, opened by its heading."""

    ordinal: int
    heading: str
    number: str | None = None
    int_ext: str | None = None
    #: Everything between INT/EXT and the time of day (``LANTERN HOUSE - KITCHEN``).
    setting: str | None = None
    #: The story place (``LANTERN HOUSE``) and the part of it (``KITCHEN``).
    location: str | None = None
    sub_location: str | None = None
    time_of_day: str | None = None
    page: str | None = None
    action: list[str] = field(default_factory=list)
    dialogue: list[DialogueLine] = field(default_factory=list)

    @property
    def characters(self) -> list[str]:
        """Who speaks in the scene, in order of first line."""
        return list(dict.fromkeys(line.character for line in self.dialogue))


@dataclass
class Screenplay:
    format: str
    scenes: list[Scene]
    title: str | None = None
    title_page: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Headings and cues — shared by both formats
# ---------------------------------------------------------------------------


def parse_heading(text: str, *, ordinal: int, forced: bool = False) -> Scene:
    """A :class:`Scene` from one heading line, its parts derived from the text."""
    heading = " ".join(text.split())
    number = None
    match = _SCENE_NUMBER.search(heading)
    if match:
        number = match.group("number")
        heading = heading[: match.start()].rstrip()
    scene = Scene(ordinal=ordinal, heading=heading, number=number)
    rest = heading
    if not forced:
        found = _HEADING.match(heading)
        if found:
            scene.int_ext = INT_EXT_SPELLINGS.get(
                re.sub(r"[\s.]", "", found.group("int_ext").upper())
            )
            rest = found.group("rest")
    parts = [part.strip() for part in _PARTS.split(rest.strip()) if part.strip()]
    if len(parts) > 1:
        time_of_day = TIME_OF_DAY_SPELLINGS.get(_time_key(parts[-1]))
        if time_of_day:
            scene.time_of_day = time_of_day
            parts = parts[:-1]
    if parts:
        scene.setting = " - ".join(parts)
        scene.location = parts[0]
        scene.sub_location = " - ".join(parts[1:]) or None
    return scene


def _time_key(part: str) -> str:
    """``Day (Flashback)`` → ``DAY``: the time part without its parenthetical."""
    return " ".join(_PARENTHETICAL_TAIL.sub(" ", part).upper().split())


def split_cue(cue: str) -> tuple[str, str | None, bool]:
    """``(character, extension, dual)`` from a character cue as written."""
    text = cue.strip()
    dual = text.endswith("^")
    if dual:
        text = text[:-1].rstrip()
    if text.startswith("@"):
        text = text[1:].strip()
    extensions: list[str] = []
    while True:
        match = _CUE_EXTENSION.search(text)
        if not match:
            break
        extensions.insert(0, match.group("ext").strip())
        text = text[: match.start()].rstrip()
    return " ".join(text.split()), (", ".join(e for e in extensions if e) or None), dual


def display_name(text: str) -> str:
    """An upper-case script name in title case (``LANTERN HOUSE`` → ``Lantern House``).

    ``string.capwords`` rather than ``str.title``: the latter capitalises after an
    apostrophe (``DON'T`` → ``Don'T``).
    """
    return string.capwords(text.lower()) if text.isupper() else text


# ---------------------------------------------------------------------------
# Fountain
# ---------------------------------------------------------------------------


def parse_fountain(text: str) -> Screenplay:
    """Read a Fountain screenplay."""
    body = _NOTE.sub("", _BONEYARD.sub("", text.replace("\r\n", "\n").replace("\r", "\n")))
    lines = body.split("\n")
    title_page, start = _fountain_title_page(lines)
    scenes: list[Scene] = []
    current: Scene | None = None
    paragraph: list[str] = []
    index = start
    previous_blank = True

    def flush() -> None:
        if current is not None and paragraph:
            action = _clean(" ".join(paragraph))
            if action:
                current.action.append(action)
        paragraph.clear()

    while index < len(lines):
        raw = lines[index]
        line = raw.strip()
        if not line:
            flush()
            previous_blank = True
            index += 1
            continue
        if line.startswith(("=", "#")):
            # Synopses (``=``), page breaks (``===``) and sections (``#``) organise the
            # document; none is part of the story. A scene number sits at the END of a
            # heading (``#12A#``), so a line STARTING with ``#`` is always a section.
            flush()
            index += 1
            continue
        forced_heading = line.startswith(".") and not line.startswith("..")
        if previous_blank and (forced_heading or _HEADING.match(line)):
            flush()
            current = parse_heading(
                line[1:] if forced_heading else line,
                ordinal=len(scenes) + 1,
                forced=forced_heading,
            )
            scenes.append(current)
            previous_blank = False
            index += 1
            continue
        following = lines[index + 1].strip() if index + 1 < len(lines) else ""
        if line.startswith(">"):
            # Centred text (``> THE END <``) is a title card and a forced transition
            # (``> SMASH CUT``) is editorial; neither is a scene's action — and both are
            # upper case, so they must be ruled out before a cue is considered.
            flush()
            previous_blank = False
            index += 1
            continue
        if previous_blank and _is_transition(line, following):
            flush()
            index += 1
            continue
        if previous_blank and following and not line.startswith("!") and _is_cue(line):
            flush()
            index = _fountain_speech(lines, index, current)
            previous_blank = False
            continue
        paragraph.append(line[1:] if line.startswith("!") else line)
        previous_blank = False
        index += 1
    flush()
    return Screenplay(
        format=FOUNTAIN,
        scenes=scenes,
        title=title_page.get("title"),
        title_page=title_page,
    )


def _fountain_title_page(lines: list[str]) -> tuple[dict[str, str], int]:
    """The ``Key: value`` block at the top, and the line the body starts on."""
    index = 0
    while index < len(lines) and not lines[index].strip():
        index += 1
    if index >= len(lines) or not _TITLE_KEY.match(lines[index].strip()):
        return {}, 0
    entries: dict[str, str] = {}
    key: str | None = None
    while index < len(lines) and lines[index].strip():
        raw = lines[index]
        match = _TITLE_KEY.match(raw.strip())
        if match and not raw.startswith((" ", "\t")):
            key = match.group("key").strip().lower()
            entries[key] = _clean(match.group("value"))
        elif key is not None:
            entries[key] = " ".join(filter(None, (entries[key], _clean(raw))))
        index += 1
    return entries, index


def _is_cue(line: str) -> bool:
    if line.startswith("@"):
        return True
    name, _extension, _dual = split_cue(line)
    letters = [c for c in name if c.isalpha()]
    return bool(letters) and name == name.upper() and not name.endswith("TO:")


def _is_transition(line: str, following: str) -> bool:
    """``CUT TO:`` — upper case, ending ``TO:``, standing alone."""
    return line.isupper() and line.endswith("TO:") and not following


def _fountain_speech(lines: list[str], index: int, scene: Scene | None) -> int:
    """Read one cue and its speech; return the index of the line after it."""
    character, extension, dual = split_cue(lines[index].strip())
    index += 1
    parenthetical: str | None = None
    words: list[str] = []
    while index < len(lines) and lines[index].strip():
        line = lines[index].strip()
        if line.startswith("(") and line.endswith(")"):
            parenthetical = parenthetical or line[1:-1].strip()
        else:
            words.append(line[1:] if line.startswith("~") else line)
        index += 1
    text = _clean(" ".join(words))
    if scene is not None and text:
        if dual and scene.dialogue:
            # Fountain marks only the SECOND speech of a dual pair (``^``); the one
            # before it is the other half.
            scene.dialogue[-1].dual = True
        scene.dialogue.append(DialogueLine(character, text, parenthetical, extension, dual))
    return index


def _clean(text: str) -> str:
    return " ".join(_EMPHASIS.sub("", text).split())


# ---------------------------------------------------------------------------
# Final Draft (FDX)
# ---------------------------------------------------------------------------


def parse_fdx(raw: bytes) -> Screenplay:
    """Read a Final Draft XML screenplay."""
    _refuse_dtd(raw)
    try:
        root = ET.fromstring(raw)  # noqa: S314 — DTDs refused above
    except ET.ParseError as exc:
        raise UnsupportedScreenplayError(f"not well-formed FDX: {exc}") from exc
    if root.tag != "FinalDraft":
        raise UnsupportedScreenplayError(f"not an FDX document (root element <{root.tag}>)")
    content = root.find("Content")
    if content is None:
        raise UnsupportedScreenplayError("FDX document has no <Content>")
    scenes: list[Scene] = []
    speech = _FdxSpeech()

    def paragraph(node: ET.Element, *, dual: bool) -> None:
        kind = node.get("Type") or ""
        text = _fdx_text(node)
        current = scenes[-1] if scenes else None
        if kind == "Scene Heading":
            if not text:
                return
            scene = parse_heading(text, ordinal=len(scenes) + 1)
            scene.number = node.get("Number") or scene.number
            properties = node.find("SceneProperties")
            if properties is not None and properties.get("Page"):
                scene.page = properties.get("Page")
            scenes.append(scene)
            speech.reset()
        elif kind == "Character":
            speech.reset()
            speech.character, speech.extension, _dual = split_cue(text)
        elif kind == "Parenthetical":
            speech.parenthetical = text.strip("() ") or None
        elif kind == "Dialogue":
            if current is not None and speech.character and text:
                current.dialogue.append(
                    DialogueLine(
                        speech.character, text, speech.parenthetical, speech.extension, dual
                    )
                )
            speech.parenthetical = None
        elif kind in ("Action", "General", "Shot"):
            if current is not None and text:
                current.action.append(text)
            speech.reset()

    for child in content:
        if child.tag == "Paragraph":
            paragraph(child, dual=False)
        elif child.tag == "DualDialogue":
            for inner in child.iter("Paragraph"):
                paragraph(inner, dual=True)
    return Screenplay(format=FDX, scenes=scenes, title=_fdx_title(root))


@dataclass
class _FdxSpeech:
    """The cue a run of FDX ``Dialogue`` paragraphs belongs to."""

    character: str = ""
    extension: str | None = None
    parenthetical: str | None = None

    def reset(self) -> None:
        self.character, self.extension, self.parenthetical = "", None, None


def _fdx_text(node: ET.Element) -> str:
    return " ".join("".join(t.text or "" for t in node.findall("Text")).split())


def _fdx_title(root: ET.Element) -> str | None:
    page = root.find("TitlePage")
    if page is None:
        return None
    for node in page.iter("Paragraph"):
        text = _fdx_text(node)
        if text:
            return display_name(text)
    return None


def _refuse_dtd(raw: bytes) -> None:
    """A DTD can define entities that expand without bound; FDX never needs one."""
    head = raw[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in raw.lower():
        raise UnsupportedScreenplayError("FDX with a DTD or entity declarations is refused")


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def detect_format(raw: bytes, declared: str | None) -> str:
    """The format: an explicit declaration, else a sniff of the bytes."""
    if declared in FORMATS:
        return declared
    head = raw[:512].lstrip().lower()
    if head.startswith(b"<?xml") or head.startswith(b"<finaldraft"):
        return FDX
    return FOUNTAIN


def parse_screenplay(raw: bytes, fmt: str) -> Screenplay:
    if fmt == FDX:
        return parse_fdx(raw)
    if fmt == FOUNTAIN:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise UnsupportedScreenplayError("a Fountain script must be UTF-8 text") from exc
        return parse_fountain(text)
    raise UnsupportedScreenplayError(f"unsupported screenplay format {fmt!r}; expected {FORMATS}")

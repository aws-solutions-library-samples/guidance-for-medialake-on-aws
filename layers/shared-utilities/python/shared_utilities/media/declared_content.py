"""The declared-content table: what a declared audio label says a channel or track holds.

``channels_detail[].content`` is set ONLY from something a producer declared: an MXF MCA
label, a track title, or (TAMS) a member audio flow's label, description or tag values.
The match is case-insensitive and exact on the whole value (surrounding whitespace
ignored): "Dialogue" or "DX" means dialogue, "Dialogue stem" means nothing. A channel
position never sets content: a centre channel is not dialogue unless something declares
it. Detection by analysis is future work that would write ``content_source: detected``.

``source-media-info`` keeps a TypeScript copy of this table, pinned to it by a parity
test, so a probed file and a live rendition read the same names the same way.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

#: Declared name (lower-cased) -> content value.
DECLARED_CONTENT: Mapping[str, str] = {
    "dialogue": "dialogue",
    "dialog": "dialogue",
    "dx": "dialogue",
    "music": "music",
    "mx": "music",
    "effects": "effects",
    "fx": "effects",
    "sfx": "effects",
    "mix": "mix",
    "full mix": "mix",
    "complete mix": "mix",
    "commentary": "commentary",
    "audio description": "description",
    "description": "description",
    "ad": "description",
}

#: Every value ``content`` may take (the technical shape's ``CONTENT``).
CONTENT_VALUES = frozenset(
    {"dialogue", "music", "effects", "mix", "commentary", "description", "other"}
)


def declared_content(value: object) -> str | None:
    """The content a declared label names, or ``None`` (an unknown label sets none)."""
    if not isinstance(value, str):
        return None
    return DECLARED_CONTENT.get(" ".join(value.split()).casefold())


def first_declared_content(values: Iterable[object]) -> tuple[str, str] | None:
    """``(label, content)`` for the first value the table recognises, else ``None``."""
    for value in values:
        content = declared_content(value)
        if content is not None:
            return str(value).strip(), content
    return None


__all__ = ["CONTENT_VALUES", "DECLARED_CONTENT", "declared_content", "first_declared_content"]

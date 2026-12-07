"""Download file names: sanitising, de-duplicating and Content-Disposition — pure.

Names come from asset titles and object keys, both user-controlled. Inside a zip a
name is a PATH, so an unsanitised name is a zip-slip (``../../etc/passwd``) waiting
for an extractor that trusts it. In a ``Content-Disposition`` header a raw name with
a quote or a non-ASCII character either breaks the header or is silently mangled by
the browser — Media Lake v1 wrote ``filename="<s3 key basename>"`` unescaped and hit
both. Everything a download names goes through here.
"""

from __future__ import annotations

import posixpath
import re
import unicodedata
from urllib.parse import quote

#: Longest single path segment most file systems accept.
_MAX_SEGMENT_BYTES = 200
_FALLBACK = "file"

#: Characters no mainstream file system accepts in a name (Windows is the strictest).
_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_WHITESPACE = re.compile(r"\s+")
_WINDOWS_RESERVED = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


def _truncate_utf8(text: str, limit: int) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= limit:
        return text
    return encoded[:limit].decode("utf-8", errors="ignore")


def sanitize_segment(name: str, *, fallback: str = _FALLBACK) -> str:
    """One safe path segment: no separators, no control characters, no dot-only names."""
    text = unicodedata.normalize("NFC", str(name or ""))
    text = _FORBIDDEN.sub("_", text)
    text = _WHITESPACE.sub(" ", text).strip(" .")
    if not text or set(text) <= {"."}:
        text = fallback
    stem, dot, ext = text.rpartition(".")
    base = stem if dot else text
    if base.lower() in _WINDOWS_RESERVED:
        text = f"_{text}"
    if len(text.encode("utf-8")) > _MAX_SEGMENT_BYTES:
        if dot and len(ext) <= 16:
            keep = _MAX_SEGMENT_BYTES - len(ext.encode("utf-8")) - 1
            text = f"{_truncate_utf8(stem, keep)}.{ext}"
        else:
            text = _truncate_utf8(text, _MAX_SEGMENT_BYTES)
    return text


def sanitize_path(path: str) -> str:
    """A relative archive path whose every segment is safe; never absolute, never ``..``."""
    segments = [
        sanitize_segment(segment)
        for segment in str(path or "").replace("\\", "/").split("/")
        if segment not in ("", ".", "..")
    ]
    return "/".join(segments) or _FALLBACK


def split_extension(name: str) -> tuple[str, str]:
    """``("clip", ".mp4")`` for ``clip.mp4``; a leading-dot name has no extension."""
    stem, ext = posixpath.splitext(name)
    return (stem, ext) if stem else (name, "")


def key_basename(key: str) -> str:
    """The last segment of an object key."""
    return key.rstrip("/").rsplit("/", 1)[-1]


class NameAllocator:
    """Hands out unique archive paths, ``name (2).ext`` style, case-insensitively.

    Case-insensitive because the archive is extracted onto macOS and Windows file
    systems, where ``Clip.mp4`` and ``clip.mp4`` are the same file and the second
    silently overwrites the first.
    """

    def __init__(self) -> None:
        self._taken: set[str] = set()

    def allocate(self, path: str) -> str:
        clean = sanitize_path(path)
        directory, _, leaf = clean.rpartition("/")
        stem, ext = split_extension(leaf)
        candidate = clean
        counter = 2
        while candidate.lower() in self._taken:
            leaf_n = f"{stem} ({counter}){ext}"
            candidate = f"{directory}/{leaf_n}" if directory else leaf_n
            counter += 1
        self._taken.add(candidate.lower())
        return candidate


def _ascii_fallback(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    ascii_only = ascii_only.replace('"', "'").replace("\\", "_")
    ascii_only = re.sub(r"[^\x20-\x7e]", "_", ascii_only).strip()
    return ascii_only or _FALLBACK


def content_disposition(filename: str) -> str:
    """An RFC 6266 ``attachment`` header value carrying ``filename`` safely.

    ``filename=`` is an ASCII fallback for old clients; ``filename*=`` (RFC 5987) is
    the exact UTF-8 name every current browser prefers. Both are always sent.
    """
    name = sanitize_segment(filename)
    fallback = _ascii_fallback(name)
    encoded = quote(name, safe="")
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{encoded}"

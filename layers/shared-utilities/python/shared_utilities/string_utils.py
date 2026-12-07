"""String and data utilities for Media Lake Lambda functions.

Provides sanitization, formatting, and serialization helpers commonly
needed across a media asset management platform.

Usage:
    from shared_utilities.string_utils import sanitize_filename, normalize_tags, safe_json_serialize
"""

import json
import re
import unicodedata
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID


def sanitize_filename(name: str) -> str:
    """Sanitize a filename for safe S3 storage.

    Removes or replaces characters that could cause issues with
    S3 keys, file systems, or URL encoding.

    Args:
        name: Original filename.

    Returns:
        Sanitized filename safe for S3 storage.
    """
    if not name:
        return "unnamed"

    # Normalize unicode characters
    name = unicodedata.normalize("NFKD", name)

    # Remove null bytes and control characters
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)

    # Replace path separators and dangerous characters
    name = re.sub(r'[/\\:*?"<>|]', "_", name)

    # Replace multiple consecutive dots (directory traversal)
    name = re.sub(r"\.{2,}", ".", name)

    # Remove leading/trailing dots and spaces
    name = name.strip(". ")

    # Replace multiple consecutive underscores/spaces
    name = re.sub(r"[_\s]+", "_", name)

    # Limit length (S3 key max is 1024, but keep filenames reasonable)
    if len(name) > 255:
        ext_match = re.search(r"\.[^.]+$", name)
        ext = ext_match.group() if ext_match else ""
        name = name[: 255 - len(ext)] + ext

    return name or "unnamed"


def normalize_tags(tags: list[str]) -> list[str]:
    """Normalize and deduplicate tags.

    Lowercases, strips whitespace, removes empty strings, and deduplicates.

    Args:
        tags: List of tag strings.

    Returns:
        Sorted, deduplicated list of normalized tags.
    """
    normalized = set()
    for tag in tags:
        tag = tag.strip().lower()
        if tag:
            normalized.add(tag)
    return sorted(normalized)


def truncate(s: str, max_length: int, suffix: str = "...") -> str:
    """Truncate a string to a maximum length with suffix.

    Args:
        s: String to truncate.
        max_length: Maximum total length including suffix.
        suffix: Suffix to append when truncated.

    Returns:
        Truncated string, or original if within limit.
    """
    if len(s) <= max_length:
        return s
    return s[: max_length - len(suffix)] + suffix


def mask_sensitive(s: str, visible_chars: int = 4) -> str:
    """Mask a sensitive string, showing only the last N characters.

    Useful for logging API keys, tokens, and other secrets.

    Args:
        s: Sensitive string to mask.
        visible_chars: Number of characters to show at the end.

    Returns:
        Masked string like "****abcd".
    """
    if not s:
        return ""
    if len(s) <= visible_chars:
        return "*" * len(s)
    return "*" * (len(s) - visible_chars) + s[-visible_chars:]


def slugify(s: str) -> str:
    """Convert a string to a URL-safe slug.

    Args:
        s: String to slugify.

    Returns:
        Lowercase, hyphenated slug like "my-collection-name".
    """
    # Normalize unicode
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    # Replace non-alphanumeric with hyphens
    s = re.sub(r"[^\w\s-]", "", s)
    s = re.sub(r"[-\s]+", "-", s)
    return s.strip("-").lower()


def safe_json_serialize(obj: Any) -> str:
    """JSON serialize with support for datetime, UUID, Decimal, and sets.

    Handles all the types that json.dumps chokes on when working with
    DynamoDB items and Pydantic models.

    Args:
        obj: Object to serialize.

    Returns:
        JSON string.
    """
    return json.dumps(obj, default=_json_default, ensure_ascii=False)


def _json_default(obj: Any) -> Any:
    """Default handler for json.dumps."""
    if isinstance(obj, datetime):
        return obj.isoformat().replace("+00:00", "Z")
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, Decimal):
        # Return int if no decimal places, else float
        if obj == int(obj):
            return int(obj)
        return float(obj)
    if isinstance(obj, set | frozenset):
        return sorted(obj) if all(isinstance(x, str) for x in obj) else list(obj)
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json", exclude_none=True)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def extract_file_extension(filename: str) -> str:
    """Extract and normalize file extension without the dot.

    Args:
        filename: Filename or path.

    Returns:
        Lowercase extension without dot (e.g., "jpg", "mp4"), or empty string.
    """
    if not filename or "." not in filename:
        return ""
    return filename.rsplit(".", 1)[-1].lower().strip()


def human_readable_size(size_bytes: int | float) -> str:
    """Convert bytes to human-readable size string.

    Args:
        size_bytes: Size in bytes.

    Returns:
        Formatted string like "4.2 MB", "1.5 GB".
    """
    if size_bytes < 0:
        return "0 B"

    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(size_bytes)

    for unit in units[:-1]:
        if abs(size) < 1024.0:
            if unit == "B":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024.0

    return f"{size:.1f} {units[-1]}"


def mime_type_to_media_type(mime: str) -> str:
    """Map a MIME type to a Media Lake media type category.

    Args:
        mime: MIME type string (e.g., "image/jpeg", "video/mp4").

    Returns:
        Media type category: "image", "video", "audio", "document", "3d", or "other".
    """
    if not mime:
        return "other"

    mime = mime.lower().split(";")[0].strip()
    primary = mime.split("/")[0]

    if primary == "image":
        return "image"
    if primary == "video":
        return "video"
    if primary == "audio":
        return "audio"

    # Document types
    doc_mimes = {
        "application/pdf",
        "application/msword",
        "application/vnd.openxmlformats-officedocument",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
        "text/plain",
        "text/csv",
        "text/html",
        "text/markdown",
    }
    if mime in doc_mimes or mime.startswith("application/vnd.openxmlformats"):
        return "document"

    # 3D model types
    if mime in {"model/gltf-binary", "model/gltf+json", "model/obj", "model/stl"}:
        return "3d"

    return "other"


def case_insensitive_get(d: dict[str, Any], key: str, default: Any = None) -> Any:
    """Get a value from a dict with case-insensitive key lookup.

    Args:
        d: Dictionary to search.
        key: Key to look up (case-insensitive).
        default: Default value if not found.

    Returns:
        Value for the key, or default.
    """
    key_lower = key.lower()
    for k, v in d.items():
        if k.lower() == key_lower:
            return v
    return default

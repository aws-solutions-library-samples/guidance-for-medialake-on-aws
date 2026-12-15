"""Cover entries and their response shape — pure Python, no AWS imports.

Design: ``openwiki/records/specs/collections-redesign/design.md`` (Cover). ``cover`` on the core
row has one entry per slot::

    {"source": "asset",  "asset_id": ..., "representation": ..., "set_by": ..., "set_at": ...}
    {"source": "upload", "key": ..., "credit": ..., "content_type": ..., "width": ..., ... }
    {"source": "auto",   "set_by": ..., "set_at": ...}

A slot with no entry is ``auto``. The automatic cover itself (``auto_cover`` on the row) is the
first four item refs; see :mod:`domain.auto_cover`.

The stored key of an upload never leaves the service: a response carries ``hasImage`` and the
route that serves the image after a read check.
"""

from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Literal

from domain.errors import CollectionValidationError
from domain.models import Collection

SLOTS = ("poster", "banner", "square")
SOURCE_ASSET = "asset"
SOURCE_UPLOAD = "upload"
SOURCE_AUTO = "auto"
SOURCES = (SOURCE_ASSET, SOURCE_UPLOAD, SOURCE_AUTO)

#: Largest upload (2 MiB) and the base64 text that can carry it.
MAX_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_BASE64_CHARS = 4 * ((MAX_UPLOAD_BYTES + 2) // 3) + 4
MAX_CREDIT_LENGTH = 500

_ASSET_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_REPRESENTATION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,63}$")

SlotName = Literal["poster", "banner", "square"]


def validate_slot(slot: str) -> str:
    if slot not in SLOTS:
        raise CollectionValidationError(
            f"slot must be one of {', '.join(SLOTS)}", error_code="INVALID_SLOT", field="slot"
        )
    return slot


@dataclass(frozen=True)
class CoverRequest:
    """A validated request body. Upload bytes are still base64 text here: they are decoded only
    after the caller is authorized."""

    source: str
    asset_id: str | None = None
    representation: str | None = None
    image_base64: str | None = None
    credit: str | None = None


def _text(value: Any, field: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.match(value):
        raise CollectionValidationError(f"{field} is not valid", field=field)
    return value


def clean_credit(value: Any) -> str | None:
    """A credit line: plain text, no control characters, at most 500 characters."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise CollectionValidationError("credit must be text", field="credit")
    text = "".join(ch for ch in value if unicodedata.category(ch)[0] != "C" or ch == " ").strip()
    if len(text) > MAX_CREDIT_LENGTH:
        raise CollectionValidationError(
            f"credit must be at most {MAX_CREDIT_LENGTH} characters", field="credit"
        )
    return text or None


def parse_request(
    source: Any,
    *,
    asset_id: Any = None,
    representation: Any = None,
    image_base64: Any = None,
    credit: Any = None,
) -> CoverRequest:
    """Check the shape of a body: one source, and only the fields that source takes."""
    if source not in SOURCES:
        raise CollectionValidationError(
            f"source must be one of {', '.join(SOURCES)}", field="source"
        )
    present = {
        name: value
        for name, value in (
            ("assetId", asset_id),
            ("representation", representation),
            ("imageBase64", image_base64),
            ("credit", credit),
        )
        if value is not None
    }
    allowed = {
        SOURCE_ASSET: {"assetId", "representation"},
        SOURCE_UPLOAD: {"imageBase64", "credit"},
        SOURCE_AUTO: set(),
    }[source]
    extra = sorted(set(present) - allowed)
    if extra:
        raise CollectionValidationError(
            f"{', '.join(extra)} not accepted for source {source}", field=extra[0]
        )
    if source == SOURCE_ASSET:
        return CoverRequest(
            source,
            asset_id=_text(asset_id, "assetId", _ASSET_ID),
            representation=(
                _text(representation, "representation", _REPRESENTATION)
                if representation is not None
                else None
            ),
        )
    if source == SOURCE_UPLOAD:
        if not isinstance(image_base64, str) or not image_base64:
            raise CollectionValidationError("imageBase64 is required", field="imageBase64")
        if len(image_base64) > MAX_BASE64_CHARS:
            raise CollectionValidationError(
                f"image must be at most {MAX_UPLOAD_BYTES} bytes",
                error_code="IMAGE_TOO_LARGE",
                field="imageBase64",
            )
        return CoverRequest(source, image_base64=image_base64, credit=clean_credit(credit))
    return CoverRequest(source)


def decode_image(text: str) -> bytes:
    """The bytes of a base64 string. Strict: anything outside the alphabet is refused."""
    try:
        data = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as error:
        raise CollectionValidationError(
            "imageBase64 is not valid base64", field="imageBase64"
        ) from error
    if len(data) > MAX_UPLOAD_BYTES:
        raise CollectionValidationError(
            f"image must be at most {MAX_UPLOAD_BYTES} bytes",
            error_code="IMAGE_TOO_LARGE",
            field="imageBase64",
        )
    return data


# --- entries ---


def asset_entry(
    asset_id: str, representation: str | None, *, set_by: str, set_at: str
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "source": SOURCE_ASSET,
        "asset_id": asset_id,
        "set_by": set_by,
        "set_at": set_at,
    }
    if representation:
        entry["representation"] = representation
    return entry


def upload_entry(
    key: str,
    *,
    credit: str | None,
    content_type: str,
    width: int,
    height: int,
    size_bytes: int,
    set_by: str,
    set_at: str,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "source": SOURCE_UPLOAD,
        "key": key,
        "content_type": content_type,
        "width": width,
        "height": height,
        "size_bytes": size_bytes,
        "set_by": set_by,
        "set_at": set_at,
    }
    if credit:
        entry["credit"] = credit
    return entry


def auto_entry(*, set_by: str, set_at: str) -> dict[str, Any]:
    return {"source": SOURCE_AUTO, "set_by": set_by, "set_at": set_at}


def upload_keys(cover: dict[str, Any]) -> set[str]:
    """Every upload key a cover still references."""
    return {
        entry["key"]
        for entry in cover.values()
        if isinstance(entry, dict) and entry.get("source") == SOURCE_UPLOAD and entry.get("key")
    }


# --- views ---


def _slot_view(collection: Collection, slot: str, entry: dict[str, Any] | None) -> dict[str, Any]:
    source = (entry or {}).get("source", SOURCE_AUTO)
    view: dict[str, Any] = {"source": source}
    if source == SOURCE_ASSET:
        view["assetId"] = entry["asset_id"]  # type: ignore[index]
        if entry.get("representation"):  # type: ignore[union-attr]
            view["representation"] = entry["representation"]  # type: ignore[index]
    elif source == SOURCE_UPLOAD:
        view["hasImage"] = True
        view["imagePath"] = f"/collections/{collection.collection_id}/cover/{slot}/image-url"
        view["width"] = entry.get("width")  # type: ignore[union-attr]
        view["height"] = entry.get("height")  # type: ignore[union-attr]
        if entry.get("credit"):  # type: ignore[union-attr]
            view["credit"] = entry["credit"]  # type: ignore[index]
    else:
        view["refs"] = [{"refKey": key} for key in collection.auto_cover[:4]]
    if entry:
        for src, dst in (("set_by", "setBy"), ("set_at", "setAt")):
            if entry.get(src):
                view[dst] = entry[src]
    return view


def cover_view(collection: Collection) -> dict[str, Any]:
    """The cover of a collection as the API shows it: one entry per slot, camelCase, with
    references and never a storage key."""
    return {slot: _slot_view(collection, slot, collection.cover.get(slot)) for slot in SLOTS}


def credits_view(collection: Collection) -> list[dict[str, Any]]:
    """Credits for the slots that need one: an upload's credit line, an asset's reference."""
    out: list[dict[str, Any]] = []
    for slot in SLOTS:
        entry = collection.cover.get(slot) or {}
        source = entry.get("source")
        if source == SOURCE_UPLOAD and entry.get("credit"):
            out.append({"slot": slot, "source": source, "credit": entry["credit"]})
        elif source == SOURCE_ASSET:
            item: dict[str, Any] = {"slot": slot, "source": source, "assetId": entry["asset_id"]}
            if entry.get("representation"):
                item["representation"] = entry["representation"]
            out.append(item)
    return out

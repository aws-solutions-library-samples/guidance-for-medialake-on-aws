"""Embedded standards-block domain logic — flatten, chunk, build.

Extracted standards payloads (MediaInfo, EXIF, EXIF·MakerNotes/Lens, IPTC,
XMP, ID3) normalize to a FLAT searchable field index — ``[{path, value}]``
with dot-joined paths and stringified display values. The flat index is the
single storage shape: 4.2's counts/★ key-field lookups and 4.3's server-side
``q`` matching both read it; nothing ever re-parses nested payloads.

Lens-scale blocks (tens of thousands of fields) exceed DynamoDB's 400KB item
cap, so the index chunks into part rows under a serialized-bytes budget; the
block META row carries ``field_count`` + ``parts`` and acts as the commit
marker (readers treat a missing meta as "block absent").

Pure Python — no AWS imports.
"""

from __future__ import annotations

import json

from shared_utilities.time_utils import utc_iso

# Serialized-bytes budget per part row — comfortably under the 400KB DynamoDB
# item cap with room for keys/attributes. Module constant so tests can chunk
# with tiny budgets.
PART_BYTE_BUDGET = 300_000


def flatten_standard(payload) -> list[dict]:
    """Normalize one standard's nested payload to the flat field index.

    Dot-joined paths (``MakerNotes.LensID``), list indices as path segments
    (``Tracks.0.Format``), values stringified for display/search. Ordering is
    deterministic (document order via recursion).
    """
    index: list[dict] = []

    def _walk(node, path: str) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                _walk(value, f"{path}.{key}" if path else str(key))
        elif isinstance(node, list):
            for i, value in enumerate(node):
                _walk(value, f"{path}.{i}" if path else str(i))
        else:
            index.append({"path": path, "value": "" if node is None else str(node)})

    _walk(payload, "")
    return index


def chunk_field_index(index: list[dict], max_bytes: int = PART_BYTE_BUDGET) -> list[list[dict]]:
    """Split the flat index into part payloads under the serialized-bytes budget.

    A single oversized field still lands alone in its own part (never dropped);
    an empty index yields no parts.
    """
    parts: list[list[dict]] = []
    current: list[dict] = []
    current_bytes = 2  # the enclosing [] of a serialized part

    for field in index:
        field_bytes = len(json.dumps(field, default=str)) + 1
        if current and current_bytes + field_bytes > max_bytes:
            parts.append(current)
            current = []
            current_bytes = 2
        current.append(field)
        current_bytes += field_bytes

    if current:
        parts.append(current)
    return parts


def build_block_rows(
    standard: str,
    version_id: str,
    payload,
    *,
    run_id: str | None = None,
    node_id: str | None = None,
    max_part_bytes: int = PART_BYTE_BUDGET,
) -> tuple[dict, list[dict]]:
    """Assemble the block META row + part rows for one standard.

    Returns ``(meta_row, part_rows)`` — the repository writes parts first and
    the meta LAST (conditional): the meta row is the commit marker, so a crash
    mid-parts re-runs cleanly under the extraction-idempotency skip.
    """
    index = flatten_standard(payload)
    chunks = chunk_field_index(index, max_part_bytes)
    now = utc_iso()

    meta_row: dict = {
        "standard": standard,
        "version_id": version_id,
        "field_count": len(index),
        "parts": len(chunks),
        "extracted_at": now,
    }
    if run_id is not None:
        meta_row["created_by_run_id"] = run_id
    if node_id is not None:
        meta_row["model_id"] = node_id

    part_rows = [
        {
            "standard": standard,
            "version_id": version_id,
            "part": part_number,
            "fields": chunk,
        }
        for part_number, chunk in enumerate(chunks)
    ]
    return meta_row, part_rows


def extract_key_fields(fields: list[dict], pin_paths: tuple[str, ...]) -> dict:
    """★ key-field values from a flat index — sparse, first match per path.

    Unknown pinned paths are ignored gracefully: a pin that the
    file simply doesn't carry produces no entry, never an error.
    """
    wanted = set(pin_paths)
    found: dict[str, str] = {}
    for field in fields:
        path = field.get("path")
        if path in wanted and path not in found:
            found[path] = field.get("value", "")
            if len(found) == len(wanted):
                break
    return found


def build_rep_summary(rep_row: dict, metas: list[dict], block_loader, pin_resolver) -> dict:
    """One representation's Embedded-tab summary — pure with seams.

    ``block_loader(standard) -> block | None`` supplies the field index ONLY
    when the standard's pin-set is non-empty (never read a Lens-scale block to
    serve zero pins); ``pin_resolver(standard) -> tuple[str, ...]`` is the 4.4
    seam (platform defaults now, tenant overrides when wired).
    """
    groups: list[dict] = []
    for meta in metas:
        standard = str(meta.get("standard") or "")
        pins = pin_resolver(standard)
        key_fields: dict = {}
        if pins:
            block = block_loader(standard)
            if block is not None:
                key_fields = extract_key_fields(block.get("fields") or [], pins)
        groups.append(
            {
                "standard": standard,
                "count": int(meta.get("field_count") or 0),
                "key_fields": key_fields,
            }
        )

    return {
        "rep_id": rep_row.get("representation_id"),
        "purposes": rep_row.get("purposes") or [],
        "file": {
            "version_id": rep_row.get("current_version_id"),
            "size_bytes": int(rep_row["size_bytes"]) if rep_row.get("size_bytes") else None,
            "structure": rep_row.get("structure"),
        },
        "groups": groups,
    }


def search_registry(
    blocks: list[dict], *, q: str | None = None, offset: int = 0, limit: int = 100
) -> dict:
    """The browser-modal registry view over one (rep, version)'s blocks (4.3).

    Case-insensitive substring match on field ``path`` OR ``value`` across all
    standards; ``groups`` carries MATCHING counts per standard (standard-
    sorted); ``items`` page over the deterministic ``(standard, index-order)``
    stream with an offset window. Without ``q`` the full registry pages in
    standard order.
    """
    needle = (q or "").strip().lower()

    matched_by_standard: dict[str, int] = {}
    stream: list[dict] = []
    for block in sorted(blocks, key=lambda b: str(b.get("standard") or "")):
        standard = str(block.get("standard") or "")
        count = 0
        for field in block.get("fields") or []:
            path = str(field.get("path") or "")
            value = str(field.get("value") or "")
            if needle and needle not in path.lower() and needle not in value.lower():
                continue
            count += 1
            stream.append({"standard": standard, "path": path, "value": value})
        matched_by_standard[standard] = count

    total = len(stream)
    items = stream[offset : offset + limit]
    next_offset = offset + limit

    return {
        "groups": [
            {"standard": standard, "count": matched_by_standard[standard]}
            for standard in sorted(matched_by_standard)
        ],
        "items": items,
        "total": total,
        "next_offset": next_offset if next_offset < total else None,
    }

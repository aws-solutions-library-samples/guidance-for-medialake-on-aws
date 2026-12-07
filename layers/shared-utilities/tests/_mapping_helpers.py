"""Build a :class:`Derivation` from a ``{path: signature}`` ledger, for tests.

Production derivations come from the mapping Schema generates at publish
(``mapping_generator.mapping_for_block_major``); these tests only need a mapping of the
same shape, so a signature picks a physical type and nested paths become objects.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.content_mapping import Derivation, derivation_from_mapping

_PHYSICAL = {
    "string": {"type": "keyword", "ignore_above": 256},
    "text": {"type": "text"},
    "enum": {"type": "keyword", "ignore_above": 256},
    "number": {"type": "double"},
    "integer": {"type": "long"},
    "boolean": {"type": "boolean"},
    "date": {"type": "date"},
    "datetime": {"type": "date"},
    "geoPoint": {"type": "geo_point"},
    "openMap": {"type": "flat_object"},
}


def _leaf(signature: str) -> dict[str, Any]:
    if signature.startswith("array<") and signature.endswith(">"):
        signature = signature[len("array<") : -1]
    if signature == "object":
        return {"type": "object", "properties": {}}
    return dict(_PHYSICAL.get(signature, {"type": "keyword"}))


def derive(namespace: str, kind: str, ledger: dict[str, str]) -> Derivation:
    """The derivation of ``ledger`` as Schema would map it, without capability flags."""
    properties: dict[str, Any] = {}
    for path in sorted(ledger, key=lambda p: (p.count("."), p)):
        parts = path.split(".")
        node = properties
        for part in parts[:-1]:
            parent = node.setdefault(part, {"type": "object", "properties": {}})
            node = parent.setdefault("properties", {})
        node[parts[-1]] = _leaf(ledger[path])
    # An object with no children is a leaf; drop the empty ``properties`` so it maps one field.
    _prune(properties)
    return derivation_from_mapping(
        namespace, str(kind), {"type": "object", "dynamic": False, "properties": properties}
    )


def _prune(properties: dict[str, Any]) -> None:
    for value in properties.values():
        if "properties" in value:
            if value["properties"]:
                _prune(value["properties"])
            else:
                del value["properties"]

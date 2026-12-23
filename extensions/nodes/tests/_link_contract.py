"""Which metadata keys a link may carry, as the Entity Service decides it, for node tests.

``POST /entities/{id}/relationships`` (and every other link writer) refuses a metadata key
that the relationship type does not declare and that is not one of the platform's own keys
(``backend/src/entities/domain/edge_metadata.py``, ``ENT_EDGE_METADATA_INVALID``). A shipped
pipeline, preset or node that sends such a key would fail at run time, after the work it
follows has been paid for. These helpers let a node test find that out at build time against
the SHIPPED relationship types.

Nothing here imports the backend: a node test cannot. The three inputs are data the repo
ships, read directly:

* the platform keys: the one ``PLATFORM_EDGE_KEYS`` assignment in ``edge_metadata.py``, read
  with ``ast`` (it is a literal set on purpose);
* the template relationship types: ``extensions/templates/resources/schemas/<id>-relationship-type/<version>/body.json``,
  the HIGHEST version of each, which is the one a deployment hydrates;
* the platform relationship blocks: ``backend/src/schema/domain/catalog/blocks.json`` with the
  field names in ``fields.json``.

A type that appears in both (``part-of``) accepts the union, which is the looser reading: this
is a guard against a writer the contract cannot take, not a second copy of the contract.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
_EDGE_METADATA = REPO_ROOT / "backend" / "src" / "entities" / "domain" / "edge_metadata.py"
_SCHEMAS = REPO_ROOT / "extensions" / "templates" / "resources" / "schemas"
_CATALOG = REPO_ROOT / "backend" / "src" / "schema" / "domain" / "catalog"

#: The metadata blocks of a link config, by where a node reads them.
_METADATA_BLOCKS = ("metadata", "metadataPaths", "itemMetadataPaths")


@lru_cache(maxsize=1)
def platform_keys() -> frozenset[str]:
    """The keys legal on a link of every type, read from ``PLATFORM_EDGE_KEYS``."""
    tree = ast.parse(_EDGE_METADATA.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "PLATFORM_EDGE_KEYS"
            and isinstance(node.value, ast.Call)
        ):
            return frozenset(ast.literal_eval(node.value.args[0]))
    raise AssertionError(f"PLATFORM_EDGE_KEYS not found in {_EDGE_METADATA}")


def _version_key(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.split("."))


@lru_cache(maxsize=1)
def declared_keys() -> dict[str, frozenset[str]]:
    """``{relationship type id: the field names it declares}`` for every shipped type."""
    declared: dict[str, set[str]] = {}
    for directory in sorted(_SCHEMAS.glob("*-relationship-type")):
        versions = [d.name for d in directory.iterdir() if d.is_dir() and d.name[0].isdigit()]
        newest = max(versions, key=_version_key)
        body = json.loads((directory / newest / "body.json").read_text(encoding="utf-8"))
        type_id = directory.name.removesuffix("-relationship-type")
        declared.setdefault(type_id, set()).update(f["name"] for f in body["fields"])
    names = {
        f["field_id"]: f["name"]
        for f in json.loads((_CATALOG / "fields.json").read_text(encoding="utf-8"))["fields"]
    }
    for block in json.loads((_CATALOG / "blocks.json").read_text(encoding="utf-8"))["blocks"]:
        namespace = str(block["namespace"])
        if namespace.startswith("relationship."):
            type_id = namespace.removeprefix("relationship.")
            declared.setdefault(type_id, set()).update(
                names[ref["field_id"]] for ref in block["field_refs"]
            )
    return {type_id: frozenset(keys) for type_id, keys in declared.items()}


def illegal_keys(relationship_type: str, keys: Any) -> list[str]:
    """The ``keys`` a link of ``relationship_type`` may not carry; empty when all are legal.

    Raises ``KeyError`` for a type no shipped resource declares: a writer naming one has
    nothing to be checked against, which is itself the finding.
    """
    legal = declared_keys()[relationship_type] | platform_keys()
    return sorted(str(key) for key in keys if key not in legal)


def _walk(node: Any, path: str) -> Iterator[tuple[str, str, set[str]]]:
    if isinstance(node, dict):
        rel = node.get("relationshipType")
        if isinstance(rel, str) and rel and "$" not in rel and "{{" not in rel:
            keys: set[str] = set()
            for block in _METADATA_BLOCKS:
                value = node.get(block)
                if isinstance(value, dict):
                    keys.update(str(key) for key in value)
            yield path, rel, keys
        for key, value in node.items():
            yield from _walk(value, f"{path}/{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, f"{path}[{index}]")


def shipped_link_writer_files() -> list[Path]:
    """The shipped JSON that configures a link writer: pipelines, node presets, node fixtures."""
    roots = (
        REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines",
        REPO_ROOT / "extensions" / "nodes",
    )
    files: list[Path] = []
    for root in roots:
        for path in sorted(root.rglob("*.json")):
            parts = path.relative_to(root).parts
            if root.name == "pipelines" and path.name != "body.json":
                continue
            if root.name == "nodes" and "presets" not in parts and "fixtures" not in parts:
                continue
            files.append(path)
    return files


def shipped_link_writers() -> list[tuple[str, str, str, frozenset[str]]]:
    """``(file, where in it, relationship type, metadata keys)`` of every link a shipped file writes."""
    found: list[tuple[str, str, str, frozenset[str]]] = []
    for path in shipped_link_writer_files():
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        relative = str(path.relative_to(REPO_ROOT))
        for where, rel, keys in _walk(body, ""):
            found.append((relative, where, rel, frozenset(keys)))
    return found

"""Validate route answers against the agents API's component schemas (docs/api/agents.yaml).

The agents API is OpenAPI 3.1, whose schemas are JSON Schema 2020-12. The YAML document is
registered under the URI it would have beside the contracts, so its relative
``../../contracts/...`` references resolve to the shared contract schemas by
their ``$id``. Not a test module: route tests import ``validate``.
"""

from __future__ import annotations

import json
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

import jsonschema
import yaml
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

_REPO = Path(__file__).resolve().parents[4]
_C1_URI = "https://example.com/docs/api/agents.yaml"


@lru_cache(maxsize=1)
def _registry() -> Registry:
    resources: list[tuple[str, Resource]] = []
    c1 = yaml.safe_load((_REPO / "docs" / "api" / "agents.yaml").read_text())
    resources.append((_C1_URI, DRAFT202012.create_resource(c1)))
    for path in sorted((_REPO / "contracts").rglob("*.schema.json")):
        if "node_modules" in path.parts:
            continue
        document = json.loads(path.read_text())
        uri = document.get("$id") or f"https://example.com/{path.relative_to(_REPO).as_posix()}"
        resources.append((uri, DRAFT202012.create_resource(document)))
    return Registry().with_resources(resources)


@cache
def validator(component: str) -> jsonschema.Draft202012Validator:
    schema = {"$ref": f"{_C1_URI}#/components/schemas/{component}"}
    return jsonschema.Draft202012Validator(schema, registry=_registry())


def validate(component: str, instance: Any) -> None:
    """Raise jsonschema.ValidationError when ``instance`` breaks the component."""
    validator(component).validate(instance)

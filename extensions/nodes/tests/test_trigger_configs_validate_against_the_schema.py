"""Every shipped template's trigger configuration must satisfy the trigger's schema.

The Default Text Pipeline shipped a ``connector-ingest-trigger`` configuration with
``asset_types: ["document", "timed_text", "other"]`` while the node's
``config_schema`` still carried a seven-member enum written before the media-type
migration (no ``timed_text``, no ``project``, no ``other``). Nothing was broken in
the node and nothing was broken in the template on its own: the EventBridge rule
provisions from the raw config and matches fine. The break lived in the SEAM — the
``validate_node_config`` API the pipeline canvas calls on save — where an operator
opening the hydrated pipeline's trigger dialog and hitting save was refused for a
value the deployed rule was already matching. The Default Blend Pipeline had been
shipping ``project`` through the same hole since it landed.

This closes the seam repo-wide: for every ``connector-ingest-trigger`` node in every
shipped template version, the template's ``configuration`` must validate against the
node's declared ``config_schema`` exactly as the Nodes service would validate it
(jsonschema draft-07 — the same validator ``nodes/domain/validation.py`` uses).
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest
from _manifest_support import config_schema

REPO = Path(__file__).resolve().parents[3]
TRIGGER_MANIFEST = REPO / "extensions/nodes/connector-ingest-trigger/1.0.0/node-manifest.json"
TEMPLATES = REPO / "extensions/templates/resources/pipelines"


def _trigger_schema() -> dict:
    manifest = json.loads(TRIGGER_MANIFEST.read_text())
    schema = config_schema(manifest)
    assert isinstance(schema, dict) and schema, (
        f"{TRIGGER_MANIFEST}: connector-ingest-trigger declares no config_schema — "
        "if it moved, update this suite rather than deleting it."
    )
    return schema


def _trigger_usages() -> list[tuple[str, dict]]:
    """(template@version/instance, configuration) for every shipped trigger usage."""
    usages: list[tuple[str, dict]] = []
    for body_path in sorted(TEMPLATES.glob("*/*/body.json")):
        body = json.loads(body_path.read_text())
        for node in body.get("nodes", []):
            if node.get("nodeType") != "connector-ingest-trigger":
                continue
            where = (
                f"{body_path.parent.parent.name}@{body_path.parent.name}"
                f"/{node.get('instanceId', '?')}"
            )
            usages.append((where, node.get("configuration") or {}))
    assert usages, f"No connector-ingest-trigger usages found under {TEMPLATES}"
    return usages


@pytest.mark.parametrize(("where", "configuration"), _trigger_usages())
def test_template_trigger_config_validates_against_the_node_schema(where, configuration):
    validator = jsonschema.Draft7Validator(_trigger_schema())
    errors = sorted(validator.iter_errors(configuration), key=lambda e: list(e.path))
    assert not errors, (
        f"{where}: trigger configuration is refused by connector-ingest-trigger's "
        f"config_schema — the canvas save dialog (validate_node_config) would reject a "
        f"pipeline the deployed EventBridge rule is already matching. "
        f"First error: {errors[0].message}"
    )


def test_the_schema_enum_is_the_backend_media_type_enum():
    """The asset_types enum must track assets/domain/models.py MediaType.

    A trigger value outside the closed backend vocabulary can never match an
    event, and a backend value missing here is refused by the canvas dialog —
    both directions of drift are bugs.
    """
    schema = _trigger_schema()
    enum = set(schema["properties"]["asset_types"]["items"]["enum"])
    expected = {
        "video",
        "audio",
        "image",
        "timed_text",
        "document",
        "project",
        "model",
        "data",
        "archive",
        "other",
    }
    assert enum == expected, (
        f"connector-ingest-trigger asset_types enum drifted from the backend MediaType "
        f"enum: missing {sorted(expected - enum)}, extra {sorted(enum - expected)}"
    )

"""Generate the prompts event schemas and fixtures.

The prompts domain records these through its outbox and publishes them with
``shared_utilities.publish_event``, which serialises the event dataclass and adds
``event_id``, ``timestamp`` and, when present, ``tenant_id``, ``correlation_id``
and ``performed_by``. The schemas require what the consumers (Templates lineage,
the search index) read and stay open-content. Prompt versions are semantic
(``MAJOR.MINOR.PATCH``) and carry their ``bump``; deprecation is gone.

Run: ``python contracts/scripts/gen_prompt_events.py``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

EVENTS = Path(__file__).resolve().parents[1] / "events"
FIX = EVENTS / "fixtures"
SOURCE = "media-lake.prompts"

BASE_PROPS = {
    "tenant_id": {"type": "string"},
    "event_id": {"type": "string", "description": "Producer-minted uuid; consumer dedup key."},
    "timestamp": {"type": "string"},
    "correlation_id": {"type": "string"},
    "performed_by": {"type": "string"},
    "prompt_id": {"type": "string"},
}

# name -> (detail-type, description, own required, own properties, fixture own values, invalid drop)
SEMVER = {"type": "string", "pattern": "^\\d+\\.\\d+\\.\\d+$"}

SPEC: dict[str, tuple] = {
    "prompt-created": (
        "PromptCreated",
        "A prompt was created with an editable draft and no published version yet.",
        ["name"],
        {
            "name": {"type": "string"},
            "prompt_type": {"type": "string", "enum": ["standard", "segmentation"]},
            "team_id": {"type": ["string", "null"]},
            "created_by": {"type": "string"},
        },
        {"name": "Clip summary", "prompt_type": "standard", "team_id": None, "created_by": "user-aria"},
        "name",
    ),
    "prompt-updated": (
        "PromptUpdated",
        "A prompt's catalog metadata (name, description, tags) changed; content lives in versions.",
        [],
        {
            "updated_fields": {"type": "array", "items": {"type": "string"}},
            "updated_by": {"type": "string"},
        },
        {"updated_fields": ["description"], "updated_by": "user-aria"},
        "prompt_id",
    ),
    "prompt-version-published": (
        "PromptVersionPublished",
        (
            "A prompt version was published. version is semantic (MAJOR.MINOR.PATCH) and bump says "
            "which component moved, computed from the signature diff. content_digest is "
            "sha256 over the version's canonical content; the Templates lineage worker compares it "
            "against the release it imported. prompt_type and produces replace the former category "
            "and modality lists."
        ),
        ["version", "bump", "name", "content_digest", "published_by"],
        {
            "version": SEMVER,
            "bump": {"type": "string", "enum": ["major", "minor", "patch"]},
            "name": {"type": "string"},
            "content_digest": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
            "prompt_type": {"type": "string", "enum": ["standard", "segmentation"]},
            "produces": {"type": "string"},
            "input_modalities": {"type": "array", "items": {"type": "string"}},
            "pass_count": {"type": "integer", "minimum": 0},
            "published_by": {"type": "string"},
            "source_template_version": {"type": ["string", "null"]},
        },
        {
            "version": "1.2.0",
            "bump": "minor",
            "name": "Clip summary",
            "content_digest": "sha256:" + "c" * 64,
            "prompt_type": "standard",
            "produces": "text",
            "input_modalities": ["text"],
            "pass_count": 0,
            "published_by": "user-aria",
            "source_template_version": None,
        },
        "content_digest",
    ),
    "prompt-label-moved": (
        "PromptLabelMoved",
        (
            "A custom label was created, moved or deleted (new_version null). Moving a label is how a "
            "rollback is done; the reserved latest label is managed by publish and never "
            "announced here."
        ),
        ["label"],
        {
            "label": {"type": "string"},
            "previous_version": {**SEMVER, "type": ["string", "null"]},
            "new_version": {**SEMVER, "type": ["string", "null"]},
            "performed_by": {"type": "string"},
        },
        {"label": "production", "previous_version": "1.1.0", "new_version": "1.2.0", "performed_by": "user-aria"},
        "label",
    ),
    "prompt-archived": (
        "PromptArchived",
        "A prompt was archived: it is not resolvable and refuses writes until restored.",
        [],
        {"team_id": {"type": ["string", "null"]}, "archived_by": {"type": "string"}},
        {"team_id": None, "archived_by": "user-aria"},
        "prompt_id",
    ),
    "prompt-restored": (
        "PromptRestored",
        "An archived prompt was restored and is resolvable again.",
        [],
        {"restored_by": {"type": "string"}},
        {"restored_by": "user-aria"},
        "prompt_id",
    ),
}


def schema(name: str) -> dict:
    detail_type, description, required, props, _, _ = SPEC[name]
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://example.com/contracts/events/{name}.schema.json",
        "title": detail_type,
        "description": f"{description} Source {SOURCE}; open-content (unknown fields ignored).",
        "type": "object",
        "required": ["detail-type", "source", "detail"],
        "properties": {
            "detail-type": {"const": detail_type},
            "source": {"const": SOURCE},
            "detail": {
                "type": "object",
                "required": ["tenant_id", "event_id", "prompt_id", *required],
                "properties": {**BASE_PROPS, **props},
                "additionalProperties": True,
            },
        },
        "additionalProperties": True,
    }


def valid(name: str) -> dict:
    detail_type, _, _, _, own, _ = SPEC[name]
    return {
        "detail-type": detail_type,
        "source": SOURCE,
        "detail": {
            "tenant_id": "t-acme",
            "event_id": "evt-01J8Z4K2R1",
            "timestamp": "2026-08-25T10:15:00Z",
            "correlation_id": "corr-7f3a",
            "performed_by": "user-aria",
            "prompt_id": "pr-01",
            "x_extension_field": "unknown fields must be ignored, never rejected",
            **own,
        },
    }


def invalid(name: str) -> dict:
    doc = copy.deepcopy(valid(name))
    doc["detail"].pop(SPEC[name][5])
    return doc


def main() -> None:
    for name in SPEC:
        (EVENTS / f"{name}.schema.json").write_text(json.dumps(schema(name), indent=2) + "\n")
        (FIX / f"{name}.valid.json").write_text(json.dumps(valid(name), indent=2) + "\n")
        (FIX / f"{name}.invalid.json").write_text(json.dumps(invalid(name), indent=2) + "\n")
    print(f"wrote {len(SPEC)} prompt event schemas and {2 * len(SPEC)} fixtures")


if __name__ == "__main__":
    main()

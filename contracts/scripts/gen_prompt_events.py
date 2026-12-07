"""Generate the prompts event schemas and fixtures.

The prompts domain publishes these through ``shared_utilities.publish_event``,
which serialises the event dataclass and adds ``event_id``, ``timestamp`` and,
when present, ``tenant_id``, ``correlation_id`` and ``performed_by``. The
schemas require what the consumer reads and stay open-content.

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
SPEC: dict[str, tuple] = {
    "prompt-version-published": (
        "PromptVersionPublished",
        (
            "A prompt version was published. The agents SkillRegistry adds a selectable PromptTemplateRef "
            "version for pickers and publish validation. name and content_digest are additive in schema "
            "version 2; content_digest is sha256 over the version's canonical content, which the copy "
            "made at agent and skill publish is checked against."
        ),
        ["version", "name", "content_digest", "published_by"],
        {
            "version": {"type": "integer", "minimum": 1},
            "name": {"type": "string"},
            "content_digest": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
            "category": {"type": "string"},
            "input_modalities": {"type": "array", "items": {"type": "string"}},
            "output_modalities": {"type": "array", "items": {"type": "string"}},
            "published_by": {"type": "string"},
        },
        {
            "version": 3,
            "name": "Clip summary",
            "content_digest": "sha256:" + "c" * 64,
            "category": "chat",
            "input_modalities": ["text"],
            "output_modalities": ["text"],
            "published_by": "user-aria",
        },
        "content_digest",
    ),
    "prompt-version-deprecated": (
        "PromptVersionDeprecated",
        (
            "A prompt version was deprecated. It stays valid in agent and skill versions already "
            "published, and is no longer selectable."
        ),
        ["version"],
        {"version": {"type": "integer", "minimum": 1}, "deprecated_by": {"type": "string"}},
        {"version": 3, "deprecated_by": "user-aria"},
        "version",
    ),
    "prompt-archived": (
        "PromptArchived",
        "A prompt was archived. None of its versions is selectable.",
        [],
        {"team_id": {"type": ["string", "null"]}, "archived_by": {"type": "string"}},
        {"team_id": None, "archived_by": "user-aria"},
        "prompt_id",
    ),
    "prompt-restored": (
        "PromptRestored",
        "An archived prompt was restored. Its published versions are selectable again.",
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

"""The entity lifecycle event contracts, loaded for consumer conformance tests.

One definition of "the fixture for EntityTrashed" for every consumer suite, so a consumer
is fed the same document the contracts suite validates, not a hand-written lookalike.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

EVENTS = Path(__file__).resolve().parents[3] / "contracts" / "events"

#: Fixture name → detail-type.
LIFECYCLE: dict[str, str] = {
    "entity-trashed": "EntityTrashed",
    "entity-restored": "EntityRestored",
    "entity-purging": "EntityPurging",
    "entity-purged": "EntityPurged",
    "entity-merged": "EntityMerged",
}


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def valid(name: str) -> dict[str, Any]:
    return _load(EVENTS / "fixtures" / f"{name}.valid.json")


def invalid(name: str) -> dict[str, Any]:
    return _load(EVENTS / "fixtures" / f"{name}.invalid.json")


def validator(name: str) -> Draft202012Validator:
    registry = Registry().with_resources(
        (doc["$id"], Resource(contents=doc, specification=DRAFT202012))
        for doc in (_load(p) for p in EVENTS.glob("*.schema.json"))
    )
    return Draft202012Validator(_load(EVENTS / f"{name}.schema.json"), registry=registry)


def conforming(name: str) -> dict[str, Any]:
    """The valid fixture, after asserting it conforms and its sibling does not."""
    errors = list(validator(name).iter_errors(valid(name)))
    assert not errors, [e.message for e in errors]
    assert not validator(name).is_valid(invalid(name)), f"{name}: invalid fixture must fail"
    return valid(name)


def envelope(name: str) -> dict[str, Any]:
    """A fixture as EventBridge delivers it through SQS (``detail-type`` + ``detail``)."""
    fixture = conforming(name)
    return {
        "id": fixture["detail"].get("event_id", "evt"),
        "source": fixture["source"],
        "detail-type": fixture["detail-type"],
        "detail": fixture["detail"],
    }

"""The Schema Service V2 event family.

WHY THIS FILE IS SEPARATE FROM test_schema_validation.py
--------------------------------------------------------
That suite checks properties every event must have (valid 2020-12, open content,
a tenant, no `$dynamicRef`). This one checks the properties the V2 flows
*specifically* depend on, and every assertion here maps to a decision that fails
silently if it is not held:

* `AssetReclassified.classification_revision` must be **required**.
  The composition rebuild is asynchronous and EventBridge is at-least-once and
  unordered, so without a monotonic revision to compare-and-set against, a
  duplicate or a reversed `video->audio` / `audio->video` pair leaves the
  composition permanently inconsistent with the classification — and the only
  symptom is missing search results.
* `SchemaProfileUpdated.revision` must be **required**. Profile ids
  and block majors do not change when a mount is edited, so this is the only
  thing that can invalidate the compilation cache.
* **D23.15** — the tenant lifecycle events must carry `tenant_generation`, or a
  delayed `TenantCreated` can resurrect a deleted tenant's indexes.

An **optional** ordering field is a field a producer will omit, so "required" is
the whole content of these tests.
"""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator

from conftest import EVENTS_DIR, FIXTURES_DIR, load_json

#: event name -> (the field that orders it, the def it must use)
ORDERING_FIELDS: dict[str, tuple[str, str]] = {
    "asset-reclassified": ("classification_revision", "revision"),
    "schema-profile-updated": ("revision", "revision"),
    "tenant-created": ("tenant_generation", "tenantGeneration"),
    "tenant-deletion-requested": ("tenant_generation", "tenantGeneration"),
}

V2_EVENTS = [
    "block-version-published",
    "block-version-deprecated",
    "block-version-archived",
    "block-deprecated",
    "block-archived",
    "schema-profile-updated",
    "asset-reclassified",
    "tenant-created",
    "tenant-deletion-requested",
]

#: Which source each V2 event is published from. Getting this wrong is not
#: cosmetic: an EventBridge rule filters on `source`, so a consumer bound to the
#: wrong one silently never fires.
EXPECTED_SOURCES = {
    "block-version-published": "media-lake.schema",
    "block-version-deprecated": "media-lake.schema",
    "block-version-archived": "media-lake.schema",
    "block-deprecated": "media-lake.schema",
    "block-archived": "media-lake.schema",
    "schema-profile-updated": "media-lake.schema",
    "asset-reclassified": "media-lake.assets",
    "tenant-created": "media-lake.tenants",
    "tenant-deletion-requested": "media-lake.tenants",
}


def _schema(name: str) -> dict:
    return load_json(EVENTS_DIR / f"{name}.schema.json")


def _fixture(name: str) -> dict:
    return load_json(FIXTURES_DIR / f"{name}.valid.json")


def _detail_schema(name: str) -> dict:
    return _schema(name)["properties"]["detail"]


@pytest.mark.parametrize("name", V2_EVENTS)
def test_schema_and_fixture_exist(name: str) -> None:
    assert (EVENTS_DIR / f"{name}.schema.json").is_file()
    assert (FIXTURES_DIR / f"{name}.valid.json").is_file()


@pytest.mark.parametrize("name", V2_EVENTS)
def test_source_is_pinned_by_const(name: str) -> None:
    """An EventBridge rule filters on `source`; a wrong one never fires."""
    src = _schema(name)["properties"]["source"]
    assert src.get("const") == EXPECTED_SOURCES[name], (
        f"{name}: source must be pinned to {EXPECTED_SOURCES[name]!r}"
    )


@pytest.mark.parametrize("name", V2_EVENTS)
def test_detail_type_matches_the_title(name: str) -> None:
    schema = _schema(name)
    assert schema["properties"]["detail-type"]["const"] == schema["title"]


@pytest.mark.parametrize(("name", "field", "ref"), [(k, *v) for k, v in ORDERING_FIELDS.items()])
def test_ordering_field_is_required(name: str, field: str, ref: str) -> None:
    detail = _detail_schema(name)
    assert field in detail["required"], (
        f"{name}.{field} must be REQUIRED, not optional — an optional ordering field is one a "
        "producer will omit, and then the consumer cannot be idempotent under at-least-once, "
        "unordered delivery"
    )
    target = detail["properties"][field].get("$ref", "")
    assert target.endswith(f"/{ref}"), (
        f"{name}.{field} must use common.defs $defs/{ref} so its monotonic semantics are stated "
        f"once rather than re-described per event (got {target!r})"
    )


@pytest.mark.parametrize(("name", "field", "_ref"), [(k, *v) for k, v in ORDERING_FIELDS.items()])
def test_event_missing_its_ordering_field_is_rejected(name: str, field: str, _ref: str) -> None:
    """The negative case. Required-ness has to be observable, not declared."""
    validator = Draft202012Validator(_schema(name))
    fixture = json.loads(json.dumps(_fixture(name)))
    del fixture["detail"][field]
    assert not validator.is_valid(fixture), (
        f"{name} validated without {field} — the ordering guarantee is not enforced"
    )


def test_asset_reclassified_carries_the_probe_staleness_guard() -> None:
    """A late probe must not revert a newer classification."""
    props = _detail_schema("asset-reclassified")["properties"]
    assert "source_representation_generation" in props, (
        "a probe-driven reassignment needs the generation it observed, or a late probe from an "
        "older ingest silently reverts a newer registration or manual reclassify"
    )


def test_block_version_events_cover_every_lifecycle_edge() -> None:
    """The block-version lifecycle transition table must be observable end to end."""
    lifecycle = load_json(EVENTS_DIR.parent / "schema" / "lifecycle.json")
    emitted: set[str] = set()
    for spec in lifecycle["lifecycles"].values():
        for transition in spec["transitions"]:
            emitted.update(transition["emits"])
    titles = {_schema(name)["title"] for name in V2_EVENTS}
    # Every edge, the block-lineage ones included: the Templates lineage consumer
    # subscribes to BlockArchived, and a consumer of an event with no contract has
    # nothing to validate against.
    missing = emitted - titles
    assert not missing, (
        f"lifecycle.json emits {sorted(missing)} but no event contract defines them — a "
        "transition that emits nothing cannot be observed"
    )


def test_published_event_does_not_claim_per_tenant_indexing() -> None:
    """Publication is global; each tenant's index is reconciled on its own."""
    published = _schema("block-version-published")
    assert "mapping_ready" not in published["properties"]["detail"]["properties"]
    assert "ContentIndexReconciled" in json.dumps(published), (
        "the published event should point readers at the per-tenant indexing signal"
    )


def test_supersedes_major_is_not_a_retirement() -> None:
    """majors coexist; a newer one does not retire an older one."""
    prop = _detail_schema("block-version-published")["properties"]["supersedes_major"]
    assert "retire" in prop["description"].lower() or "pinning" in prop["description"].lower(), (
        "supersedes_major needs to say explicitly that it is lineage information, not a "
        "retirement — otherwise a consumer stops resolving a major that mounts still pin"
    )


@pytest.mark.parametrize("name", V2_EVENTS)
def test_no_closed_content(name: str) -> None:
    """Events are open; only the API's request bodies are closed."""
    raw = json.dumps(_schema(name))
    assert '"additionalProperties": false' not in raw, (
        f"{name}: an event must not be closed — a producer adding a field must not break a consumer"
    )

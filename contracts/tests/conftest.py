"""Shared fixtures for the contracts conformance suite (Python side).

Validates with ``jsonschema`` major version 4 against JSON Schema draft
2020-12, mirroring what the Python middleware, the entities projector, and
the sfn_generator use at runtime.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
EVENTS_DIR = CONTRACTS_DIR / "events"
FIXTURES_DIR = EVENTS_DIR / "fixtures"
ERRORS_DIR = CONTRACTS_DIR / "errors"
HEALTH_DIR = CONTRACTS_DIR / "health"

# Event name -> (schema file, fixture file)
EVENT_CONTRACTS: dict[str, tuple[str, str]] = {
    "connector-created": ("connector-created.schema.json", "connector-created.valid.json"),
    "connector-updated": ("connector-updated.schema.json", "connector-updated.valid.json"),
    "connector-enabled": ("connector-enabled.schema.json", "connector-enabled.valid.json"),
    "connector-disabled": ("connector-disabled.schema.json", "connector-disabled.valid.json"),
    "connector-deleted": ("connector-deleted.schema.json", "connector-deleted.valid.json"),
    "node-run-started": ("node-run-started.schema.json", "node-run-started.valid.json"),
    "step-failure-handled": (
        "step-failure-handled.schema.json",
        "step-failure-handled.valid.json",
    ),
    "node-run-completed": ("node-run-completed.schema.json", "node-run-completed.valid.json"),
    # The reused shape (replay/reuse short-circuit). Covered separately because
    # the executed-only fixture left the gate blind to the STEP_REUSED
    # vocabulary — the producers emitted a value the schema did not allow and
    # no test could see it.
    "node-run-completed-reused": (
        "node-run-completed.schema.json",
        "node-run-completed.reused.valid.json",
    ),
    "asset-metadata-updated": (
        "asset-metadata-updated.schema.json",
        "asset-metadata-updated.valid.json",
    ),
    "entity-metadata-updated": (
        "entity-metadata-updated.schema.json",
        "entity-metadata-updated.valid.json",
    ),
    "metadata-alias-updated": (
        "metadata-alias-updated.schema.json",
        "metadata-alias-updated.valid.json",
    ),
    # A segment lane's `restored` move (live-source-read-efficiency): grain=segment,
    # a human actor, no from_version (a range restore has no single predecessor).
    "metadata-alias-updated-segment-restore": (
        "metadata-alias-updated.schema.json",
        "metadata-alias-updated.segment-restore.valid.json",
    ),
    "representation-registered": (
        "representation-registered.schema.json",
        "representation-registered.valid.json",
    ),
    "representation-removed": (
        "representation-removed.schema.json",
        "representation-removed.valid.json",
    ),
    "media-window-ready": (
        "media-window-ready.schema.json",
        "media-window-ready.valid.json",
    ),
    "asset-media-timeline-changed": (
        "asset-media-timeline-changed.schema.json",
        "asset-media-timeline-changed.valid.json",
    ),
    "asset-permanently-deleted": (
        "asset-permanently-deleted.schema.json",
        "asset-permanently-deleted.valid.json",
    ),
    # Source renditions: a snapshot write and an attach.
    "asset-source-renditions-changed": (
        "asset-source-renditions-changed.schema.json",
        "asset-source-renditions-changed.valid.json",
    ),
    "asset-source-renditions-changed-attach": (
        "asset-source-renditions-changed.schema.json",
        "asset-source-renditions-changed.attach.valid.json",
    ),
    # TAMS store events: source media-lake.connectors, one asset per
    # event, the shared envelope of tams-event-envelope.schema.json.
    "tams-flow-segments-added": (
        "tams-flow-segments-added.schema.json",
        "tams-flow-segments-added.valid.json",
    ),
    "tams-flow-segments-deleted": (
        "tams-flow-segments-deleted.schema.json",
        "tams-flow-segments-deleted.valid.json",
    ),
    "tams-flow-created": ("tams-flow-created.schema.json", "tams-flow-created.valid.json"),
    "tams-flow-updated": ("tams-flow-updated.schema.json", "tams-flow-updated.valid.json"),
    "tams-flow-deleted": ("tams-flow-deleted.schema.json", "tams-flow-deleted.valid.json"),
    "tams-source-created": ("tams-source-created.schema.json", "tams-source-created.valid.json"),
    "tams-source-updated": ("tams-source-updated.schema.json", "tams-source-updated.valid.json"),
    "tams-source-deleted": ("tams-source-deleted.schema.json", "tams-source-deleted.valid.json"),
    "tams-source-watched": ("tams-source-watched.schema.json", "tams-source-watched.valid.json"),
    "tams-source-idle": ("tams-source-idle.schema.json", "tams-source-idle.valid.json"),
    "tams-renditions-refresh-due": (
        "tams-renditions-refresh-due.schema.json",
        "tams-renditions-refresh-due.valid.json",
    ),
    "tams-derived-source-created": (
        "tams-derived-source-created.schema.json",
        "tams-derived-source-created.valid.json",
    ),
    # ---------------------------------------------------------------------- #
    # Schema Service V2 family. Source media-lake.schema unless
    # noted. Every one of these carries a MANDATORY ordering/idempotency field,
    # because an optional one is a field a producer will omit:
    #
    #   asset-reclassified        -> classification_revision  (D23.12)
    #   tenant-*                  -> tenant_generation        (D23.15)
    #
    # The block-version-* trio makes the lifecycle transition table observable:
    # every legal edge emits exactly one of them.
    # ---------------------------------------------------------------------- #
    "block-version-published": (
        "block-version-published.schema.json",
        "block-version-published.valid.json",
    ),
    "block-version-deprecated": (
        "block-version-deprecated.schema.json",
        "block-version-deprecated.valid.json",
    ),
    "block-version-archived": (
        "block-version-archived.schema.json",
        "block-version-archived.valid.json",
    ),
    # Search -> Config: the binding revision derive_bindings emits; `revision` is the
    # ordering field.
    "projection-revision-activated": (
        "projection-revision-activated.schema.json",
        "projection-revision-activated.valid.json",
    ),
    # A block's mutable presentation PATCH (spec schema-single-version): the
    # entity type catalog and read-plane display bindings refresh from it without a
    # publish. `updated_at` is the ordering fact.
    "block-presentation-updated": (
        "block-presentation-updated.schema.json",
        "block-presentation-updated.valid.json",
    ),
    # A block's index-affecting settings changed in place (indexing, loose_blob_index,
    # applies_to): the content-index reconcile and the entity read plane consume it.
    "block-settings-updated": (
        "block-settings-updated.schema.json",
        "block-settings-updated.valid.json",
    ),
    # Per-tenant content indexes (spec schema-single-version, design section 10): the
    # reconciler's run announcement and its erasure ack. `revision` per (tenant_id,
    # family) is the ordering field; the ack shares its shape with the templates ack.
    "content-index-reconciled": (
        "content-index-reconciled.schema.json",
        "content-index-reconciled.valid.json",
    ),
    "tenant-data-erased": (
        "tenant-data-erased.schema.json",
        "tenant-data-erased.valid.json",
    ),
    # Activity service: the audit domain's erasure ack and the authorizer's
    # FGAC-denial fact.
    "tenant-erasure-verified": (
        "tenant-erasure-verified.schema.json",
        "tenant-erasure-verified.valid.json",
    ),
    "fgac-denial": (
        "fgac-denial.schema.json",
        "fgac-denial.valid.json",
    ),
    "tenant-activated": (
        "tenant-activated.schema.json",
        "tenant-activated.valid.json",
    ),
    "integration-authorization-lost": (
        "integration-authorization-lost.schema.json",
        "integration-authorization-lost.valid.json",
    ),
    "integration-reconnect-required": (
        "integration-reconnect-required.schema.json",
        "integration-reconnect-required.valid.json",
    ),
    "asset-reclassified": (
        "asset-reclassified.schema.json",
        "asset-reclassified.valid.json",
    ),
    # Tenant lifecycle: source media-lake.tenants. Note that
    # backend/src/config/domain/events.py carries duplicate TenantCreated /
    # TenantDeleted dataclasses with source media-lake.config that NOTHING
    # publishes — a consumer bound to that source would never fire.
    "tenant-created": ("tenant-created.schema.json", "tenant-created.valid.json"),
    "tenant-deletion-requested": (
        "tenant-deletion-requested.schema.json",
        "tenant-deletion-requested.valid.json",
    ),
    # Inbound webhooks: the ingress output and the
    # trigger worker's refusal that closes a webhook delivery's run status.
    "webhook-received": ("webhook-received.schema.json", "webhook-received.valid.json"),
    "trigger-rejected": ("trigger-rejected.schema.json", "trigger-rejected.valid.json"),
    # Entity-view lifecycle family (source
    # media-lake.entities). Identifiers only — never definition bodies.
    "entity-view-published": (
        "entity-view-published.schema.json",
        "entity-view-published.valid.json",
    ),
    "entity-view-archived": (
        "entity-view-archived.schema.json",
        "entity-view-archived.valid.json",
    ),
    "entity-view-rolled-back": (
        "entity-view-rolled-back.schema.json",
        "entity-view-rolled-back.valid.json",
    ),
    # Resource identity family. Emitted by every
    # OWNER service from its DynamoDB stream off the nameRevision / tombstone
    # row written in the owner's transaction, so a committed rename or delete
    # is always announced and projectors can replay the full name timeline.
    "resource-renamed": ("resource-renamed.schema.json", "resource-renamed.valid.json"),
    "entity-created": ("entity-created.schema.json", "entity-created.valid.json"),
    # An open-identity link's in-place description update.
    "relationship-updated": (
        "relationship-updated.schema.json",
        "relationship-updated.valid.json",
    ),
    # Entity lifecycle family: Trash, restore, purge and merge.
    # EntityDeleted stays the projection-removal trigger; its schema is entity-deleted.
    "entity-trashed": ("entity-trashed.schema.json", "entity-trashed.valid.json"),
    "entity-restored": ("entity-restored.schema.json", "entity-restored.valid.json"),
    "entity-purging": ("entity-purging.schema.json", "entity-purging.valid.json"),
    "entity-purged": ("entity-purged.schema.json", "entity-purged.valid.json"),
    "entity-merged": ("entity-merged.schema.json", "entity-merged.valid.json"),
    "resource-deleted": ("resource-deleted.schema.json", "resource-deleted.valid.json"),
    # Collections redesign (T0.2): Collections, Search, document, entity and lifecycle events.
    "collection-created": ("collection-created.schema.json", "collection-created.valid.json"),
    "collection-updated": ("collection-updated.schema.json", "collection-updated.valid.json"),
    "collection-moved": ("collection-moved.schema.json", "collection-moved.valid.json"),
    "collection-deleted": ("collection-deleted.schema.json", "collection-deleted.valid.json"),
    "collection-recovered": ("collection-recovered.schema.json", "collection-recovered.valid.json"),
    "collection-purged": ("collection-purged.schema.json", "collection-purged.valid.json"),
    "collection-access-changed": (
        "collection-access-changed.schema.json",
        "collection-access-changed.valid.json",
    ),
    "collection-granted": ("collection-granted.schema.json", "collection-granted.valid.json"),
    "collection-grant-revoked": (
        "collection-grant-revoked.schema.json",
        "collection-grant-revoked.valid.json",
    ),
    "collection-owner-changed": (
        "collection-owner-changed.schema.json",
        "collection-owner-changed.valid.json",
    ),
    "collection-item-added": (
        "collection-item-added.schema.json",
        "collection-item-added.valid.json",
    ),
    "collection-item-removed": (
        "collection-item-removed.schema.json",
        "collection-item-removed.valid.json",
    ),
    "collection-rule-state-changed": (
        "collection-rule-state-changed.schema.json",
        "collection-rule-state-changed.valid.json",
    ),
    "saved-match-hit": ("saved-match-hit.schema.json", "saved-match-hit.valid.json"),
    "saved-match-miss": ("saved-match-miss.schema.json", "saved-match-miss.valid.json"),
    "saved-match-backfill-completed": (
        "saved-match-backfill-completed.schema.json",
        "saved-match-backfill-completed.valid.json",
    ),
    "saved-match-failed": ("saved-match-failed.schema.json", "saved-match-failed.valid.json"),
    "document-indexed": ("document-indexed.schema.json", "document-indexed.valid.json"),
    "document-deleted": ("document-deleted.schema.json", "document-deleted.valid.json"),
    "entity-deleted": ("entity-deleted.schema.json", "entity-deleted.valid.json"),
    "member-removed": ("member-removed.schema.json", "member-removed.valid.json"),
    "user-deleted": ("user-deleted.schema.json", "user-deleted.valid.json"),
    "team-deleted": ("team-deleted.schema.json", "team-deleted.valid.json"),
}


# Event name -> (schema file, fixture file) that MUST fail validation. Each TAMS event's
# invalid fixture drops event_group_id: an ordered trigger accepts only enveloped events.
EVENT_INVALID_CONTRACTS: dict[str, tuple[str, str]] = {
    # Drops integration_id: a consumer cannot tell which integration to reconnect.
    "integration-authorization-lost": (
        "integration-authorization-lost.schema.json",
        "integration-authorization-lost.invalid.json",
    ),
    # Drops integration_id: the notice cannot say which integration to reconnect.
    "integration-reconnect-required": (
        "integration-reconnect-required.schema.json",
        "integration-reconnect-required.invalid.json",
    ),
    # Drops source_id and source_type: the graph worker cannot match the edge's tail.
    "relationship-updated": (
        "relationship-updated.schema.json",
        "relationship-updated.invalid.json",
    ),
    "tams-flow-segments-added": (
        "tams-flow-segments-added.schema.json",
        "tams-flow-segments-added.invalid.json",
    ),
    "tams-flow-segments-deleted": (
        "tams-flow-segments-deleted.schema.json",
        "tams-flow-segments-deleted.invalid.json",
    ),
    "tams-flow-created": ("tams-flow-created.schema.json", "tams-flow-created.invalid.json"),
    "tams-flow-updated": ("tams-flow-updated.schema.json", "tams-flow-updated.invalid.json"),
    "tams-flow-deleted": ("tams-flow-deleted.schema.json", "tams-flow-deleted.invalid.json"),
    "tams-source-created": ("tams-source-created.schema.json", "tams-source-created.invalid.json"),
    "tams-source-updated": ("tams-source-updated.schema.json", "tams-source-updated.invalid.json"),
    "tams-source-deleted": ("tams-source-deleted.schema.json", "tams-source-deleted.invalid.json"),
    "tams-source-watched": ("tams-source-watched.schema.json", "tams-source-watched.invalid.json"),
    "tams-source-idle": ("tams-source-idle.schema.json", "tams-source-idle.invalid.json"),
    "tams-renditions-refresh-due": (
        "tams-renditions-refresh-due.schema.json",
        "tams-renditions-refresh-due.invalid.json",
    ),
    "collection-created": ("collection-created.schema.json", "collection-created.invalid.json"),
    "collection-access-changed": (
        "collection-access-changed.schema.json",
        "collection-access-changed.invalid.json",
    ),
    "collection-item-added": (
        "collection-item-added.schema.json",
        "collection-item-added.invalid.json",
    ),
    "saved-match-hit": ("saved-match-hit.schema.json", "saved-match-hit.invalid.json"),
    "document-indexed": ("document-indexed.schema.json", "document-indexed.invalid.json"),
    "tenant-erasure-verified": (
        "tenant-erasure-verified.schema.json",
        "tenant-erasure-verified.invalid.json",
    ),
    "fgac-denial": ("fgac-denial.schema.json", "fgac-denial.invalid.json"),
}


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="session")
def all_schema_paths() -> list[Path]:
    """Every *.schema.json in the library (events, shared defs, errors, health)."""
    paths = sorted(EVENTS_DIR.glob("*.schema.json"))
    paths += sorted(ERRORS_DIR.glob("*.schema.json"))
    paths += sorted(HEALTH_DIR.glob("*.schema.json"))
    assert paths, "no schemas found — layout broken"
    return paths


@pytest.fixture(scope="session")
def registry(all_schema_paths: list[Path]) -> Registry:
    """A referencing registry keyed by each schema's $id."""
    resources = []
    for path in all_schema_paths:
        contents = load_json(path)
        resources.append((contents["$id"], Resource(contents=contents, specification=DRAFT202012)))
    return Registry().with_resources(resources)


@pytest.fixture(scope="session")
def validators(registry: Registry) -> dict[str, Draft202012Validator]:
    """One draft-2020-12 validator per event contract, ref-resolving via the registry."""
    result: dict[str, Draft202012Validator] = {}
    for name, (schema_file, _fixture) in EVENT_CONTRACTS.items():
        schema = load_json(EVENTS_DIR / schema_file)
        result[name] = Draft202012Validator(schema, registry=registry)
    return result


@pytest.fixture(scope="session")
def fixtures() -> dict[str, dict]:
    return {
        name: load_json(FIXTURES_DIR / fixture_file)
        for name, (_schema, fixture_file) in EVENT_CONTRACTS.items()
    }


@pytest.fixture(scope="session")
def error_registry() -> dict:
    return load_json(ERRORS_DIR / "error-classes.json")


@pytest.fixture(scope="session")
def error_registry_schema() -> dict:
    return load_json(ERRORS_DIR / "error-classes.schema.json")


@pytest.fixture(scope="session")
def health_registry() -> dict:
    return load_json(HEALTH_DIR / "health-bands.json")


@pytest.fixture(scope="session")
def health_registry_schema() -> dict:
    return load_json(HEALTH_DIR / "health-bands.schema.json")


@pytest.fixture(scope="session")
def consumer_manifest() -> dict:
    return load_json(CONTRACTS_DIR / "consumers.json")

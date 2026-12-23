"""Python conformance suite for the contracts library.

Covers the event-schema acceptance criteria from the Python consumers' side
(Python middleware, entities projector, sfn_generator):

* every schema is valid JSON Schema draft 2020-12 (jsonschema major 4);
* every golden fixture validates against its schema;
* open-content: ``additionalProperties: false`` is forbidden and unknown
  fields pass validation;
* no ``$dynamicRef`` / ``$vocabulary`` anywhere;
* exactly six error classes with retryability + backoff parameters;
* pipeline identity = {pipelineId, manifestDigest, pipelineVersion? | draftId?}
  with exactly one of the last two set;
* ``created_by_run_id == node_run_id`` join invariant across event families;
* the consumer manifest registers the complete expected consumer set.
"""

from __future__ import annotations

import json
import re
from importlib.metadata import version as package_version

import pytest
from jsonschema import Draft202012Validator

from conftest import EVENT_CONTRACTS, EVENT_INVALID_CONTRACTS, EVENTS_DIR, FIXTURES_DIR, load_json

DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"

EXPECTED_ERROR_CLASSES = {
    "NodeThrottledError",
    "NodeTransientError",
    "NodePermanentError",
    "NodeTimeoutError",
    "NodeContractError",
    "NodeCredentialError",
}

EXPECTED_CONSUMERS = {
    # The integrations token refresh worker produces IntegrationAuthorizationLost; its
    # suite validates the event it builds, so a schema edit re-runs it.
    "integrations-token-refresh-producer",
    # The connectors domain reads that event to show 'reconnect' on the connectors that
    # use the integration; its suite reads the contract's valid fixture.
    "connectors-integration-authorization-consumer",
    # The notifications domain reads IntegrationReconnectRequired (the connectors worker
    # publishes it) and tells the tenant's administrators; its suite reads the valid fixture.
    "notifications-integration-authorization-bridge",
    # The connectors domain produces the connector lifecycle events; its suite builds
    # each one as the API records it and validates it, so a schema edit re-runs it.
    "connectors-lifecycle-producer",
    # The assets domain projects those events into its storage roots; its suite reads
    # schema-valid samples, so a schema edit re-runs it.
    "assets-storage-root-projection",
    # Collections redesign event consumers and producers (T0.2).
    "collections-event-relay",
    "collections-saved-match-consumer",
    "collections-path-rewrite",
    "collections-lifecycle-consumers",
    "collections-erasure-sweeper",
    "auth-collection-access-projection",
    "auth-projection-erasure",
    "search-saved-match-erasure",
    "websocket-collection-realtime",
    "notifications-collection-grants",
    "audit-collection-events",
    "assets-collection-ids",
    "entities-collection-ids",
    "pipelines-collection-triggers",
    "search-saved-match-worker",
    "search-saved-match-backfill-worker",
    "assets-document-events-producer",
    "entities-document-events-producer",
    "tenants-users-teams-lifecycle-producers",
    "node-middleware-python",
    "node-middleware-js",
    "entities-projector",
    "sfn-generator",
    # Health vocabulary bindings — one per runtime. Each hardcodes the four bands
    # and five lifecycle states (no runtime can read the contract) and each has a
    # conformance test diffing itself against health-bands.json. Registering them
    # here is what makes a vocabulary edit re-run every binding's suite.
    "health-vocabulary-python",
    "health-vocabulary-node",
    "health-vocabulary-frontend",
    # Node condition evaluators — one per runtime, both running the shared fixture
    # table in contracts/node-conditions, so a grammar or fixture edit re-runs both.
    "node-conditions-python",
    "node-conditions-frontend",
    # The context-payload consumer. Its suite already validated both fixtures
    # against the schema, but behind pytest.importorskip("jsonschema") and
    # outside this registry — so it skipped silently wherever the validator was
    # absent and no contract edit re-ran it.
    "interface-agent-runtime",
    # Hand-off 1 is a Python Protocol rather than JSON. Its golden normalized
    # fixture and fake-client conformance suite make interface changes visible.
    "tams-client-interface",
    # The integrations service's TAMS connection probe uses the shared client's token
    # grant, GET /service and credential rules; a change there reruns its suite.
    "integrations-tams-probe",
    # The connector hooks-queue message (webhook-triggered ingest for live TAMS sources).
    # Its producer (the webhooks ingress) and consumer (the TAMS worker's notify) are
    # checked against one schema, so neither can drift from the other.
    "connector-notification-contract",
    "box-notification-contract",
    "gcs-notification-contract",
    "azure-notification-contract",
    # Its producer: the webhooks ingress's connector branch, driven with one store
    # delivery per subscribed event and validated against that schema.
    "webhooks-connector-ingress",
    # The TAMS connector worker: its translator reads the hooks queue, and every TAMS
    # store event it publishes is validated against copies of the event schemas.
    "tams-connector-translator",
    # The m2cv6 transcript document (final_transcript.json). Its producer, its load-output
    # readers and the parity scorer each used to carry their own copy of the shape, tested
    # only against itself; the conformance suite checks all of them against one schema.
    "diarization-transcript",
    # Agent Fabric consumers (events and the cross-domain
    # reads). Registering them here is what makes a watched Agent Fabric contract
    # change re-run each one's conformance command.
    "reviews-agent-events",
    "templates-lineage-events",
    "agents-task-callback",
    "notifications-agent-bridge",
    "audit-agent-events",
    "auth-run-auth-projection",
    "agents-cross-domain-reads",
    "templates-prompt-lineage",
    "prompts-bindings-projection",
    # The canonical speech-transcript.v1 document (self-hosted speech models).
    # Written by the MOSS serving container (one window) and rewritten by the two
    # stitch/link nodes (asset-wide); both nodes validate it with the contract's own
    # validate.py. Registering the nodes here runs their suites when the contract changes.
    "stitch-diarized-windows",
    "link-speakers-by-voiceprint",
    # Search cross-service event consumers: the config project-binding revision and
    # the search derive-bindings workers each validate the event they consume.
    # The indexes content-index reconciler routes block publishes and tenant lifecycle
    # events into per-family FIFO runs (spec schema-single-version, design 7.4).
    "indexes-content-index-reconcile",
    "assets-tenant-erasure",
    "config-tenant-erasure",
    "connectors-tenant-erasure",
    "permissions-tenant-erasure",
    "notifications-tenant-erasure",
    "tenants-activate-tenant",
    "entities-project-schema-types",
    "entities-revalidate-views",
    "assets-project-namespace-eligibility",
    "config-project-binding-revision",
    "search-derive-bindings",
    "search-reregister-saved-matches",
    # The platform reference (segments plan): three implementations of $defs/ref and
    # its canonical key, each asserting events/fixtures/ref-key.golden.json, so a vector
    # or $def change re-runs all three and a cross-language drift fails on the side that
    # drifted.
    "ref-key-python",
    "ref-key-node-core",
    "ref-key-frontend",
    # Entity lifecycle event consumers. Each runs a backend suite
    # that feeds the lifecycle fixtures through the real handler.
    "entities-search-indexer",
    "entities-embedding-worker",
    "entities-graph-sync",
    "entities-read-plane",
    "entities-activity-purge",
    "assets-entity-link-indexers",
    "assets-source-copy-tags",
    # Release flags: the Python mirror of the catalog and the Config routes that serve it.
    "release-flags-python",
    "release-flags-frontend",
    "config-release-flags",
    # The identity proposal outbox: the reviews worker turns each
    # IdentityProposalOpened / Closed / ApplyFailed into the tenant's review item.
    "reviews-identity-proposal-events",
    # The assets domain's storage-tiering events: the suite
    # builds each one as the routes and follow-ups publish it and validates it against
    # its schema, so a schema edit re-runs it.
    "assets-storage-tiering-producer",
    # Removing one representation: the assets route publishes RepresentationRemoved and
    # the asset indexer rebuilds the document on it; the suites validate the real event
    # and the indexer's routing against the schema and fixture.
    "assets-representation-removal",
}


def walk(node):
    """Yield every dict node in a JSON document, depth-first."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


# ---------------------------------------------------------------------------
# Tooling pin (AC 8)
# ---------------------------------------------------------------------------


def test_jsonschema_major_version_is_4():
    installed = package_version("jsonschema")
    major = int(installed.split(".")[0])
    assert major == 4, f"contract requires jsonschema major 4, found {installed}"


# ---------------------------------------------------------------------------
# Schema well-formedness (AC 1, 8)
# ---------------------------------------------------------------------------


def test_all_schemas_declare_draft_2020_12(all_schema_paths):
    for path in all_schema_paths:
        schema = load_json(path)
        assert schema.get("$schema") == DRAFT_2020_12, f"{path.name} must declare draft 2020-12"
        assert "$id" in schema, f"{path.name} must declare an $id"


def test_all_schemas_are_valid_draft_2020_12(all_schema_paths):
    for path in all_schema_paths:
        Draft202012Validator.check_schema(load_json(path))


def test_no_dynamic_ref_or_vocabulary(all_schema_paths):
    for path in all_schema_paths:
        text = path.read_text(encoding="utf-8")
        assert "$dynamicRef" not in text, f"{path.name} uses forbidden $dynamicRef"
        assert "$dynamicAnchor" not in text, f"{path.name} uses forbidden $dynamicAnchor"
        assert "$vocabulary" not in text, f"{path.name} uses forbidden $vocabulary"


# ---------------------------------------------------------------------------
# Open-content validation (AC 5)
# ---------------------------------------------------------------------------


def test_additional_properties_false_is_forbidden(all_schema_paths):
    for path in all_schema_paths:
        for node in walk(load_json(path)):
            assert node.get("additionalProperties") is not False, (
                f"{path.name}: additionalProperties:false is forbidden — "
                "contracts are open-content (must-ignore)"
            )
            assert node.get("unevaluatedProperties") is not False, (
                f"{path.name}: unevaluatedProperties:false is forbidden — "
                "contracts are open-content (must-ignore)"
            )


def test_unknown_fields_pass_validation(validators, fixtures):
    for name, validator in validators.items():
        instance = json.loads(json.dumps(fixtures[name]))
        instance["x_totally_unknown_top_level"] = {"nested": True}
        instance["detail"]["x_totally_unknown_detail_field"] = ["future", "fields"]
        errors = list(validator.iter_errors(instance))
        assert not errors, f"{name}: unknown fields must pass validation: {errors}"


# ---------------------------------------------------------------------------
# Golden fixtures (AC 1)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(EVENT_CONTRACTS))
def test_golden_fixture_validates(name, validators, fixtures):
    errors = list(validators[name].iter_errors(fixtures[name]))
    assert not errors, f"{name} golden fixture invalid: {[e.message for e in errors]}"


@pytest.mark.parametrize("name", sorted(EVENT_INVALID_CONTRACTS))
def test_invalid_fixture_is_refused(name, registry):
    schema_file, fixture_file = EVENT_INVALID_CONTRACTS[name]
    validator = Draft202012Validator(load_json(EVENTS_DIR / schema_file), registry=registry)
    assert list(validator.iter_errors(load_json(FIXTURES_DIR / fixture_file))), (
        f"{name} invalid fixture passed validation"
    )


# ---------------------------------------------------------------------------
# Pipeline identity (AC 6)
# ---------------------------------------------------------------------------


def _pipeline_identity_validator(validators):
    common = load_json(EVENTS_DIR / "common.defs.schema.json")
    return Draft202012Validator(
        {
            "$schema": DRAFT_2020_12,
            "$ref": "#/$defs/pipelineIdentity",
            "$defs": common["$defs"],
        }
    )


BASE_IDENTITY = {
    "pipelineId": "pl-1",
    "manifestDigest": "sha256:" + "0" * 64,
}


def test_pipeline_identity_requires_exactly_one_of_version_or_draft(validators):
    validator = _pipeline_identity_validator(validators)

    assert validator.is_valid({**BASE_IDENTITY, "pipelineVersion": 3})
    assert validator.is_valid({**BASE_IDENTITY, "draftId": "draft-1"})
    # Neither set → invalid
    assert not validator.is_valid(dict(BASE_IDENTITY))
    # Both set → invalid
    assert not validator.is_valid({**BASE_IDENTITY, "pipelineVersion": 3, "draftId": "draft-1"})
    # Missing digest → invalid
    assert not validator.is_valid({"pipelineId": "pl-1", "pipelineVersion": 3})
    # Malformed digest → invalid
    assert not validator.is_valid(
        {"pipelineId": "pl-1", "manifestDigest": "md5:abc", "pipelineVersion": 3}
    )


def test_fixture_pipeline_identities_use_exactly_one_variant(fixtures):
    for name in ("node-run-started", "node-run-completed"):
        pipeline = fixtures[name]["detail"]["pipeline"]
        variants = [k for k in ("pipelineVersion", "draftId") if k in pipeline]
        assert len(variants) == 1, f"{name}: expected exactly one identity variant, got {variants}"


# ---------------------------------------------------------------------------
# Join invariant: created_by_run_id == node_run_id (AC 7)
# ---------------------------------------------------------------------------


def test_created_by_run_id_joins_node_run_id_across_families(fixtures):
    node_run_id = fixtures["node-run-started"]["detail"]["node_run_id"]

    assert fixtures["node-run-completed"]["detail"]["node_run_id"] == node_run_id

    assert fixtures["asset-metadata-updated"]["detail"]["created_by_run_id"] == node_run_id

    alias_actor = fixtures["metadata-alias-updated"]["detail"]["actor"]
    assert alias_actor["run_id"] == node_run_id

    produced_by = fixtures["representation-registered"]["detail"]["produced_by"]
    assert produced_by["nodeRunId"] == node_run_id


def test_metadata_events_require_exactly_one_author_field(validators, fixtures):
    for name in ("asset-metadata-updated", "entity-metadata-updated"):
        validator = validators[name]
        base = json.loads(json.dumps(fixtures[name]))
        detail = base["detail"]
        detail.pop("created_by_run_id", None)
        detail.pop("created_by", None)

        # Neither author field → invalid
        assert not validator.is_valid(base), f"{name}: authorless event must be invalid"

        # Exactly one → valid
        with_run = json.loads(json.dumps(base))
        with_run["detail"]["created_by_run_id"] = "nr-1"
        assert validator.is_valid(with_run)

        with_user = json.loads(json.dumps(base))
        with_user["detail"]["created_by"] = "user-1"
        assert validator.is_valid(with_user)

        # Both → invalid
        with_both = json.loads(json.dumps(base))
        with_both["detail"]["created_by_run_id"] = "nr-1"
        with_both["detail"]["created_by"] = "user-1"
        assert not validator.is_valid(with_both), f"{name}: dual-author event must be invalid"


# ---------------------------------------------------------------------------
# Error classes (AC 2)
# ---------------------------------------------------------------------------


def test_error_registry_validates_against_its_schema(error_registry, error_registry_schema):
    Draft202012Validator.check_schema(error_registry_schema)
    validator = Draft202012Validator(error_registry_schema)
    errors = list(validator.iter_errors(error_registry))
    assert not errors, f"error-classes.json invalid: {[e.message for e in errors]}"


def test_exactly_six_error_classes(error_registry):
    names = [c["name"] for c in error_registry["classes"]]
    assert len(names) == 6
    assert len(set(names)) == 6, "duplicate error class names"
    assert set(names) == EXPECTED_ERROR_CLASSES


def test_error_classes_declare_retryability_and_backoff(error_registry):
    for cls in error_registry["classes"]:
        assert isinstance(cls["retryable"], bool), cls["name"]
        backoff = cls["backoff"]
        assert backoff["maxAttempts"] >= 1, cls["name"]
        if cls["retryable"]:
            assert backoff["maxAttempts"] > 1, f"{cls['name']}: retryable but maxAttempts=1"
            assert backoff["intervalSeconds"] > 0, cls["name"]
            assert backoff["backoffRate"] >= 1, cls["name"]
        else:
            assert backoff["maxAttempts"] == 1, f"{cls['name']}: non-retryable must not retry"


def test_expected_retryability_split(error_registry):
    retryable = {c["name"] for c in error_registry["classes"] if c["retryable"]}
    assert retryable == {"NodeThrottledError", "NodeTransientError", "NodeTimeoutError"}


def test_event_error_enum_matches_error_registry(error_registry):
    common = load_json(EVENTS_DIR / "common.defs.schema.json")
    enum = set(common["$defs"]["errorClass"]["enum"])
    registry_names = {c["name"] for c in error_registry["classes"]}
    assert enum == registry_names, "event errorClass enum drifted from error-classes.json"


def test_failed_node_run_requires_error_and_valid_class(validators, fixtures):
    validator = validators["node-run-completed"]
    failed = json.loads(json.dumps(fixtures["node-run-completed"]))
    failed["detail"]["status"] = "failed"

    # failed without error → invalid
    assert not validator.is_valid(failed)

    failed["detail"]["error"] = {
        "code": "NodeThrottledError",
        "message": "provider returned 429",
        "retryable": True,
        "detail": {"retryAfterSeconds": 30},
    }
    assert validator.is_valid(failed)

    # unknown error class → invalid
    failed["detail"]["error"]["code"] = "SomeRandomError"
    assert not validator.is_valid(failed)


# ---------------------------------------------------------------------------
# Consumer manifest (AC 3)
# ---------------------------------------------------------------------------


def test_consumer_manifest_registers_all_consumers(consumer_manifest):
    ids = {c["id"] for c in consumer_manifest["consumers"]}
    assert ids == EXPECTED_CONSUMERS


def test_every_consumer_has_a_conformance_command(consumer_manifest):
    for consumer in consumer_manifest["consumers"]:
        assert consumer["conformance"]["command"].strip(), consumer["id"]
        assert consumer["path"], consumer["id"]
        assert consumer["runtime"] in {"python", "node"}, consumer["id"]


def test_consumer_validator_pins(consumer_manifest):
    for consumer in consumer_manifest["consumers"]:
        validator = consumer["validator"]
        if consumer["consumes"].get("tamsClient"):
            assert "runtime-checkable Protocol" in validator, consumer["id"]
        elif consumer["consumes"].get("typedParser"):
            # A typed parser (pydantic / zod / stdlib) implements the $def rather than
            # validating against it, so its pin is the golden-vector file it must match.
            assert "golden vectors" in validator, consumer["id"]
            assert "ref-key.golden.json" in validator, consumer["id"]
        elif consumer["runtime"] == "python":
            assert re.search(r"jsonschema>=4", validator), consumer["id"]
        else:
            assert "ajv@8" in validator, consumer["id"]


# ---------------------------------------------------------------------------
# Metadata-versioning family
# ---------------------------------------------------------------------------

METADATA_FAMILY = {
    "asset-metadata-updated": "AssetMetadataUpdated",
    "entity-metadata-updated": "EntityMetadataUpdated",
    "metadata-alias-updated": "MetadataAliasUpdated",
}


def test_metadata_family_contracts_present(validators):
    """The 3 metadata events each have a contract."""
    for name in METADATA_FAMILY:
        assert name in validators, f"missing contract for canonical event {name}"


def test_legacy_event_contracts_are_deleted():
    """Greenfield: the legacy contract files must not exist."""
    for legacy in (
        "meta-version-alias-updated.schema.json",
        "meta-version-alias-updated.valid.json",
        # The legacy schema model's events (spec schema-single-version).
        *(
            f"{stem}.{suffix}"
            for stem in (
                "schema-created",
                "schema-definition-updated",
                "schema-version-published",
                "schema-deprecated",
                "schema-archived",
                "schema-migration-requested",
                "schema-migration-completed",
                "namespace-config-updated",
            )
            for suffix in ("schema.json", "valid.json")
        ),
    ):
        assert not (EVENTS_DIR / legacy).exists(), f"legacy contract {legacy} must be deleted"
        assert not (EVENTS_DIR / "fixtures" / legacy).exists()


@pytest.mark.parametrize("name", sorted(METADATA_FAMILY))
def test_metadata_family_requires_scope_and_grain(name, validators, fixtures):
    """scope + grain are mandatory on every metadata-versioning event."""
    validator = validators[name]
    for field_name in ("scope", "grain"):
        broken = json.loads(json.dumps(fixtures[name]))
        broken["detail"].pop(field_name, None)
        assert not validator.is_valid(broken), f"{name}: {field_name} must be required"


def test_metadata_alias_updated_pins_canonical_detail_type(validators, fixtures):
    """MetadataAliasUpdated is the single canonical name (no dual-accept)."""
    fixture = fixtures["metadata-alias-updated"]
    assert fixture["detail-type"] == "MetadataAliasUpdated"
    validator = validators["metadata-alias-updated"]
    legacy = json.loads(json.dumps(fixture))
    legacy["detail-type"] = "MetaVersionAliasUpdated"
    assert not validator.is_valid(legacy), "legacy MetaVersionAliasUpdated must be rejected"


# ---------------------------------------------------------------------------
# Fixture hygiene
# ---------------------------------------------------------------------------


def test_all_fixtures_carry_tenant_id(fixtures):
    for name, fixture in fixtures.items():
        assert fixture["detail"].get("tenant_id"), f"{name}: tenant isolation is absolute"


def test_fixtures_exercise_open_content(fixtures):
    for name, fixture in fixtures.items():
        unknown = [k for k in fixture["detail"] if k.startswith("x_")]
        assert unknown, (
            f"{name}: golden fixture should carry an unknown field to lock in open-content"
        )

"""Unit tests for NodeRepository with moto-mocked DynamoDB.

Tests cover:
- get_node (found + not found)
- get_version (found + not found)
- list_versions (with results + empty)
- create_node (success + conflict ConditionalCheckFailedException)
- update_node (success + not found)
- create_version (success + conflict)
- update_latest_pointer
- seed_version
- upsert_definition
- All methods return typed domain models (NodeDefinition, NodeVersion), NOT raw dicts
- Returned domain models have no internal keys (PK, SK, GSI, entityType)

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.handles import HandleKind
from nodes.domain.models import (
    CreateNodeRequest,
    CreateNodeVersionRequest,
    ExecutionPattern,
    NodeCategory,
    NodeConnection,
    NodeDefinition,
    NodeVersion,
    NodeVersionDefinition,
    UpdateNodeRequest,
)

TABLE_NAME = "test-nodes-table"

# DynamoDB internal keys that must NEVER appear on domain models
_INTERNAL_KEYS = {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "entityType"}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _create_table():
    """Create the mocked DynamoDB nodes table."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _make_repo():
    """Create a NodeRepository with the module-level _dynamodb reset for moto."""
    import nodes.infra.repositories as repo_mod

    repo_mod._dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    return repo_mod.NodeRepository(table_name=TABLE_NAME)


def _make_create_request(**overrides) -> CreateNodeRequest:
    """Build a valid CreateNodeRequest with sensible defaults."""
    defaults = {
        "node_id": "send-email",
        "version": "1.0.0",
        "category": NodeCategory.MEDIA_PROCESSING,
        "title": "Send Email",
        "description": "Sends an email",
        "icon": "mail",
        "execution_pattern": ExecutionPattern.LAMBDA,
        "compute": {"type": "lambda", "profile": "API"},
        "runtime": "python3.13",
        "parameters": [{"name": "to", "type": "text", "label": "To"}],
        "tags": ["email", "notification"],
    }
    defaults.update(overrides)
    return CreateNodeRequest(**defaults)


def _make_version_request(**overrides) -> CreateNodeVersionRequest:
    """Build a valid CreateNodeVersionRequest with sensible defaults."""
    defaults = {
        "version": "2.0.0",
        "runtime": "python3.13",
        "execution_pattern": ExecutionPattern.LAMBDA,
        "compute": {"type": "lambda", "profile": "BACKGROUND"},
        "parameters": [{"name": "to", "type": "text", "label": "To"}],
    }
    defaults.update(overrides)
    return CreateNodeVersionRequest(**defaults)


def _make_seed_definition(**overrides) -> NodeVersionDefinition:
    """Build a valid NodeVersionDefinition for seeder tests."""
    defaults = {
        "node_id": "image-gen",
        "version": "1.0.0",
        "runtime": "python3.13",
        "category": NodeCategory.CONTENT_ANALYSIS,
        "title": "Image Generation",
        "description": "Generates images",
        "icon": "image",
        "execution_pattern": ExecutionPattern.AGENTCORE,
        "parameters": [{"name": "prompt", "type": "text", "label": "Prompt"}],
        "tags": ["ai", "image"],
    }
    defaults.update(overrides)
    return NodeVersionDefinition(**defaults)


def _assert_no_internal_keys(obj):
    """Assert that a domain model object has no DynamoDB internal keys as attributes."""
    obj_dict = vars(obj) if hasattr(obj, "__dict__") else {}
    for key in _INTERNAL_KEYS:
        assert key not in obj_dict, f"Internal key '{key}' found on domain model"
        # Also check lowercase variants
        assert not hasattr(obj, key), f"Internal key '{key}' accessible as attribute"


# ===========================================================================
# get_node
# ===========================================================================


class TestGetNode:
    @mock_aws
    def test_get_node_found(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        # Create a node first
        request = _make_create_request()
        repo.create_node(request)

        result = repo.get_node("send-email")

        assert result is not None
        assert isinstance(result, NodeDefinition)
        assert result.node_id == "send-email"
        assert result.category == "media_processing"
        assert result.title == "Send Email"
        assert result.latest_version == "1.0.0"
        _assert_no_internal_keys(result)

    @mock_aws
    def test_get_node_not_found(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        result = repo.get_node("nonexistent")
        assert result is None


# ===========================================================================
# get_version
# ===========================================================================


class TestGetVersion:
    @mock_aws
    def test_get_version_found(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        # Create a node (which also creates 1.0.0)
        repo.create_node(_make_create_request())

        result = repo.get_version("send-email", "1.0.0")

        assert result is not None
        assert isinstance(result, NodeVersion)
        assert result.node_id == "send-email"
        assert result.version == "1.0.0"
        assert result.execution_pattern == "lambda"
        _assert_no_internal_keys(result)

    @mock_aws
    def test_get_version_not_found(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        result = repo.get_version("send-email", "9.9.9")
        assert result is None


# ===========================================================================
# list_versions
# ===========================================================================


class TestListVersions:
    @mock_aws
    def test_list_versions_with_results(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        # Create node with 1.0.0
        repo.create_node(_make_create_request())
        # Add 2.0.0
        repo.create_version("send-email", _make_version_request(version="2.0.0"))

        results = repo.list_versions("send-email")

        assert len(results) == 2
        for v in results:
            assert isinstance(v, NodeVersion)
            assert v.node_id == "send-email"
            _assert_no_internal_keys(v)

    @mock_aws
    def test_list_versions_empty(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        results = repo.list_versions("nonexistent")
        assert results == []


# ===========================================================================
# create_node
# ===========================================================================


class TestCreateNode:
    @mock_aws
    def test_create_node_success(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        result = repo.create_node(_make_create_request())

        assert isinstance(result, NodeDefinition)
        assert result.node_id == "send-email"
        assert result.category == "media_processing"
        assert result.title == "Send Email"
        assert result.latest_version == "1.0.0"
        assert result.deprecated is False
        assert result.tags == ["email", "notification"]
        assert result.updated_at != ""
        _assert_no_internal_keys(result)

    @mock_aws
    def test_create_node_with_fractional_parameter_default(self):
        """boto3 refuses a Python float; a threshold default of 0.8 must still persist
        on both rows the create writes (and on a later version)."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        params = [{"name": "threshold", "type": "number", "label": "Threshold", "default": 0.8}]
        repo.create_node(_make_create_request(parameters=params))
        stored = repo.get_version("send-email", "1.0.0")
        assert float(stored.parameters[0]["default"]) == 0.8
        repo.create_version("send-email", _make_version_request(version="1.1.0", parameters=params))
        assert float(repo.get_version("send-email", "1.1.0").parameters[0]["default"]) == 0.8

    @mock_aws
    def test_create_node_conflict(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.create_node(_make_create_request())

        with pytest.raises(ClientError) as exc_info:
            repo.create_node(_make_create_request())

        assert exc_info.value.response["Error"]["Code"] == "ConditionalCheckFailedException"


# ===========================================================================
# update_node
# ===========================================================================


class TestUpdateNode:
    @mock_aws
    def test_update_node_success(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.create_node(_make_create_request())

        update_req = UpdateNodeRequest(
            title="Updated Email Sender",
            description="Updated description",
            deprecated=True,
            deprecation_message="Use v2 instead",
        )
        result = repo.update_node("send-email", update_req)

        assert result is not None
        assert isinstance(result, NodeDefinition)
        assert result.title == "Updated Email Sender"
        assert result.description == "Updated description"
        assert result.deprecated is True
        _assert_no_internal_keys(result)

    @mock_aws
    def test_update_node_not_found(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        update_req = UpdateNodeRequest(title="New Title")
        result = repo.update_node("nonexistent", update_req)

        assert result is None


# ===========================================================================
# create_version
# ===========================================================================


class TestCreateVersion:
    @mock_aws
    def test_create_version_success(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.create_node(_make_create_request())

        result = repo.create_version("send-email", _make_version_request(version="2.0.0"))

        assert isinstance(result, NodeVersion)
        assert result.node_id == "send-email"
        assert result.version == "2.0.0"
        assert result.execution_pattern == "lambda"
        assert result.created_at != ""
        _assert_no_internal_keys(result)

    @mock_aws
    def test_create_version_conflict(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.create_node(_make_create_request())

        # Try to create the same version again
        with pytest.raises(ClientError) as exc_info:
            repo.create_version("send-email", _make_version_request(version="1.0.0"))

        assert exc_info.value.response["Error"]["Code"] == "ConditionalCheckFailedException"


# ===========================================================================
# update_latest_pointer
# ===========================================================================


class TestUpdateLatestPointer:
    @mock_aws
    def test_update_latest_pointer(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.create_node(_make_create_request())

        # Update latest pointer to 2.0.0
        repo.update_latest_pointer("send-email", "2.0.0")

        # Verify the pointer was updated
        node = repo.get_node("send-email")
        assert node is not None
        assert node.latest_version == "2.0.0"


# ===========================================================================
# seed_version
# ===========================================================================


class TestUpsertVersion:
    @mock_aws
    def test_seed_version(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        definition = _make_seed_definition()
        repo.seed_version(definition)

        # Verify the version was created
        result = repo.get_version("image-gen", "1.0.0")
        assert result is not None
        assert isinstance(result, NodeVersion)
        assert result.node_id == "image-gen"
        assert result.version == "1.0.0"
        assert result.category == "content_analysis"
        _assert_no_internal_keys(result)

    @mock_aws
    def test_seed_version_is_write_once(self):
        """a second seed of the same version is a no-op, not an overwrite."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        assert repo.seed_version(_make_seed_definition(title="Original")) is True
        assert repo.seed_version(_make_seed_definition(title="Updated")) is False

        result = repo.get_version("image-gen", "1.0.0")
        assert result is not None
        assert result.title == "Original"

    @mock_aws
    def test_seed_version_persists_map_eligibility(self):
        """write_scope/map_compatible round-trip on the version item."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        definition = _make_seed_definition(write_scope="item_isolated", map_compatible=True)
        repo.seed_version(definition)

        result = repo.get_version("image-gen", "1.0.0")
        assert result is not None
        assert result.write_scope == "item_isolated"
        assert result.map_compatible is True

    @mock_aws
    def test_seed_version_defaults_map_eligibility_to_undeclared(self):
        """Undeclared eligibility persists as '' / None — Map-INELIGIBLE."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.seed_version(_make_seed_definition())

        result = repo.get_version("image-gen", "1.0.0")
        assert result is not None
        assert result.write_scope == ""
        assert result.map_compatible is None

    @mock_aws
    def test_seed_version_persists_consumes_on_the_raw_item(self):
        """``consumes`` must reach the version item, as a plain JSON-able dict.

        Asserted on the RAW DynamoDB item, not the domain model, because that is
        what the reader actually touches: the deploy worker does
        ``flat_item.get("consumes")`` on this item to build the compiler's
        ``{type}@{version}`` map. Omitting the attribute does not fail anything —
        the map comes back empty, every compiled state carries ``"consumes": {}``,
        the middleware's ``_resolve_declared_subject`` returns None so
        ``ctx.subject`` is never populated, and ``assert_subject_satisfiable``
        silently cannot fire. That shipped, and the whole reference-based subject
        mechanism was inert in a real deployment while every test passed.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        definition = _make_seed_definition(
            consumes={
                "subject": "required",
                "accepts": ["source/original", "proxy/video"],
                "components": "primary",
            }
        )
        repo.seed_version(definition)

        item = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE_NAME)
            .get_item(Key={"PK": "SYSTEM#NODES", "SK": "NODE#image-gen#VERSION#1.0.0"})["Item"]
        )

        assert "consumes" in item, (
            "consumes missing from the version item — the deploy worker will read "
            "nothing and every node silently stops receiving its subject asset"
        )
        # Enum members must be serialized to their values; boto3 cannot store an
        # enum, and a stored enum would also not compare equal downstream.
        assert item["consumes"] == {
            "subject": "required",
            "accepts": ["source/original", "proxy/video"],
            "components": "primary",
            "constraints": {},
        }

    @mock_aws
    def test_seed_version_persists_default_consumes_as_declares_nothing(self):
        """An asset-agnostic node still gets an explicit, readable ``consumes``."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.seed_version(_make_seed_definition())

        item = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE_NAME)
            .get_item(Key={"PK": "SYSTEM#NODES", "SK": "NODE#image-gen#VERSION#1.0.0"})["Item"]
        )

        assert item["consumes"] == {
            "subject": "none",
            "accepts": [],
            "components": "primary",
            "constraints": {},
        }

    @mock_aws
    def test_seed_version_persists_produces_when_declared(self):
        """``produces`` is dropped by the same mechanism that dropped ``consumes``."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        definition = _make_seed_definition(
            produces={
                "target": "new_representation",
                "representation": {"purposes": ["proxy/video"], "structure": "single_file"},
                "components": [{"role": "media", "kind": "video"}],
            }
        )
        repo.seed_version(definition)

        item = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE_NAME)
            .get_item(Key={"PK": "SYSTEM#NODES", "SK": "NODE#image-gen#VERSION#1.0.0"})["Item"]
        )

        assert item["produces"]["target"] == "new_representation"
        assert item["produces"]["representation"]["purposes"] == ["proxy/video"]

    @mock_aws
    def test_seed_version_persists_a_declared_service_identity(self):
        """A live-source node's identity reaches the version item the deploy reads."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.seed_version(_make_seed_definition(service_identity="live-source-node"))
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME)
        key = {"PK": "SYSTEM#NODES", "SK": "NODE#image-gen#VERSION#1.0.0"}
        assert table.get_item(Key=key)["Item"]["service_identity"] == "live-source-node"

    @mock_aws
    def test_seed_version_writes_no_service_identity_for_an_ordinary_node(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.seed_version(_make_seed_definition())
        table = boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME)
        key = {"PK": "SYSTEM#NODES", "SK": "NODE#image-gen#VERSION#1.0.0"}
        assert "service_identity" not in table.get_item(Key=key)["Item"]

    def test_only_live_source_node_is_a_declarable_service_identity(self):
        with pytest.raises(ValueError):
            _make_seed_definition(service_identity="pipeline-trigger")

    def test_the_catalog_api_cannot_declare_a_service_identity(self):
        """Only platform-shipped manifests (the seeder) may bind a pipeline role."""
        with pytest.raises(ValueError):
            _make_version_request(service_identity="live-source-node")

    @mock_aws
    def test_every_definition_field_is_persisted_or_deliberately_excluded(self):
        """No manifest field may vanish silently on its way to DynamoDB.

        ``seed_version`` builds its item as a hand-written dict literal, so adding
        a field to :class:`NodeVersionDefinition` does NOT make it persist — and
        nothing complains. ``consumes`` was authored on manifests, validated by
        Pydantic, read by three separate runtime consumers, and never written; every
        reader treated the absence as "declares nothing", so a full deployment came
        up green with the entire asset-contract mechanism inert.

        This test makes that failure mode impossible to repeat quietly: a new field
        is either persisted or named below with a reason.

        The definition is populated MAXIMALLY on purpose. Several fields are written
        conditionally (``if definition.x is not None``), so a fixture that leaves
        them unset cannot distinguish "correctly skipped because empty" from "never
        written at all" — which is the very confusion being guarded against.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        # Fields that belong somewhere other than the version item. Each entry is a
        # claim that a reader gets the value from the named place instead.
        deliberately_absent = {
            # Node-level, not version-level: the palette and OpenSearch read tags off
            # the NODE#{id} summary item, which upsert_definition does write.
            "tags",
            # Artifact-level (one README per node id, R7): stored on the NODE#{id}
            # summary item by upsert_definition and overlaid onto version responses.
            "readme_markdown",
            # The same for its README.<locale>.md translations (R47).
            "readme_translations",
        }

        definition = _make_seed_definition(
            build={"strategy": "python", "source_path": "src"},
            consumes={
                "subject": "required",
                "accepts": ["source/original"],
                "components": "primary",
            },
            produces={
                "target": "new_representation",
                "representation": {"purposes": ["proxy/video"], "structure": "single_file"},
                "components": [{"role": "media", "kind": "video"}],
            },
            iam_policy={"statements": [{"actions": ["s3:GetObject"], "resources": ["*"]}]},
            migration_from={"version": "0.9.0"},
            compute={"type": "agentcore", "timeout_seconds": 300},
            layers=["shared-utilities"],
            write_scope="item_isolated",
            map_compatible=True,
            deterministic=True,
            service_identity="live-source-node",
            state={"step": {"access": "read_write"}},
        )
        repo.seed_version(definition)
        item = (
            boto3.resource("dynamodb", region_name="us-east-1")
            .Table(TABLE_NAME)
            .get_item(Key={"PK": "SYSTEM#NODES", "SK": "NODE#image-gen#VERSION#1.0.0"})["Item"]
        )

        model_fields = set(NodeVersionDefinition.model_fields)
        missing = model_fields - set(item) - deliberately_absent

        assert not missing, (
            f"NodeVersionDefinition field(s) {sorted(missing)} never reach the version "
            "item. Add them to the item dict in NodeRepository.seed_version, or add "
            "them to 'deliberately_absent' above with the reader that gets the value "
            "elsewhere. A field that validates and then disappears reads as working."
        )

        # The exclusion list must not rot into a list of fields that no longer exist.
        stale = deliberately_absent - model_fields
        assert not stale, f"deliberately_absent names non-existent field(s): {sorted(stale)}"


# ===========================================================================
# upsert_definition
# ===========================================================================


class TestUpsertDefinition:
    @mock_aws
    def test_upsert_definition(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        definition = _make_seed_definition()
        repo.upsert_definition(definition)

        # Verify the definition was created
        result = repo.get_node("image-gen")
        assert result is not None
        assert isinstance(result, NodeDefinition)
        assert result.node_id == "image-gen"
        assert result.category == "content_analysis"
        assert result.title == "Image Generation"
        assert result.latest_version == "1.0.0"
        _assert_no_internal_keys(result)

    @mock_aws
    def test_upsert_definition_overwrites(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        repo.upsert_definition(_make_seed_definition(title="Original"))
        repo.upsert_definition(_make_seed_definition(title="Updated"))

        result = repo.get_node("image-gen")
        assert result is not None
        assert result.title == "Updated"

    @mock_aws
    def test_upsert_definition_persists_map_eligibility_on_summary_item(self):
        """The deploy worker batch-fetches the RAW summary item (NODE#{id})
        for the eligibility gate — write_scope/map_compatible must be
        stamped there, not only on the version item."""
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        table = _create_table()
        repo = _make_repo()

        repo.upsert_definition(_make_seed_definition(write_scope="read_only", map_compatible=True))

        item = table.get_item(Key={"PK": "SYSTEM#NODES", "SK": "NODE#image-gen"})["Item"]
        assert item["write_scope"] == "read_only"
        assert item["map_compatible"] is True


# ===========================================================================
# Domain model type safety — no raw dicts, no internal keys
# ===========================================================================


class TestDomainModelTypeSafety:
    """Verify all repository methods return typed domain models, not raw dicts.
    Verify returned domain models have no DynamoDB internal keys.

    """

    @mock_aws
    def test_all_read_methods_return_typed_models(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        # Setup: create a node
        created = repo.create_node(_make_create_request())
        assert isinstance(created, NodeDefinition)

        # get_node returns NodeDefinition
        node = repo.get_node("send-email")
        assert isinstance(node, NodeDefinition)
        _assert_no_internal_keys(node)

        # get_version returns NodeVersion
        version = repo.get_version("send-email", "1.0.0")
        assert isinstance(version, NodeVersion)
        _assert_no_internal_keys(version)

        # list_versions returns list[NodeVersion]
        versions = repo.list_versions("send-email")
        assert all(isinstance(v, NodeVersion) for v in versions)
        for v in versions:
            _assert_no_internal_keys(v)

        # update_node returns NodeDefinition
        updated = repo.update_node("send-email", UpdateNodeRequest(title="New Title"))
        assert isinstance(updated, NodeDefinition)
        _assert_no_internal_keys(updated)

        # create_version returns NodeVersion
        new_version = repo.create_version("send-email", _make_version_request(version="3.0.0"))
        assert isinstance(new_version, NodeVersion)
        _assert_no_internal_keys(new_version)


class TestVersionRowsAreWriteOnce:
    """reseeding never rewrites a version row; created_at means 'first seen here'."""

    @mock_aws
    def test_reseed_refreshes_the_derived_mirrors(self):
        """A reseed catches the derived representation up without touching content.

        `connections`, `parameters` and `config_schema` are mirrors the contract
        generates and a gate proves equivalent (G4, G15). When their SHAPE changes —
        as it did when handles moved from `types` to `kinds` + `shape` — an
        already-seeded version must not keep serving the old representation, or the
        canvas has no kinds to draw. Provenance, created_at and authored prose are
        still immutable.
        """
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()

        assert repo.seed_version(_make_seed_definition(title="Original")) is True
        first = repo.get_version("image-gen", "1.0.0")
        assert first is not None

        # Same version, same content, new representation of a handle.
        changed = _make_seed_definition(title="Updated")
        changed.connections.outputs = [
            NodeConnection(
                name="result",
                kinds=[HandleKind.DATA],
                shape="face_clusters",
                label="Result",
            )
        ]
        assert repo.seed_version(changed) is False

        after = repo.get_version("image-gen", "1.0.0")
        assert after is not None
        # The mirror caught up …
        refreshed = after.connections["outputs"][0]
        assert refreshed["kinds"] == ["data"]
        assert refreshed["shape"] == "face_clusters"
        # … and nothing else moved.
        assert after.title == "Original"
        assert after.created_at == first.created_at
        assert after.released_at == first.released_at

    @mock_aws
    def test_reseed_leaves_created_at_and_provenance_untouched(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        definition = _make_seed_definition()
        definition.released_at = "2026-09-06T00:00:00Z"
        definition.release_notes = "first"

        assert repo.seed_version(definition) is True
        first = repo.get_version("image-gen", "1.0.0")

        # A later seed with a *different* description and notes must not win.
        again = _make_seed_definition(description="changed")
        again.released_at = "2026-09-07T00:00:00Z"
        again.release_notes = "second"
        assert repo.seed_version(again) is False

        second = repo.get_version("image-gen", "1.0.0")
        assert second.created_at == first.created_at
        assert second.released_at == "2026-09-06T00:00:00Z"
        assert second.release_notes == "first"
        assert second.description == "Generates images"

    @mock_aws
    def test_governance_update_changes_only_flags(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.seed_version(_make_seed_definition())
        before = repo.get_version("image-gen", "1.0.0")
        repo.update_version_governance("image-gen", "1.0.0", deprecated=True)
        after = repo.get_version("image-gen", "1.0.0")
        assert after.deprecated is True
        assert after.created_at == before.created_at
        assert after.description == before.description

    @mock_aws
    def test_retirement_sets_and_clears_message_and_replacement(self):
        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        repo.seed_version(_make_seed_definition())
        repo.update_version_governance(
            "image-gen",
            "1.0.0",
            deprecated=True,
            deprecation_message="Retired: gone. Use 1.0.1 or later.",
            replaced_by="1.0.1",
        )
        retired = repo.get_version("image-gen", "1.0.0")
        assert retired.deprecated is True
        assert retired.replaced_by == "1.0.1"
        assert retired.deprecation_message == "Retired: gone. Use 1.0.1 or later."

        repo.update_version_governance("image-gen", "1.0.0", deprecated=False)
        revived = repo.get_version("image-gen", "1.0.0")
        assert revived.deprecated is False
        assert revived.replaced_by is None
        assert revived.deprecation_message is None

    @mock_aws
    def test_governance_update_refuses_a_missing_version(self):
        from botocore.exceptions import ClientError

        os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
        _create_table()
        repo = _make_repo()
        with pytest.raises(ClientError):
            repo.update_version_governance("image-gen", "9.9.9", deprecated=True)


class TestCountPipelineUsage:
    """The node-deletion guard must fail closed and read every page."""

    @mock_aws
    def test_missing_table_env_raises_not_zero(self, monkeypatch):
        from nodes.infra.repositories import PipelineUsageUnknownError

        monkeypatch.delenv("PIPELINES_TABLE_NAME", raising=False)
        _create_table()
        repo = _make_repo()
        with pytest.raises(PipelineUsageUnknownError):
            repo.count_pipeline_usage("image-gen")

    @mock_aws
    def test_dynamodb_error_raises_not_zero(self, monkeypatch):
        from unittest.mock import MagicMock

        import nodes.infra.repositories as repo_mod
        from nodes.infra.repositories import PipelineUsageUnknownError

        monkeypatch.setenv("PIPELINES_TABLE_NAME", "pipelines-table")
        _create_table()
        repo = _make_repo()
        fake_table = MagicMock()
        fake_table.scan.side_effect = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
            "Scan",
        )
        monkeypatch.setattr(repo_mod._dynamodb, "Table", lambda name: fake_table)
        with pytest.raises(PipelineUsageUnknownError):
            repo.count_pipeline_usage("image-gen")

    @mock_aws
    def test_sums_counts_across_all_pages(self, monkeypatch):
        from unittest.mock import MagicMock

        import nodes.infra.repositories as repo_mod

        monkeypatch.setenv("PIPELINES_TABLE_NAME", "pipelines-table")
        _create_table()
        repo = _make_repo()
        fake_table = MagicMock()
        # Page 1 has zero matches but more pages; the in-use pipeline is on page 2.
        fake_table.scan.side_effect = [
            {"Count": 0, "LastEvaluatedKey": {"PK": "x", "SK": "y"}},
            {"Count": 2},
        ]
        monkeypatch.setattr(repo_mod._dynamodb, "Table", lambda name: fake_table)
        assert repo.count_pipeline_usage("image-gen") == 2
        assert fake_table.scan.call_count == 2
        assert fake_table.scan.call_args_list[1].kwargs["ExclusiveStartKey"] == {
            "PK": "x",
            "SK": "y",
        }

"""Unit tests for Nodes Service API response models.

Validates that response models correctly convert domain models to camelCase
API output and silently drop DynamoDB internal keys (Layer 3 defense).

"""

from __future__ import annotations

from nodes.api.models import (
    NodeSummaryResponse,
    NodeVersionResponse,
    OutdatedNodeResponse,
    ValidationResultResponse,
)
from nodes.domain.models import (
    NodeDefinition,
    NodeVersion,
    OutdatedNodeInfo,
    ValidationError,
    ValidationResult,
)


class TestNodeSummaryResponseFromDomain:
    """test_node_summary_response_from_domain"""

    def test_from_domain_produces_camel_case(self) -> None:
        node = NodeDefinition(
            node_id="image-resize",
            category="data_transformation",
            title="Image Resize",
            description="Resizes images",
            icon="resize-icon",
            latest_version="1.0.0",
            deprecated=False,
            deprecation_message=None,
            execution_pattern="lambda",
            tags=["image", "transform"],
            updated_at="2024-01-15T10:00:00Z",
        )

        resp = NodeSummaryResponse.from_domain(node)
        dumped = resp.model_dump(mode="json", by_alias=True)

        assert dumped["nodeId"] == "image-resize"
        assert dumped["category"] == "data_transformation"
        assert dumped["title"] == "Image Resize"
        assert dumped["description"] == "Resizes images"
        assert dumped["icon"] == "resize-icon"
        assert dumped["latestVersion"] == "1.0.0"
        assert dumped["deprecated"] is False
        assert dumped["deprecationMessage"] is None
        assert dumped["executionPattern"] == "lambda"
        assert dumped["tags"] == ["image", "transform"]
        assert dumped["updatedAt"] == "2024-01-15T10:00:00Z"

        # Verify snake_case keys are NOT present
        assert "node_id" not in dumped
        assert "latest_version" not in dumped
        assert "execution_pattern" not in dumped
        assert "updated_at" not in dumped
        assert "deprecation_message" not in dumped


class TestNodeVersionResponseFromDomain:
    """test_node_version_response_from_domain"""

    def test_from_domain_produces_camel_case(self) -> None:
        version = NodeVersion(
            node_id="send-email",
            version="2.1.0",
            runtime="python3.13",
            category="media_processing",
            title="Send Email",
            description="Sends an email",
            icon="mail-icon",
            execution_pattern="lambda",
            compute={"type": "lambda", "profile": "API", "timeout_seconds": 45},
            max_retries=3,
            artifact_path="s3://bucket/send-email/2.1.0.zip",
            connections={"inputs": [], "outputs": []},
            parameters=[{"name": "to", "type": "text", "label": "To", "default": ""}],
            config_schema={"type": "object", "properties": {"to": {"type": "string"}}},
            iam_policy={"statements": []},
            migration_from={"version": "2.0.0", "automatic": True},
            deprecated=False,
            created_at="2024-06-01T12:00:00Z",
        )

        resp = NodeVersionResponse.from_domain(version)
        dumped = resp.model_dump(mode="json", by_alias=True)

        assert dumped["nodeId"] == "send-email"
        assert dumped["version"] == "2.1.0"
        assert dumped["runtime"] == "python3.13"
        assert dumped["category"] == "media_processing"
        assert dumped["title"] == "Send Email"
        assert dumped["description"] == "Sends an email"
        assert dumped["icon"] == "mail-icon"
        assert dumped["executionPattern"] == "lambda"
        # The stored block resolved: the node's own sizing and the step options.
        assert dumped["compute"]["type"] == "lambda"
        assert dumped["compute"]["default"] == {
            "profile": "API",
            "memory_mb": 512,
            "timeout_seconds": 45,
            "ephemeral_mb": 512,
        }
        assert [o["profile"] for o in dumped["compute"]["options"]] == [
            "LIGHT",
            "VCPU_1",
            "VCPU_2",
            "VCPU_4",
            "VCPU_6",
        ]
        assert dumped["maxRetries"] == 3
        assert dumped["artifactPath"] == "s3://bucket/send-email/2.1.0.zip"
        assert dumped["connections"] == {"inputs": [], "outputs": []}
        assert dumped["parameters"] == [
            {"name": "to", "type": "text", "label": "To", "default": ""}
        ]
        assert dumped["configSchema"] == {
            "type": "object",
            "properties": {"to": {"type": "string"}},
        }
        assert dumped["iamPolicy"] == {"statements": []}
        assert dumped["migrationFrom"] == {"version": "2.0.0", "automatic": True}
        assert dumped["deprecated"] is False
        assert dumped["createdAt"] == "2024-06-01T12:00:00Z"

        # Verify snake_case keys are NOT present
        assert "node_id" not in dumped
        assert "lambdaProfile" not in dumped
        assert "defaultTimeoutSeconds" not in dumped
        assert "max_retries" not in dumped
        assert "artifact_path" not in dumped
        assert "config_schema" not in dumped
        assert "default_values" not in dumped
        assert "iam_policy" not in dumped
        assert "migration_from" not in dumped
        assert "created_at" not in dumped
        assert "execution_pattern" not in dumped


class TestNodeVersionResponseConsumes:
    """The canvas offers {{subject.*}} only on nodes that declare a subject."""

    def _version(self, **kw):
        return NodeVersion(node_id="n", version="1.0.0", runtime="python3.13", **kw)

    def test_a_declared_subject_is_on_the_response(self):
        version = self._version(
            consumes={"subject": "required", "accepts": ["proxy/viewing", "source/original"]}
        )
        out = NodeVersionResponse.from_domain(version).model_dump(mode="json", by_alias=True)
        assert out["consumes"]["subject"] == "required"
        assert out["consumes"]["accepts"] == ["proxy/viewing", "source/original"]

    def test_a_node_without_one_declares_nothing(self):
        out = NodeVersionResponse.from_domain(self._version()).model_dump(
            mode="json", by_alias=True
        )
        assert out["consumes"].get("subject", "none") == "none"


class TestNodeSummaryResponseIgnoresExtra:
    """test_node_summary_response_ignores_extra"""

    def test_dynamo_keys_silently_dropped(self) -> None:
        data = {
            "node_id": "test-node",
            "category": "media_processing",
            "title": "Test",
            # DynamoDB internal keys that must be silently dropped
            "PK": "SYSTEM#NODES",
            "SK": "NODE#test-node",
            "GSI1PK": "CAT#action",
            "GSI1SK": "NODE#test-node",
            "entityType": "NodeDefinition",
        }

        resp = NodeSummaryResponse.model_validate(data)
        dumped = resp.model_dump(mode="json", by_alias=True)

        # Business fields present
        assert dumped["nodeId"] == "test-node"
        assert dumped["category"] == "media_processing"
        assert dumped["title"] == "Test"

        # DynamoDB keys must NOT appear
        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "GSI1PK" not in dumped
        assert "GSI1SK" not in dumped
        assert "entityType" not in dumped
        assert "pk" not in dumped
        assert "sk" not in dumped


class TestNodeVersionResponseIgnoresExtra:
    """test_node_version_response_ignores_extra"""

    def test_dynamo_keys_silently_dropped(self) -> None:
        data = {
            "node_id": "test-node",
            "version": "1.0.0",
            # DynamoDB internal keys that must be silently dropped
            "PK": "SYSTEM#NODES",
            "SK": "NODE#test-node#VERSION#1.0.0",
            "GSI1PK": "CAT#action",
            "GSI1SK": "VER#1.0.0",
            "GSI2PK": "EXTRA_KEY",
            "GSI2SK": "EXTRA_SORT",
            "entityType": "NodeVersion",
        }

        resp = NodeVersionResponse.model_validate(data)
        dumped = resp.model_dump(mode="json", by_alias=True)

        # Business fields present
        assert dumped["nodeId"] == "test-node"
        assert dumped["version"] == "1.0.0"

        # DynamoDB keys must NOT appear
        assert "PK" not in dumped
        assert "SK" not in dumped
        assert "GSI1PK" not in dumped
        assert "GSI1SK" not in dumped
        assert "GSI2PK" not in dumped
        assert "GSI2SK" not in dumped
        assert "entityType" not in dumped


class TestValidationResultResponseFromDomain:
    """test_validation_result_response_from_domain"""

    def test_valid_result(self) -> None:
        result = ValidationResult(valid=True, errors=[])
        resp = ValidationResultResponse.from_domain(result)
        dumped = resp.model_dump(mode="json", by_alias=True)

        assert dumped["valid"] is True
        assert dumped["errors"] == []

    def test_invalid_result_with_errors(self) -> None:
        result = ValidationResult(
            valid=False,
            errors=[
                ValidationError(field="email", message="Email is required", code="REQUIRED"),
                ValidationError(field="age", message="Must be >= 0", code="OUT_OF_RANGE"),
            ],
        )
        resp = ValidationResultResponse.from_domain(result)
        dumped = resp.model_dump(mode="json", by_alias=True)

        assert dumped["valid"] is False
        assert len(dumped["errors"]) == 2
        assert dumped["errors"][0]["field"] == "email"
        assert dumped["errors"][0]["message"] == "Email is required"
        assert dumped["errors"][0]["code"] == "REQUIRED"
        assert dumped["errors"][1]["field"] == "age"
        assert dumped["errors"][1]["code"] == "OUT_OF_RANGE"


class TestOutdatedNodeResponseFromDomain:
    """test_outdated_node_response_from_domain"""

    def test_from_domain_produces_camel_case(self) -> None:
        info = OutdatedNodeInfo(
            node_id="image-resize",
            current_version="1.0.0",
            latest_version="2.0.0",
            has_breaking_changes=True,
        )

        resp = OutdatedNodeResponse.from_domain(info)
        dumped = resp.model_dump(mode="json", by_alias=True)

        assert dumped["nodeId"] == "image-resize"
        assert dumped["currentVersion"] == "1.0.0"
        assert dumped["latestVersion"] == "2.0.0"
        assert dumped["hasBreakingChanges"] is True

        # Verify snake_case keys are NOT present
        assert "node_id" not in dumped
        assert "current_version" not in dumped
        assert "latest_version" not in dumped
        assert "has_breaking_changes" not in dumped

    def test_no_breaking_changes_default(self) -> None:
        info = OutdatedNodeInfo(
            node_id="send-email",
            current_version="1.0.0",
            latest_version="1.1.0",
        )

        resp = OutdatedNodeResponse.from_domain(info)
        dumped = resp.model_dump(mode="json", by_alias=True)

        assert dumped["hasBreakingChanges"] is False

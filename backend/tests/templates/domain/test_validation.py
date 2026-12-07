"""Unit tests for publish-time conformance validation.

duplicate logical id (TEMPLATE-005),
unknown dependency target (TEMPLATE-004), circular dependency (TEMPLATE-006),
missing referenced resource (TEMPLATE-008), snapshot/kind mismatch
(TEMPLATE-009), invalid binding declaration (TEMPLATE-015).
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import (
    CircularDependencyError,
    DuplicateLogicalIdError,
    InvalidBindingDeclarationError,
    InvalidManifestError,
    MissingReferencedResourceError,
    SnapshotKindMismatchError,
)
from templates.domain.manifests import ResourceKind, parse_source_manifest
from templates.domain.validation import (
    assert_kind_matches,
    validate_binding_declarations,
    validate_package_manifest,
    validate_standalone_manifest,
)


def _package_dict() -> dict:
    return copy.deepcopy(
        {
            "api_version": "medialake.templates/v1",
            "kind": "TemplatePackage",
            "metadata": {"package_id": "sports-review-suite", "name": "Sports Review Suite"},
            "spec": {
                "resources": [
                    {
                        "logical_id": "schema.review.output",
                        "kind": "schema",
                        "resource_ref": "review-output-schema",
                        "version_range": "^1.2.0",
                    },
                    {
                        "logical_id": "prompt.review.system",
                        "kind": "prompt",
                        "resource_ref": "review-system-prompt",
                        "version_range": "^3.1.0",
                        "dependencies": [{"type": "references", "target": "schema.review.output"}],
                    },
                    {
                        "logical_id": "pipeline.review.main",
                        "kind": "pipeline",
                        "resource_ref": "sports-review-main-pipeline",
                        "version_range": "^1.5.0",
                        "dependencies": [
                            {"type": "references", "target": "prompt.review.system"},
                            {"type": "references", "target": "schema.review.output"},
                        ],
                    },
                ],
                "node_requirements": [
                    {
                        "logical_node_ref": "pipeline.review.main:nodes.notify_slack",
                        "node_type": "slack-message",
                        "version_range": "^2.4.1",
                        "integration_bindings": [
                            {
                                "ref": "slack.primary",
                                "provider": "slack",
                                "auth_type": "oauth2_authorization_code",
                                "required": True,
                                "required_scopes": ["chat:write"],
                            }
                        ],
                    }
                ],
            },
        }
    )


_AVAILABLE = {
    "review-output-schema": {"1.2.4"},
    "review-system-prompt": {"3.1.2"},
    "sports-review-main-pipeline": {"1.5.9"},
}


def _standalone_dict() -> dict:
    return copy.deepcopy(
        {
            "api_version": "medialake.templates/v1",
            "kind": "StandaloneResource",
            "metadata": {
                "standalone_resource_id": "review-system-prompt",
                "name": "Review System Prompt",
                "kind": "prompt",
            },
            "spec": {
                "declared_version": "3.1.0",
                "body": {"content_type": "application/yaml", "path": "body.yaml"},
            },
        }
    )


class TestPackageValidation:
    def test_valid_package_passes(self) -> None:
        validate_package_manifest(parse_source_manifest(_package_dict()))

    def test_valid_package_with_catalog_passes(self) -> None:
        validate_package_manifest(parse_source_manifest(_package_dict()), _AVAILABLE)

    def test_duplicate_logical_id_raises_005(self) -> None:
        data = _package_dict()
        data["spec"]["resources"][1]["logical_id"] = "schema.review.output"
        with pytest.raises(DuplicateLogicalIdError) as exc:
            validate_package_manifest(parse_source_manifest(data))
        assert exc.value.error_code == "TEMPLATE-005"

    def test_unknown_dependency_target_raises_004(self) -> None:
        data = _package_dict()
        data["spec"]["resources"][2]["dependencies"][0]["target"] = "ghost.resource"
        with pytest.raises(InvalidManifestError) as exc:
            validate_package_manifest(parse_source_manifest(data))
        assert exc.value.error_code == "TEMPLATE-004"

    def test_circular_dependency_raises_006(self) -> None:
        data = _package_dict()
        # Make schema depend on pipeline → cycle schema→pipeline→prompt→schema.
        data["spec"]["resources"][0]["dependencies"] = [
            {"type": "references", "target": "pipeline.review.main"}
        ]
        with pytest.raises(CircularDependencyError) as exc:
            validate_package_manifest(parse_source_manifest(data))
        assert exc.value.error_code == "TEMPLATE-006"

    def test_missing_referenced_resource_raises_008(self) -> None:
        catalog = {k: v for k, v in _AVAILABLE.items() if k != "review-system-prompt"}
        with pytest.raises(MissingReferencedResourceError) as exc:
            validate_package_manifest(parse_source_manifest(_package_dict()), catalog)
        assert exc.value.error_code == "TEMPLATE-008"

    def test_empty_binding_provider_raises_015(self) -> None:
        # Binding validity is sequenced by the publisher (after kind consistency,
        # per the publish gate order), so it is exercised through its own entry point.
        data = _package_dict()
        data["spec"]["node_requirements"][0]["integration_bindings"][0]["provider"] = ""
        with pytest.raises(InvalidBindingDeclarationError) as exc:
            validate_binding_declarations(parse_source_manifest(data).spec.node_requirements)
        assert exc.value.error_code == "TEMPLATE-015"

    def test_duplicate_binding_ref_raises_015(self) -> None:
        data = _package_dict()
        bindings = data["spec"]["node_requirements"][0]["integration_bindings"]
        bindings.append({**bindings[0]})  # duplicate ref slack.primary
        with pytest.raises(InvalidBindingDeclarationError):
            validate_binding_declarations(parse_source_manifest(data).spec.node_requirements)


class TestStandaloneValidation:
    def test_valid_standalone_passes(self) -> None:
        validate_standalone_manifest(parse_source_manifest(_standalone_dict()))

    def test_bad_declared_version_raises_004(self) -> None:
        data = _standalone_dict()
        data["spec"]["declared_version"] = "3.1"
        with pytest.raises(InvalidManifestError) as exc:
            validate_standalone_manifest(parse_source_manifest(data))
        assert exc.value.error_code == "TEMPLATE-004"


class TestKindMatch:
    def test_matching_kind_passes(self) -> None:
        assert_kind_matches(ResourceKind.PROMPT, ResourceKind.PROMPT, ref="prompt.review.system")

    def test_mismatched_kind_raises_009(self) -> None:
        with pytest.raises(SnapshotKindMismatchError) as exc:
            assert_kind_matches(
                ResourceKind.PROMPT, ResourceKind.SCHEMA, ref="prompt.review.system"
            )
        assert exc.value.error_code == "TEMPLATE-009"

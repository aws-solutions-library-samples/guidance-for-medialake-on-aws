"""Unit tests for the templates manifest models + JSON Schema export.

 (manifest models + JSON Schema export), 2.2
(packages reference resources, never embed bodies).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError as PydanticValidationError

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.manifests import (
    DependencyEdge,
    PackageResourceRef,
    PublishedTemplatePackage,
    ResourceKind,
    StandaloneResourceSource,
    TemplatePackageSource,
    build_source_manifest_schema,
    parse_source_manifest,
)

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[4] / "docs" / "api" / "templates-manifests.schema.json"
)

VALID_PACKAGE = {
    "api_version": "medialake.templates/v1",
    "kind": "TemplatePackage",
    "metadata": {
        "package_id": "sports-review-suite",
        "name": "Sports Review Suite",
        "category": "workflow-suite",
        "tags": ["sports", "ai", "review"],
    },
    "spec": {
        "availability": {
            "allowed_regions": ["us-east-1", "us-west-2"],
            "required_capabilities": ["pipelines", "prompts", "schemas"],
        },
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
                        "required_scopes": ["chat:write", "channels:read"],
                    }
                ],
            }
        ],
    },
}

VALID_STANDALONE = {
    "api_version": "medialake.templates/v1",
    "kind": "StandaloneResource",
    "metadata": {
        "standalone_resource_id": "review-system-prompt",
        "name": "Review System Prompt",
        "kind": "prompt",
        "category": "content-analysis",
    },
    "spec": {
        "declared_version": "3.1.0",
        "body": {"content_type": "application/yaml", "path": "body.yaml"},
        "variables": [{"name": "max_words", "type": "number", "default": 200}],
        "dependencies": [
            {"type": "references", "target": "review-output-schema", "version_range": "^1.2.0"}
        ],
    },
}


class TestSourceManifestParsing:
    def test_parse_package_dispatches_on_kind(self) -> None:
        manifest = parse_source_manifest(VALID_PACKAGE)
        assert isinstance(manifest, TemplatePackageSource)
        assert manifest.metadata.package_id == "sports-review-suite"
        assert [r.logical_id for r in manifest.spec.resources] == [
            "schema.review.output",
            "prompt.review.system",
            "pipeline.review.main",
        ]
        assert manifest.spec.resources[0].kind is ResourceKind.SCHEMA
        assert manifest.spec.node_requirements[0].integration_bindings[0].provider == "slack"

    def test_parse_standalone_dispatches_on_kind(self) -> None:
        manifest = parse_source_manifest(VALID_STANDALONE)
        assert isinstance(manifest, StandaloneResourceSource)
        assert manifest.metadata.kind is ResourceKind.PROMPT
        assert manifest.spec.declared_version == "3.1.0"
        assert manifest.spec.body.path == "body.yaml"

    def test_unknown_kind_raises(self) -> None:
        with pytest.raises(PydanticValidationError):
            parse_source_manifest({**VALID_PACKAGE, "kind": "Bogus"})

    def test_missing_required_field_raises(self) -> None:
        bad = {**VALID_PACKAGE, "metadata": {"name": "no id"}}
        with pytest.raises(PydanticValidationError):
            parse_source_manifest(bad)

    def test_invalid_resource_kind_raises(self) -> None:
        bad = json.loads(json.dumps(VALID_PACKAGE))
        bad["spec"]["resources"][0]["kind"] = "not-a-kind"
        with pytest.raises(PydanticValidationError):
            parse_source_manifest(bad)


class TestReferenceNotEmbedInvariant:
    def test_package_resource_references_never_embeds_body(self) -> None:
        fields = PackageResourceRef.model_fields
        assert "resource_ref" in fields
        assert "version_range" in fields
        assert "body" not in fields  # a package references, never embeds bodies

    def test_extra_body_key_is_refused(self) -> None:
        """A package *references* resources; a body on a reference is a parse error.

        Previously the key was silently dropped (``extra="ignore"``), so an author
        who embedded a body believed it shipped. Source manifests now forbid
        unknown keys (R1) and the error names the offending key.
        """
        with pytest.raises(PydanticValidationError) as excinfo:
            PackageResourceRef.model_validate(
                {
                    "logical_id": "x",
                    "kind": "prompt",
                    "resource_ref": "r",
                    "version_range": "^1.0.0",
                    "body": {"path": "should-be-refused"},
                }
            )
        errors = excinfo.value.errors()
        assert any(e["type"] == "extra_forbidden" and e["loc"] == ("body",) for e in errors)


class TestPublishedManifests:
    def test_dependency_edge_from_alias_roundtrips(self) -> None:
        edge = DependencyEdge.model_validate(
            {"from": "prompt.review.system", "to": "schema.review.output", "type": "references"}
        )
        assert edge.from_id == "prompt.review.system"
        assert edge.to == "schema.review.output"
        dumped = edge.model_dump(by_alias=True)
        assert dumped["from"] == "prompt.review.system"
        assert "from_id" not in dumped

    def test_published_package_roundtrip(self) -> None:
        published = PublishedTemplatePackage.model_validate(
            {
                "metadata": {
                    "package_id": "sports-review-suite",
                    "package_release_version": "1.2.0",
                },
                "spec": {
                    "resolved_resources": [
                        {
                            "logical_id": "prompt.review.system",
                            "kind": "prompt",
                            "resource_ref": {
                                "standalone_resource_id": "review-system-prompt",
                                "resource_version": "3.1.2",
                            },
                        }
                    ],
                    "dependency_edges": [
                        {
                            "from": "pipeline.review.main",
                            "to": "prompt.review.system",
                            "type": "references",
                        }
                    ],
                },
            }
        )
        assert published.kind == "PublishedTemplatePackage"
        assert published.spec.resolved_resources[0].resource_ref.resource_version == "3.1.2"
        assert published.spec.dependency_edges[0].from_id == "pipeline.review.main"


class TestSchemaExport:
    def test_exported_schema_file_exists(self) -> None:
        assert _SCHEMA_PATH.exists(), f"missing exported schema at {_SCHEMA_PATH}"

    def test_exported_schema_matches_models(self) -> None:
        on_disk = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
        assert on_disk == build_source_manifest_schema(), (
            "docs/api/templates-manifests.schema.json is stale; "
            "regenerate it from domain.manifests.build_source_manifest_schema()"
        )


class TestBodyDecoding:
    """One decoder for a stored body, used by publish-lint AND import.

    They were two, and disagreed: the publisher linted "JSON as a structure,
    anything else as text" while the import task read every snapshot with
    ``get_json``. A prompt ships ``text/markdown``, so the read raised
    ``Expecting value: line 1 column 1 (char 0)`` and **no prompt-kind resource
    could ever be imported**. Found on a deployed stack, not by the suites,
    because the test artifact fake returned already-parsed objects.
    """

    def test_json_decodes_to_a_structure(self) -> None:
        from templates.domain.manifests import decode_resource_body

        assert decode_resource_body(b'{"nodes": [1, 2]}') == {"nodes": [1, 2]}

    def test_markdown_decodes_to_text(self) -> None:
        from templates.domain.manifests import decode_resource_body

        body = b"# Review\n\nAnswer plainly.\n"
        assert decode_resource_body(body) == "# Review\n\nAnswer plainly.\n"

    def test_a_bare_scalar_is_json_and_stays_a_scalar(self) -> None:
        from templates.domain.manifests import decode_resource_body

        # `"text"` and `42` are valid JSON documents; the decoder must not
        # special-case them into something else.
        assert decode_resource_body(b'"hello"') == "hello"
        assert decode_resource_body(b"42") == 42

    def test_undecodable_bytes_still_return_text_rather_than_raising(self) -> None:
        from templates.domain.manifests import decode_resource_body

        # A body that reached publish is a body the destination should get its
        # own say about — raising here would fail the row before it is asked.
        assert isinstance(decode_resource_body(b"\xff\xfe not utf8"), str)

    def test_the_publisher_lint_uses_the_same_decoder(self) -> None:
        """The two call sites must not drift back apart."""
        from templates.domain.manifests import decode_resource_body
        from templates.infra.publisher import Publisher

        body = b"# markdown, not json"
        assert Publisher._decoded_body_for_lint(body) == decode_resource_body(body)

    def test_the_import_path_does_not_assume_json(self) -> None:
        """Structural: the create path must read bytes and decode, never get_json.

        A source scan because that is where the defect lived — one call, in one
        line, that no type check could object to.

        The decode now happens one level down, in ``render_destination_body``, which is
        shared with the update planner's base reconstruction. The scan follows it
        there: what matters is that the create path reads **bytes** and that the one
        decoder is what interprets them, not which function holds the call.
        """
        import inspect

        from templates.domain import body_render
        from templates.workers.import_task import handler as task

        source = inspect.getsource(task._build_create_body)
        assert "get_json(" not in source, (
            "_build_create_body must not read a snapshot as JSON — a resource "
            "declares its own content type and a prompt ships text/markdown"
        )
        assert "get_bytes(" in source
        renderer = inspect.getsource(body_render.render_destination_body)
        assert "get_json(" not in renderer
        assert "decode_resource_body(" in renderer


# ---------------------------------------------------------------------------
# decode_resource_body — application/yaml
# ---------------------------------------------------------------------------


class TestDecodeYamlBody:
    """YAML bodies decode to exactly the structure the equivalent JSON would."""

    def test_yaml_and_json_bodies_decode_identically(self):
        import json

        from domain.manifests import decode_resource_body

        yaml_body = b"""
slug: product-shot-description
description: Product description prompt.
draft:
  category: chat
  segments:
    - segmentId: role
      role: system
      cacheable: true
      order: 0
      templateBody: |-
        You are a copywriter.
        Describe only what the metadata supports.
  slots:
    - name: max_words
      type: number
      default: 200
"""
        json_body = json.dumps(
            {
                "slug": "product-shot-description",
                "description": "Product description prompt.",
                "draft": {
                    "category": "chat",
                    "segments": [
                        {
                            "segmentId": "role",
                            "role": "system",
                            "cacheable": True,
                            "order": 0,
                            "templateBody": "You are a copywriter.\nDescribe only what the metadata supports.",
                        }
                    ],
                    "slots": [{"name": "max_words", "type": "number", "default": 200}],
                },
            }
        ).encode()
        assert decode_resource_body(yaml_body, "application/yaml") == decode_resource_body(
            json_body, "application/json"
        )

    @pytest.mark.parametrize(
        ("scalar", "expected"),
        [
            ("yes", "yes"),
            ("no", "no"),
            ("on", "on"),
            ("off", "off"),
            ("Yes", "Yes"),
            ("2026-01-01", "2026-01-01"),
            ("1_000", "1_000"),
            ("0o17", "0o17"),
            ("0x1F", "0x1F"),
            ("1:30", "1:30"),
            ("~", None),
            ("null", None),
            ("true", True),
            ("false", False),
            ("42", 42),
            ("-7", -7),
            ("2.5", 2.5),
            ("1e3", 1000.0),
        ],
    )
    def test_only_json_equivalent_scalars_are_coerced(self, scalar, expected):
        """YAML 1.1's implicit types (yes/no booleans, dates, sexagesimals, octal,
        underscored ints) would silently rewrite a prompt's enum value or slot
        default. Only what JSON would have typed is typed."""
        from domain.manifests import decode_resource_body

        assert decode_resource_body(f"v: {scalar}\n".encode(), "application/yaml") == {
            "v": expected
        }

    def test_a_bare_scalar_document_is_refused(self):
        from domain.manifests import decode_resource_body

        with pytest.raises(ValueError, match="mapping or a list"):
            decode_resource_body(b"just a string\n", "application/yaml")

    def test_multiple_documents_are_refused(self):
        from domain.manifests import decode_resource_body

        with pytest.raises(ValueError, match="exactly one"):
            decode_resource_body(b"a: 1\n---\nb: 2\n", "application/yaml")

    def test_yaml_is_never_sniffed_without_the_content_type(self):
        """A markdown body whose lines look like ``key: value`` must stay text."""
        from domain.manifests import decode_resource_body

        body = b"Role: analyst\nTone: calm\n"
        assert decode_resource_body(body) == "Role: analyst\nTone: calm\n"
        assert decode_resource_body(body, "text/markdown") == "Role: analyst\nTone: calm\n"

    def test_json_content_type_refuses_non_json(self):
        from domain.manifests import decode_resource_body

        with pytest.raises(ValueError):
            decode_resource_body(b"not: json\n", "application/json")

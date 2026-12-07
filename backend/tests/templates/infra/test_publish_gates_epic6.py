"""Shipped content publishes only through the ordered validation gates.

The gate order is a contract, not an implementation detail: the first failing
gate names the error, so a manifest that is wrong twice is reported at the fault
the author must fix first. The suppression mechanism exists so a *provably
false* security finding can ship — with the justification recorded on the
immutable release, where it is as durable as the content it covers.

"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest
import yaml

from tests._support.node_manifests import make_release

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import (
    DuplicateLogicalIdError,
    InvalidBindingDeclarationError,
    InvalidManifestError,
    SnapshotKindMismatchError,
)
from templates.domain.manifests import (
    StandaloneResourceSource,
    TemplatePackageSource,
    parse_source_manifest,
)
from templates.domain.validation import (
    validate_binding_declarations,
    validate_body_variable_references,
    validate_package_manifest,
    validate_standalone_manifest,
)

from .test_publisher import (
    _AVAILABLE,
    _KIND_BY_REF,
    _package,
    _seed_releases,
    _standalone,
)

_REPO_ROOT = Path(__file__).resolve().parents[4]
_TEMPLATES_ROOT = _REPO_ROOT / "extensions" / "templates"

_SECRET = "AKIA" + "IOSFODNN7EXAMPLE"  # split so scanners do not flag the fixture


# ---------------------------------------------------------------------------
# The gates run in the declared order
# ---------------------------------------------------------------------------


class TestGateOrder:
    def test_package_gate_order_first_failure_wins(self, harness) -> None:
        """One manifest violating THREE gates reports the earliest one.

        Duplicate logical id (gate 2) + a bad binding (gate 6) + a planted secret
        (gate 7): the duplicate wins. Fix it, the binding wins. Fix that, the
        secret wins. The sequence IS the assertion.
        """
        _seed_releases(harness)
        data = _package()
        data["spec"]["resources"].append(copy.deepcopy(data["spec"]["resources"][0]))
        data["spec"]["node_requirements"][0]["integration_bindings"][0]["provider"] = ""
        data["metadata"]["name"] = f"leak {_SECRET}"

        with pytest.raises(DuplicateLogicalIdError):
            harness.publisher.publish_package(
                parse_source_manifest(data),
                version="9.0.0",
                available_resources=_AVAILABLE,
                release=make_release(),
            )

        data["spec"]["resources"].pop()
        with pytest.raises(InvalidBindingDeclarationError):
            harness.publisher.publish_package(
                parse_source_manifest(data),
                version="9.0.0",
                available_resources=_AVAILABLE,
                release=make_release(),
            )

        data["spec"]["node_requirements"][0]["integration_bindings"][0]["provider"] = "slack"
        with pytest.raises(InvalidManifestError, match="security scan"):
            harness.publisher.publish_package(
                parse_source_manifest(data),
                version="9.0.0",
                available_resources=_AVAILABLE,
                release=make_release(),
            )

    def test_kind_consistency_precedes_binding_validity(self, harness) -> None:
        """Gate 5 (snapshot/kind) fires before gate 6 (bindings)."""
        kinds = {**_KIND_BY_REF, "review-output-schema": "prompt"}  # lie about the kind
        _seed_releases(harness, kinds=kinds)
        data = _package()
        data["spec"]["node_requirements"][0]["integration_bindings"][0]["provider"] = ""

        with pytest.raises(SnapshotKindMismatchError) as exc:
            harness.publisher.publish_package(
                parse_source_manifest(data),
                version="9.0.0",
                available_resources=_AVAILABLE,
                release=make_release(),
            )
        assert exc.value.error_code == "TEMPLATE-009"

    def test_kind_mismatch_alone_is_009(self, harness) -> None:
        """A package declaring `schema` over a release that IS a prompt is refused.

        Discovered at import time this is a create call routed to the wrong
        destination service; at publish it costs a refusal while the author is
        present.
        """
        kinds = {**_KIND_BY_REF, "review-output-schema": "prompt"}
        _seed_releases(harness, kinds=kinds)
        with pytest.raises(SnapshotKindMismatchError):
            harness.publisher.publish_package(
                parse_source_manifest(_package()),
                version="9.0.0",
                available_resources=_AVAILABLE,
                release=make_release(),
            )

    def test_resource_count_ceiling_is_a_publish_gate_now(self) -> None:
        """The 100-resource ceiling refuses at publish, before anything exists.

        Plan time keeps its copy only to catch content published before this gate
        did — the plan-time docstring itself calls it 'really a publish-time gate'.
        """
        data = _package()
        template = data["spec"]["resources"][0]
        data["spec"]["resources"] = [
            {**copy.deepcopy(template), "logical_id": f"schema.{index}"} for index in range(101)
        ]
        data["spec"]["node_requirements"] = []
        with pytest.raises(InvalidManifestError, match="ceiling"):
            validate_package_manifest(parse_source_manifest(data))

    def test_standalone_binding_declarations_are_validated_at_publish(self) -> None:
        """The standalone plane's node requirements pass the same TEMPLATE-015 gate.

        This was a real gap: standalone manifests gained node requirements in story
        2.4 and publish never validated them, so a malformed binding surfaced at
        import — to a user who cannot fix the manifest.
        """
        data = _standalone()
        data["spec"]["node_requirements"] = [
            {
                "logical_node_ref": "nodes.slack",
                "node_type": "slack",
                "version_range": "^1.0.0",
                "integration_bindings": [{"ref": "s", "provider": "", "auth_type": "oauth2"}],
            }
        ]
        with pytest.raises(InvalidBindingDeclarationError):
            validate_standalone_manifest(parse_source_manifest(data))


# ---------------------------------------------------------------------------
# Resolved exact versions are pinned, never re-resolved
# ---------------------------------------------------------------------------


class TestResolutionIsPinned:
    def test_a_later_resource_publish_does_not_move_an_existing_release(self, harness) -> None:
        _seed_releases(harness)
        release = harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        resolved_before = {
            r.resource_logical_id: r.resource_version for r in release.resolved_resources
        }
        assert resolved_before["schema.review.output"] == "1.2.4"

        # A newer schema appears in the catalog. The stored release must not move.
        _seed_releases(harness, available={"review-output-schema": {"1.2.9"}})
        stored = harness.repo.get_package_release("sports-review-suite", "1.2.0")
        assert {
            r.resource_logical_id: r.resource_version for r in stored.resolved_resources
        } == resolved_before
        # Both halves of the resolution survive: the declared range AND the pin.
        by_id = {r.resource_logical_id: r for r in stored.resolved_resources}
        assert by_id["schema.review.output"].declared_version_range == "^1.2.0"


# ---------------------------------------------------------------------------
# Critical findings block; suppression requires a recorded justification
# ---------------------------------------------------------------------------


class TestSecuritySuppression:
    def _manifest_with_suppression(self, justification="Documentation example key, not live."):
        data = _standalone()
        data["spec"]["security_suppressions"] = [
            {"finding": "aws_access_key_id", "justification": justification}
        ]
        return data

    def test_critical_finding_blocks_without_a_suppression(self, harness) -> None:
        body = f"limit: ${{max_words}}\nkey: {_SECRET}\n".encode()
        with pytest.raises(InvalidManifestError, match="security scan"):
            harness.publisher.publish_standalone_resource(
                parse_source_manifest(_standalone()), body, release=make_release()
            )

    def test_suppression_with_justification_publishes_and_is_recorded(self, harness) -> None:
        body = f"limit: ${{max_words}}\nkey: {_SECRET}\n".encode()
        record = harness.publisher.publish_standalone_resource(
            parse_source_manifest(self._manifest_with_suppression()), body, release=make_release()
        )
        # The decision is on the immutable release, not only in the manifest.
        assert record.security_suppressions_applied == [
            {
                "finding": "aws_access_key_id",
                "justification": "Documentation example key, not live.",
            }
        ]
        stored = harness.repo.get_standalone_release("review-system-prompt", "3.1.2")
        assert stored.security_suppressions_applied == record.security_suppressions_applied

    def test_suppression_without_a_real_justification_is_refused(self) -> None:
        """A ten-character minimum is the difference between a decision and a shrug."""
        with pytest.raises(Exception, match="justification|at least"):
            parse_source_manifest(self._manifest_with_suppression(justification="ok"))

    def test_a_stale_suppression_is_refused_not_ignored(self, harness) -> None:
        """A suppression naming no current finding is a landmine, not a no-op.

        The day the scanner's pattern changes, the finding it used to cover comes
        back and the suppression silently re-arms. The manifest may only say true
        things.
        """
        body = b"limit: ${max_words}\nclean: true\n"
        with pytest.raises(InvalidManifestError, match="landmine|did not produce"):
            harness.publisher.publish_standalone_resource(
                parse_source_manifest(self._manifest_with_suppression()),
                body,
                release=make_release(),
            )

    def test_a_suppressed_finding_does_not_suppress_a_different_one(self, harness) -> None:
        body = f"limit: ${{max_words}}\nkey: {_SECRET}\ntoken: xoxb-{'0' * 12}\n".encode()
        with pytest.raises(InvalidManifestError, match="slack_token"):
            harness.publisher.publish_standalone_resource(
                parse_source_manifest(self._manifest_with_suppression()),
                body,
                release=make_release(),
            )


# ---------------------------------------------------------------------------
# Every shipped manifest passes the gates
# ---------------------------------------------------------------------------


def _shipped_manifests() -> list[Path]:
    return sorted(_TEMPLATES_ROOT.rglob("manifest.yaml"))


class TestShippedContentConforms:
    def test_the_shipped_library_is_present_and_complete(self) -> None:
        manifests = _shipped_manifests()
        assert len(manifests) >= 23, f"expected the shipped library, found {len(manifests)}"
        ids = {
            yaml.safe_load(p.read_text())["metadata"].get("standalone_resource_id")
            for p in manifests
        }
        for expected in (
            "default-video-pipeline",
            "default-image-pipeline",
            "default-audio-pipeline",
            "default-model-pipeline",
            "default-document-pipeline",
            "default-office-pipeline",
            "default-blend-pipeline",
        ):
            assert expected in ids, f"shipped library is missing {expected}"

    @pytest.mark.parametrize(
        "manifest_path",
        _shipped_manifests(),
        ids=lambda p: f"{p.parent.parent.name}@{p.parent.name}",
    )
    def test_every_shipped_manifest_passes_the_gates(self, manifest_path: Path) -> None:
        """Schema validity + the pure gates, against the real committed content."""
        data = yaml.safe_load(manifest_path.read_text())
        manifest = parse_source_manifest(data)  # schema validity (TEMPLATE-004 on failure)

        if isinstance(manifest, StandaloneResourceSource):
            validate_standalone_manifest(manifest)
            body_path = manifest_path.parent / manifest.spec.body.path
            if body_path.is_file():
                body = body_path.read_bytes()
                try:
                    decoded = json.loads(body.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    decoded = body.decode("utf-8", errors="replace")
                validate_body_variable_references(
                    decoded,
                    manifest.spec.variables,
                    ref=f"resource {manifest.metadata.standalone_resource_id!r}",
                )
        else:
            assert isinstance(manifest, TemplatePackageSource)
            validate_package_manifest(manifest)
            validate_binding_declarations(manifest.spec.node_requirements)

    # This validates every shipped manifest, so runtime grows with the catalog and can
    # exceed the default 120 s hang guard on a contended CI runner.
    @pytest.mark.timeout(600)
    def test_the_schema_file_admits_every_shipped_manifest(self) -> None:
        """The published JSON Schema and the Pydantic models agree on the library."""
        import jsonschema

        schema = json.loads((_REPO_ROOT / "docs/api/templates-manifests.schema.json").read_text())
        for manifest_path in _shipped_manifests():
            data = yaml.safe_load(manifest_path.read_text())
            jsonschema.validate(data, schema)


class TestDisplayNameScopingAtPackagePublish:
    """The scoping gate, through the real publisher.

    The unit coverage is in ``test_variable_lint.py``; this is the wiring — that the gate
    reads the RESOLVED releases (declarations live on resources, never on the package) and
    that it refuses before anything is written.
    """

    def _release(self, harness, resource_id: str, variable_name: str) -> None:
        from domain.models import StandaloneResourceRecord

        harness.repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id=resource_id,
                resource_version="1.0.0",
                name=resource_id,
                kind="pipeline",
                variables=[
                    {
                        "name": variable_name,
                        "type": "string",
                        "substitute_into": "display_name",
                        "default": "P",
                    }
                ],
            )
        )

    def _manifest(self) -> dict:
        return {
            "api_version": "medialake.templates/v1",
            "kind": "TemplatePackage",
            "metadata": {"package_id": "two-pipelines", "name": "Two Pipelines"},
            "spec": {
                "resources": [
                    {
                        "logical_id": "pipeline.video",
                        "kind": "pipeline",
                        "resource_ref": "video-pipeline",
                        "version_range": "^1.0.0",
                    },
                    {
                        "logical_id": "pipeline.audio",
                        "kind": "pipeline",
                        "resource_ref": "audio-pipeline",
                        "version_range": "^1.0.0",
                    },
                ]
            },
        }

    def test_a_shared_display_name_variable_is_refused(self, harness) -> None:
        from domain.errors import InvalidManifestError
        from domain.manifests import parse_source_manifest

        self._release(harness, "video-pipeline", "pipeline_name")
        self._release(harness, "audio-pipeline", "pipeline_name")

        with pytest.raises(InvalidManifestError, match="display-name variable"):
            harness.publisher.publish_package(
                parse_source_manifest(self._manifest()),
                version="1.0.0",
                available_resources={
                    "video-pipeline": {"1.0.0"},
                    "audio-pipeline": {"1.0.0"},
                },
                release=make_release(),
            )
        # Refused before anything landed: a half-written package release is exactly the
        # outcome the gate exists to prevent.
        assert harness.repo.get_package_release("two-pipelines", "1.0.0") is None

    def test_per_resource_names_publish(self, harness) -> None:
        from domain.manifests import parse_source_manifest

        self._release(harness, "video-pipeline", "video_pipeline_name")
        self._release(harness, "audio-pipeline", "audio_pipeline_name")

        release = harness.publisher.publish_package(
            parse_source_manifest(self._manifest()),
            version="1.0.0",
            available_resources={"video-pipeline": {"1.0.0"}, "audio-pipeline": {"1.0.0"}},
            release=make_release(),
        )
        assert release.package_release_version == "1.0.0"


# ---------------------------------------------------------------------------
# TEMPLATE-035 — a non-major release may not break its predecessor
# ---------------------------------------------------------------------------


class TestSemverGate:
    """Shared resources are upgraded within consumers' declared ranges, so publish holds
    every minor and patch to its predecessor's public contract."""

    _V1 = b"draft:\n  category: chat\n  slots:\n  - {name: transcript, type: string, required: true}\nlimit: ${max_words}\n"
    _BROKEN = b"draft:\n  category: chat\n  slots: []\nlimit: ${max_words}\n"

    def _publish(self, harness, version: str, body: bytes, waivers=None, breaking=False):
        data = _standalone()
        data["spec"]["declared_version"] = version
        if waivers is not None:
            data["spec"]["compatibility_waivers"] = waivers
        return harness.publisher.publish_standalone_resource(
            parse_source_manifest(data),
            body,
            release=make_release(
                **({"breaking": True, "change_kind": "breaking"} if breaking else {})
            ),
        )

    def test_breaking_minor_is_refused_and_nothing_is_written(self, harness) -> None:
        from templates.domain.errors import NonMajorBreakingChangeError

        self._publish(harness, "3.1.2", self._V1)
        with pytest.raises(NonMajorBreakingChangeError) as exc:
            self._publish(harness, "3.2.0", self._BROKEN)
        assert exc.value.error_code == "TEMPLATE-035"
        assert [c["code"] for c in exc.value.changes] == ["prompt.slots.removed:transcript"]
        assert harness.repo.get_standalone_release("review-system-prompt", "3.2.0") is None

    def test_compatible_minor_and_breaking_major_publish(self, harness) -> None:
        self._publish(harness, "3.1.2", self._V1)
        self._publish(harness, "3.2.0", self._V1 + b"extra: true\n")
        record = self._publish(harness, "4.0.0", self._BROKEN, breaking=True)
        assert record.resource_version == "4.0.0"

    def test_waiver_publishes_and_is_recorded_on_the_release(self, harness) -> None:
        self._publish(harness, "3.1.2", self._V1)
        record = self._publish(
            harness,
            "3.2.0",
            self._BROKEN,
            waivers=[
                {
                    "change": "prompt.slots.removed:transcript",
                    "reason": "Nothing ever bound this slot.",
                }
            ],
        )
        assert record.compatibility_waivers_applied == [
            {
                "change": "prompt.slots.removed:transcript",
                "detail": "slot 'transcript' was removed",
                "reason": "Nothing ever bound this slot.",
            }
        ]

    def test_declared_breaking_minor_is_refused(self, harness) -> None:
        from templates.domain.errors import NonMajorBreakingChangeError

        self._publish(harness, "3.1.2", self._V1)
        with pytest.raises(NonMajorBreakingChangeError, match="breaking: true"):
            self._publish(harness, "3.2.0", self._V1, breaking=True)

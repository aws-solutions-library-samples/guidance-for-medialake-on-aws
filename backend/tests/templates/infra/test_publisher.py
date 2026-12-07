"""End-to-end publish pipeline tests (moto DynamoDB + S3, fake search/events).

publish populates S3 + DynamoDB + projected
browse doc + event; re-publish → TEMPLATE-010; SemVer ranges resolved; secret
scan blocks; missing referenced resource → TEMPLATE-008.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from tests._support.node_manifests import make_release

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import (
    ImmutableArtifactError,
    InvalidManifestError,
    LogicalIdStabilityError,
    MissingReferencedResourceError,
)
from templates.domain.manifests import parse_source_manifest

TABLE_NAME = "test-templates-table"
BUCKET = "test-artifacts-bucket"


def _create_table() -> None:
    """Base PK/SK plus the single retained GSI4 (the other four are retired)."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    attr = lambda n: {"AttributeName": n, "AttributeType": "S"}  # noqa: E731
    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[attr("PK"), attr("SK"), attr("GSI4PK"), attr("GSI4SK")],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


class FakeSearch:
    def __init__(self) -> None:
        self.upserts: list[dict] = []

    def upsert(self, doc: dict) -> None:
        self.upserts.append(doc)


class _Harness:
    def __init__(self, publisher, repo, store, search, events) -> None:
        self.publisher = publisher
        self.repo = repo
        self.store = store
        self.search = search
        self.events = events


@pytest.fixture
def harness():
    with mock_aws():
        _create_table()
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=BUCKET)

        import templates.infra.artifact_store as art_mod
        import templates.infra.repositories as repo_mod

        repo_mod._dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        art_mod._s3 = boto3.client("s3", region_name="us-east-1")

        from templates.infra.artifact_store import S3ArtifactStore
        from templates.infra.publisher import Publisher
        from templates.infra.repositories import TemplatesRepository

        repo = TemplatesRepository(TABLE_NAME)
        store = S3ArtifactStore(BUCKET)
        search = FakeSearch()
        events: list = []
        publisher = Publisher(
            repo, store, search, event_publisher=events.append, now=lambda: "2026-01-01T00:00:00Z"
        )
        yield _Harness(publisher, repo, store, search, events)


def _standalone(**over) -> dict:
    base = {
        "api_version": "medialake.templates/v1",
        "kind": "StandaloneResource",
        "metadata": {
            "standalone_resource_id": "review-system-prompt",
            "name": "Review System Prompt",
            "kind": "prompt",
        },
        "spec": {
            "declared_version": "3.1.2",
            "body": {"content_type": "application/yaml", "path": "body.yaml"},
            "variables": [{"name": "max_words", "type": "number", "default": 200}],
        },
    }
    base.update(over)
    return base


def _package() -> dict:
    return copy.deepcopy(
        {
            "api_version": "medialake.templates/v1",
            "kind": "TemplatePackage",
            "metadata": {"package_id": "sports-review-suite", "name": "Sports Review Suite"},
            "spec": {
                "availability": {
                    "allowed_regions": ["us-east-1"],
                    "required_capabilities": ["pipelines"],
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
                        "dependencies": [{"type": "references", "target": "prompt.review.system"}],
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
                                "auth_type": "oauth2",
                                "required": True,
                            }
                        ],
                    }
                ],
            },
        }
    )


_AVAILABLE = {
    "review-output-schema": {"1.2.0", "1.2.4"},
    "review-system-prompt": {"3.1.0", "3.1.2"},
    "sports-review-main-pipeline": {"1.5.0", "1.5.9"},
}

_KIND_BY_REF = {
    "review-output-schema": "schema",
    "review-system-prompt": "prompt",
    "sports-review-main-pipeline": "pipeline",
}


def _seed_releases(harness, available=_AVAILABLE, kinds=_KIND_BY_REF) -> None:
    """Register the referenced standalone releases, as a real publish order would.

    The kind-consistency gate (TEMPLATE-009) reads each resolved release from the
    catalog, so a package can only be published *after* its resources — which is
    the production ordering the seeder and CI already follow.
    """
    from templates.domain.models import StandaloneResourceRecord

    for ref, versions in available.items():
        for version in versions:
            harness.repo.put_standalone_release(
                StandaloneResourceRecord(
                    standalone_resource_id=ref,
                    resource_version=version,
                    name=ref,
                    kind=kinds[ref],
                )
            )


class TestPublishStandalone:
    def test_publish_populates_s3_ddb_search_and_event(self, harness) -> None:
        manifest = parse_source_manifest(_standalone())
        record = harness.publisher.publish_standalone_resource(
            manifest, b"name: prompt\nlimit: ${max_words}\n", release=make_release()
        )

        assert record.resource_version == "3.1.2"
        # DynamoDB release + root
        assert harness.repo.get_standalone_release("review-system-prompt", "3.1.2") is not None
        assert (
            harness.repo.get_standalone_root("review-system-prompt").latest_release_version
            == "3.1.2"
        )
        # S3 body snapshot
        assert (
            harness.store.get_bytes(record.snapshot_s3_key)
            == b"name: prompt\nlimit: ${max_words}\n"
        )
        # projected browse doc
        assert harness.search.upserts[0]["doc_type"] == "resource"
        # The publish stamp rides root → browse doc: the `recent` sort and the
        # catalog's Published column read `released_at`, so a fresh publish
        # must project the same instant the release records.
        root = harness.repo.get_standalone_root("review-system-prompt")
        assert root.latest_released_at == record.released_at
        assert harness.search.upserts[0]["released_at"] == record.released_at
        # event
        assert harness.events[0].detail_type == "StandaloneResourcePublished"

    def test_dependencies_are_stored_under_the_key_the_planner_reads(self, harness) -> None:
        """The plan loader hands ``dependency_targets`` to ``_collect_edges`` verbatim,
        which reads ``target``. The publisher used to write ``standalone_resource_id``
        and drop the range, so every stored standalone dependency read back as a
        dependency on nothing."""
        manifest = parse_source_manifest(
            _standalone(
                spec={
                    "declared_version": "3.1.2",
                    "body": {"content_type": "application/yaml", "path": "body.yaml"},
                    "variables": [{"name": "max_words", "type": "number", "default": 200}],
                    "dependencies": [
                        {"type": "references", "target": "review-output-schema"},
                        {
                            "type": "depends_on",
                            "target": "analysis-audio-pipeline",
                            "version_range": "^1.0.0",
                        },
                    ],
                }
            )
        )
        record = harness.publisher.publish_standalone_resource(
            manifest, b"name: prompt\nlimit: ${max_words}\n", release=make_release()
        )

        assert record.dependency_targets == [
            {
                "target": "review-output-schema",
                "type": "references",
                "version_range": None,
                "ref": None,
            },
            {
                "target": "analysis-audio-pipeline",
                "type": "depends_on",
                "version_range": "^1.0.0",
                "ref": None,
            },
        ]
        published = json.loads(
            harness.store.get_bytes(
                harness.publisher.artifacts.resource_manifest_key("review-system-prompt", "3.1.2")
            )
        )
        assert published["spec"]["dependencies"] == [
            {"type": "references", "target": "review-output-schema"},
            {"type": "depends_on", "target": "analysis-audio-pipeline", "version_range": "^1.0.0"},
        ]

    def test_republish_is_immutable(self, harness) -> None:
        manifest = parse_source_manifest(_standalone())
        harness.publisher.publish_standalone_resource(
            manifest, b"body: ${max_words}\n", release=make_release()
        )
        with pytest.raises(ImmutableArtifactError) as exc:
            harness.publisher.publish_standalone_resource(
                manifest, b"body: ${max_words}\n", release=make_release()
            )
        assert exc.value.error_code == "TEMPLATE-010"

    def test_secret_scan_blocks_publish(self, harness) -> None:
        manifest = parse_source_manifest(_standalone())
        # Body must pass the reference lint first — the scan is the LAST gate
        # (publish gate order), so a body that is malformed anyway reports the
        # malformation. Split literal so secret scanners do not flag this fixture.
        planted = b"limit: ${max_words}\nkey: AKIA" + b"IOSFODNN7EXAMPLE"
        with pytest.raises(InvalidManifestError, match="security scan"):
            harness.publisher.publish_standalone_resource(manifest, planted, release=make_release())


class TestPublishPackage:
    def test_resolves_versions_and_persists(self, harness) -> None:
        _seed_releases(harness)
        manifest = parse_source_manifest(_package())
        release = harness.publisher.publish_package(
            manifest, version="1.2.0", available_resources=_AVAILABLE, release=make_release()
        )
        resolved = {r.resource_logical_id: r.resource_version for r in release.resolved_resources}
        assert resolved == {
            "schema.review.output": "1.2.4",
            "prompt.review.system": "3.1.2",
            "pipeline.review.main": "1.5.9",
        }
        assert release.required_integrations == ["slack"]
        # DynamoDB release + refs + edges + root latest
        assert harness.repo.get_package_release("sports-review-suite", "1.2.0") is not None
        assert len(harness.repo.list_resource_refs("sports-review-suite", "1.2.0")) == 3
        assert len(harness.repo.list_dependency_edges("sports-review-suite", "1.2.0")) == 2
        assert harness.repo.get_package("sports-review-suite").latest_release_version == "1.2.0"
        # The publish stamp rides root → browse doc (same contract as standalone).
        assert (
            harness.repo.get_package("sports-review-suite").latest_released_at
            == release.released_at
        )
        # S3 published manifest + projected package doc + event
        assert harness.store.get_json(release.manifest_s3_key)["kind"] == "PublishedTemplatePackage"
        assert harness.search.upserts[-1]["doc_type"] == "package"
        assert harness.search.upserts[-1]["released_at"] == release.released_at
        assert harness.events[-1].detail_type == "PackagePublished"

    def test_republish_is_immutable(self, harness) -> None:
        _seed_releases(harness)
        manifest = parse_source_manifest(_package())
        harness.publisher.publish_package(
            manifest, version="1.2.0", available_resources=_AVAILABLE, release=make_release()
        )
        with pytest.raises(ImmutableArtifactError):
            harness.publisher.publish_package(
                manifest, version="1.2.0", available_resources=_AVAILABLE, release=make_release()
            )

    def test_missing_referenced_resource_raises_008(self, harness) -> None:
        manifest = parse_source_manifest(_package())
        catalog = {k: v for k, v in _AVAILABLE.items() if k != "review-system-prompt"}
        with pytest.raises(MissingReferencedResourceError) as exc:
            harness.publisher.publish_package(
                manifest, version="1.2.0", available_resources=catalog, release=make_release()
            )
        assert exc.value.error_code == "TEMPLATE-008"


class TestLogicalIdStabilityGate:
    """Publish defends the update planner's join key (``TEMPLATE-029``).

    The planner matches a tenant's live resource to a resource in a newer release by
    ``resource_logical_id``, and publish is the only moment that key can be
    defended: releases are immutable, so once a silently-renamed release ships, the
    orphaning it causes is permanent for every tenant that updates through it.

    Prerequisite 1 (PRD OQ7)
    """

    @staticmethod
    def _drop_prompt(manifest_dict: dict) -> dict:
        manifest_dict["spec"]["resources"] = [
            resource
            for resource in manifest_dict["spec"]["resources"]
            if resource["logical_id"] != "prompt.review.system"
        ]
        # The pipeline referenced the prompt; the dependency has to go with it or the
        # earlier structural gate fires first and we would be testing that instead.
        for resource in manifest_dict["spec"]["resources"]:
            resource["dependencies"] = [
                dep
                for dep in resource.get("dependencies", [])
                if dep["target"] != "prompt.review.system"
            ]
        return manifest_dict

    def test_first_release_is_unconstrained(self, harness) -> None:
        _seed_releases(harness)
        harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )

    def test_dropping_a_logical_id_is_refused(self, harness) -> None:
        _seed_releases(harness)
        harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        with pytest.raises(LogicalIdStabilityError) as exc:
            harness.publisher.publish_package(
                parse_source_manifest(self._drop_prompt(_package())),
                version="1.3.0",
                available_resources=_AVAILABLE,
                release=make_release(),
            )
        assert exc.value.error_code == "TEMPLATE-029"
        assert "prompt.review.system" in str(exc.value)
        assert "1.2.0" in str(exc.value)  # names the release it is being judged against

    def test_a_declared_removal_publishes(self, harness) -> None:
        _seed_releases(harness)
        harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        second = self._drop_prompt(_package())
        second["spec"]["removed_resources"] = [
            {
                "logical_id": "prompt.review.system",
                "reason": "folded into the pipeline's own inline instructions",
            }
        ]
        release = harness.publisher.publish_package(
            parse_source_manifest(second),
            version="1.3.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        assert {r.resource_logical_id for r in release.resolved_resources} == {
            "schema.review.output",
            "pipeline.review.main",
        }

    def test_a_declared_rename_publishes_and_keeps_the_successor(self, harness) -> None:
        _seed_releases(harness)
        harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        second = _package()
        for resource in second["spec"]["resources"]:
            if resource["logical_id"] == "prompt.review.system":
                resource["logical_id"] = "prompt.review.v2"
                resource["renamed_from"] = "prompt.review.system"
            resource["dependencies"] = [
                {**dep, "target": "prompt.review.v2"}
                if dep["target"] == "prompt.review.system"
                else dep
                for dep in resource.get("dependencies", [])
            ]
        second["spec"]["node_requirements"] = []
        release = harness.publisher.publish_package(
            parse_source_manifest(second),
            version="1.3.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        resolved = {r.resource_logical_id for r in release.resolved_resources}
        assert "prompt.review.v2" in resolved
        assert "prompt.review.system" not in resolved

    def test_a_back_port_is_judged_against_its_own_ancestor(self, harness) -> None:
        """1.2.5 published after 1.3.0 is compared with 1.2.4, not with ``latest``.

        Against ``latest`` a back-port that legitimately lacks a resource 1.3.0 added
        reads as an undeclared removal — the lint would refuse back-ports as a class.
        """
        _seed_releases(harness)
        harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.4",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        with_extra = _package()
        with_extra["spec"]["resources"].append(
            {
                "logical_id": "schema.review.extra",
                "kind": "schema",
                "resource_ref": "review-output-schema",
                "version_range": "^1.2.0",
            }
        )
        harness.publisher.publish_package(
            parse_source_manifest(with_extra),
            version="1.3.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        # The back-port has the 1.2.4 resource set and declares no removal of the id
        # 1.3.0 added — which is correct, because it never had it.
        harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.5",
            available_resources=_AVAILABLE,
            release=make_release(),
        )

    def test_the_gate_runs_before_semver_resolution(self, harness) -> None:
        """A renamed join key is reported ahead of an unresolvable range.

        Gate order is a contract: the author must be sent to the fault they
        have to fix first, and "you renamed the identity" outranks "that range does
        not resolve" — fixing the range would publish the orphaning.
        """
        _seed_releases(harness)
        harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        broken = self._drop_prompt(_package())
        for resource in broken["spec"]["resources"]:
            if resource["logical_id"] == "schema.review.output":
                resource["version_range"] = "^9.0.0"  # nothing satisfies it
        with pytest.raises(LogicalIdStabilityError):
            harness.publisher.publish_package(
                parse_source_manifest(broken),
                version="1.3.0",
                available_resources=_AVAILABLE,
                release=make_release(),
            )


class TestRequiredVariablesReachBrowse:
    """A listing must be able to say "this will ask you for things".

    ``required_integrations`` was already projected onto the ROOT — which is what the
    browse doc is built from — so the grid could warn about a missing credential. Nothing
    equivalent existed for variables, so the one entry class that stops and asks for three
    bucket names looked identical to one that asks for nothing.

    Derived requiredness, not the stored ``required`` field: a declaration with no default
    is required whether or not it says so.
    """

    def test_a_standalone_root_carries_its_required_variables(self, harness) -> None:
        manifest = parse_source_manifest(
            _standalone(
                spec={
                    "declared_version": "3.1.2",
                    "body": {"content_type": "application/yaml", "path": "body.yaml"},
                    "variables": [
                        {"name": "target_bucket_name", "type": "string"},
                        {"name": "tone", "type": "string", "default": "neutral"},
                        {"name": "channel", "type": "string", "required": True},
                    ],
                }
            )
        )
        harness.publisher.publish_standalone_resource(
            manifest,
            b"bucket: ${target_bucket_name}\ntone: ${tone}\nchannel: ${channel}\n",
            release=make_release(),
        )

        root = harness.repo.get_standalone_root(manifest.metadata.standalone_resource_id)
        assert root is not None
        # `tone` has a default and is therefore genuinely optional; the other two are not.
        assert root.required_variables == ["channel", "target_bucket_name"]

    def test_the_browse_doc_projects_it(self, harness) -> None:
        from infra.browse_docs import build_browse_doc

        manifest = parse_source_manifest(
            _standalone(
                spec={
                    "declared_version": "3.1.2",
                    "body": {"content_type": "application/yaml", "path": "body.yaml"},
                    "variables": [{"name": "target_bucket_name", "type": "string"}],
                }
            )
        )
        harness.publisher.publish_standalone_resource(
            manifest, b"body: ${target_bucket_name}\n", release=make_release()
        )
        root = harness.repo.get_standalone_root(manifest.metadata.standalone_resource_id)

        doc = build_browse_doc(
            {**root.model_dump(mode="json"), "entity_type": "StandaloneResourceRoot"}
        )
        assert doc is not None
        assert doc["required_variables"] == ["target_bucket_name"]

    def test_an_entry_that_asks_for_nothing_projects_an_empty_list(self, harness) -> None:
        """Empty, never absent: a client branching on key presence and one branching on
        length are different clients, and the grid has to be one."""
        from infra.browse_docs import build_browse_doc

        manifest = parse_source_manifest(
            _standalone(
                spec={
                    "declared_version": "3.1.2",
                    "body": {"content_type": "application/yaml", "path": "body.yaml"},
                    "variables": [{"name": "tone", "type": "string", "default": "neutral"}],
                }
            )
        )
        harness.publisher.publish_standalone_resource(
            manifest, b"body: ${tone}\n", release=make_release()
        )
        root = harness.repo.get_standalone_root(manifest.metadata.standalone_resource_id)

        doc = build_browse_doc(
            {**root.model_dump(mode="json"), "entity_type": "StandaloneResourceRoot"}
        )
        assert doc["required_variables"] == []


class TestArtifactReadme:
    """the artifact-root README rides the publish onto the root record — living,
    replaced on every publish, never on the release."""

    def test_resource_root_carries_the_readme(self, harness) -> None:
        manifest = parse_source_manifest(_standalone())
        harness.publisher.publish_standalone_resource(
            manifest,
            b"name: prompt\nlimit: ${max_words}\n",
            release=make_release(),
            readme_markdown="# Review\n\nWhy.",
        )
        root = harness.repo.get_standalone_root("review-system-prompt")
        assert root.readme_markdown == "# Review\n\nWhy."
        release = harness.repo.get_standalone_release("review-system-prompt", "3.1.2")
        assert "readme_markdown" not in release.model_dump()

    def test_package_root_carries_the_readme_and_defaults_to_empty(self, harness) -> None:
        _seed_releases(harness)
        manifest = parse_source_manifest(_package())
        harness.publisher.publish_package(
            manifest, version="1.2.0", available_resources=_AVAILABLE, release=make_release()
        )
        assert harness.repo.get_package("sports-review-suite").readme_markdown == ""


class TestCrossResourceReferences:
    """A resource declares the names its body uses for other resources (`ref:`)."""

    _BODY = b'name: prompt\nschema: "{{ref:schema.review.output}}"\nlimit: ${max_words}\n'

    def test_a_standalone_reference_nothing_declares_is_refused(self, harness) -> None:
        manifest = parse_source_manifest(_standalone())
        with pytest.raises(InvalidManifestError, match="schema.review.output"):
            harness.publisher.publish_standalone_resource(
                manifest, self._BODY, release=make_release()
            )

    def test_a_declared_reference_publishes_and_is_stored_with_its_dependency(
        self, harness
    ) -> None:
        source = _standalone()
        source["spec"]["dependencies"] = [
            {
                "type": "references",
                "target": "review-output-schema",
                "ref": "schema.review.output",
            }
        ]
        record = harness.publisher.publish_standalone_resource(
            parse_source_manifest(source), self._BODY, release=make_release()
        )
        assert record.dependency_targets == [
            {
                "target": "review-output-schema",
                "type": "references",
                "version_range": None,
                "ref": "schema.review.output",
            }
        ]

    def _seed_prompt_referring_to_schema_as(self, harness, name: str) -> None:
        from templates.domain.models import StandaloneResourceRecord

        # Every release _seed_releases writes except the prompt's, which is seeded here
        # with its dependency (a release is immutable once written).
        available = {**_AVAILABLE, "review-system-prompt": {"3.1.0"}}
        _seed_releases(harness, available=available)
        harness.repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="review-system-prompt",
                resource_version="3.1.2",
                name="review-system-prompt",
                kind="prompt",
                dependency_targets=[
                    {"type": "references", "target": "review-output-schema", "ref": name}
                ],
            )
        )

    def test_a_member_naming_another_member_differently_is_refused(self, harness) -> None:
        self._seed_prompt_referring_to_schema_as(harness, "schema.something.else")
        with pytest.raises(InvalidManifestError, match="schema.something.else"):
            harness.publisher.publish_package(
                parse_source_manifest(_package()),
                version="1.2.0",
                available_resources=_AVAILABLE,
                release=make_release(),
            )

    def test_a_member_naming_another_member_as_the_package_does_publishes(self, harness) -> None:
        self._seed_prompt_referring_to_schema_as(harness, "schema.review.output")
        release = harness.publisher.publish_package(
            parse_source_manifest(_package()),
            version="1.2.0",
            available_resources=_AVAILABLE,
            release=make_release(),
        )
        assert release.package_release_version == "1.2.0"

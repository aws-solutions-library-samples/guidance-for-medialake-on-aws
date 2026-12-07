"""Unit tests for TemplatesRepository with moto-mocked DynamoDB.

Validates the tenant partitioning (every item keyed ``TENANT#{tenantId}``,
the former partition key demoted to the sort-key prefix, shipped content owned by
``SYSTEM``, ``scope``/``owner_tenant_id`` derived rather than persisted), plus
single-table CRUD, resolved refs, internal template CRUD + soft-delete, immutable
versions (``TEMPLATE-010`` / ``TEMPLATE-019``) and the retained GSI queries.
"""

from __future__ import annotations

import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.errors import ImmutableArtifactError, ImmutableVersionError
from templates.domain.models import (
    InternalTemplate,
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    StandaloneResourceRoot,
    TemplateVersion,
)
from templates.domain.partitions import PLATFORM_TENANT_ID, SYSTEM_TENANT_ID

TABLE_NAME = "test-templates-table"

# GSI1/GSI2/GSI3/GSI5 were retired with the re-key; they stay in this set so
# a regression that starts writing one again is caught as a structural leak.
_STRUCTURAL = {"PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK", "GSI3PK", "GSI3SK"}
_RETIRED_GSI_ATTRS = {f"GSI{n}{suffix}" for n in (1, 2, 3, 5) for suffix in ("PK", "SK")}

# ``tenant_guard.validate_tenant_pk`` requires a trailing ``#`` after the tenant
# id (it validates composite ``TENANT#{t}#THING#{id}`` keys), so it cannot check
# the bare partition keys this table uses. The prefix is asserted explicitly.
_TENANT_PK_PREFIX = "TENANT#"


def _create_table() -> None:
    """The shipped table shape: base PK/SK plus GSI4 (region)."""
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    attr = lambda name: {"AttributeName": name, "AttributeType": "S"}  # noqa: E731
    dynamodb.create_table(
        TableName=TABLE_NAME,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            attr("PK"),
            attr("SK"),
            attr("GSI4PK"),
            attr("GSI4SK"),
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


@pytest.fixture
def repo():
    with mock_aws():
        _create_table()
        import templates.infra.repositories as repo_mod

        repo_mod._dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        yield repo_mod.TemplatesRepository(table_name=TABLE_NAME)


def _raw_items(repo) -> list[dict]:
    """Every item on the table, keys included (the model layer strips them)."""
    return repo.table.scan()["Items"]


class TestPackages:
    def test_root_roundtrip_no_structural_leak(self, repo) -> None:
        repo.put_package(Package(package_id="sports-review-suite", name="Sports Review Suite"))
        pkg = repo.get_package("sports-review-suite")
        assert pkg is not None
        assert pkg.name == "Sports Review Suite"
        assert pkg.tenant_availability.mode == "all_tenants"
        for key in _STRUCTURAL:
            assert not hasattr(pkg, key)

    def test_release_is_immutable(self, repo) -> None:
        release = PackageRelease(package_id="p", package_release_version="1.2.0")
        repo.put_package_release(release)
        assert repo.get_package_release("p", "1.2.0") is not None
        with pytest.raises(ImmutableArtifactError) as exc:
            repo.put_package_release(release)
        assert exc.value.error_code == "TEMPLATE-010"

    def test_resource_refs_and_edges(self, repo) -> None:
        repo.put_resource_ref(
            "p",
            "1.2.0",
            ResolvedResource(
                resource_logical_id="schema.review.output",
                kind="schema",
                standalone_resource_id="review-output-schema",
                resource_version="1.2.4",
            ),
        )
        repo.put_dependency_edge("p", "1.2.0", "prompt.x", "schema.review.output", "references")
        refs = repo.list_resource_refs("p", "1.2.0")
        edges = repo.list_dependency_edges("p", "1.2.0")
        assert [r.resource_logical_id for r in refs] == ["schema.review.output"]
        assert edges == [{"from": "prompt.x", "to": "schema.review.output", "type": "references"}]

    def test_latest_pointer_and_release_listing(self, repo) -> None:
        repo.put_package(Package(package_id="p", name="P"))
        repo.put_package_release(PackageRelease(package_id="p", package_release_version="1.0.0"))
        repo.put_package_release(PackageRelease(package_id="p", package_release_version="1.2.0"))
        repo.set_latest_release("p", "1.2.0")
        assert repo.get_package("p").latest_release_version == "1.2.0"
        versions = {r.package_release_version for r in repo.list_package_releases("p")}
        assert versions == {"1.0.0", "1.2.0"}  # excludes the LATEST pointer

    def test_release_listing_excludes_nested_refs_and_edges(self, repo) -> None:
        """The release SK prefix is also its children's prefix — the filter is load-bearing."""
        repo.put_package_release(PackageRelease(package_id="p", package_release_version="1.2.0"))
        repo.put_resource_ref(
            "p",
            "1.2.0",
            ResolvedResource(
                resource_logical_id="schema.x",
                kind="schema",
                standalone_resource_id="x-schema",
                resource_version="1.0.0",
            ),
        )
        repo.put_dependency_edge("p", "1.2.0", "a", "b", "references")
        repo.set_latest_release("p", "1.2.0")
        releases = repo.list_package_releases("p")
        assert [r.package_release_version for r in releases] == ["1.2.0"]


class TestStandaloneResources:
    def test_root_and_release_roundtrip(self, repo) -> None:
        repo.put_standalone_root(
            StandaloneResourceRoot(
                standalone_resource_id="review-system-prompt",
                name="Review System Prompt",
                kind="prompt",
            )
        )
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="review-system-prompt",
                resource_version="3.1.2",
                kind="prompt",
            )
        )
        assert repo.get_standalone_root("review-system-prompt").kind.value == "prompt"
        assert repo.get_standalone_release("review-system-prompt", "3.1.2").kind.value == "prompt"

    def test_release_is_immutable(self, repo) -> None:
        record = StandaloneResourceRecord(
            standalone_resource_id="r", resource_version="1.0.0", kind="schema"
        )
        repo.put_standalone_release(record)
        with pytest.raises(ImmutableArtifactError):
            repo.put_standalone_release(record)


class TestInternalTemplates:
    TENANT = "tenant-123"

    def _make(self, **over) -> InternalTemplate:
        defaults = {"template_id": "tpl-1", "name": "Acme Ingest", "domain": "pipeline"}
        defaults.update(over)
        return InternalTemplate(**defaults)

    def test_crud_and_soft_delete(self, repo) -> None:
        repo.put_internal_template(self.TENANT, self._make())
        assert repo.get_internal_template(self.TENANT, "tpl-1").name == "Acme Ingest"
        repo.update_internal_template(self.TENANT, "tpl-1", {"description": "updated"})
        assert repo.get_internal_template(self.TENANT, "tpl-1").description == "updated"
        repo.soft_delete_internal_template(self.TENANT, "tpl-1")
        assert repo.get_internal_template(self.TENANT, "tpl-1").is_deleted is True

    def test_tenant_listing_excludes_deleted(self, repo) -> None:
        repo.put_internal_template(self.TENANT, self._make(template_id="tpl-1", name="A"))
        repo.put_internal_template(self.TENANT, self._make(template_id="tpl-2", name="B"))
        repo.soft_delete_internal_template(self.TENANT, "tpl-2")
        templates, _ = repo.list_internal_templates_by_tenant(self.TENANT)
        assert {t.template_id for t in templates} == {"tpl-1"}

    def test_tenant_listing_excludes_drafts_and_versions(self, repo) -> None:
        """Drafts and versions share the ``TEMPLATE#`` SK prefix with the root."""
        repo.put_internal_template(self.TENANT, self._make())
        repo.put_draft(self.TENANT, "tpl-1", {"body": {}})
        repo.put_template_version(
            self.TENANT, TemplateVersion(template_id="tpl-1", version="1.0.0", domain="pipeline")
        )
        templates, _ = repo.list_internal_templates_by_tenant(self.TENANT)
        assert [t.template_id for t in templates] == ["tpl-1"]

    def test_tenant_listing_is_partition_isolated(self, repo) -> None:
        repo.put_internal_template("t1", self._make(template_id="tpl-1"))
        repo.put_internal_template("t2", self._make(template_id="tpl-2"))
        mine, _ = repo.list_internal_templates_by_tenant("t1")
        assert [t.template_id for t in mine] == ["tpl-1"]

    def test_cross_tenant_point_read_is_unreachable(self, repo) -> None:
        """Isolation is the key shape, not a predicate a caller can forget."""
        repo.put_internal_template("t1", self._make())
        assert repo.get_internal_template("t2", "tpl-1") is None
        assert repo.resolve_internal_template("tpl-1", tenant_id="t2") is None

    def test_find_by_name_for_uniqueness(self, repo) -> None:
        repo.put_internal_template(self.TENANT, self._make())
        assert repo.find_internal_template_by_name(self.TENANT, "pipeline", "Acme Ingest")
        assert repo.find_internal_template_by_name(self.TENANT, "pipeline", "Other") is None
        repo.soft_delete_internal_template(self.TENANT, "tpl-1")
        assert repo.find_internal_template_by_name(self.TENANT, "pipeline", "Acme Ingest") is None

    def test_the_platform_wide_gsi_reads_are_gone(self, repo) -> None:
        """Both retired reads now live on the projection, not on a GSI.

        A tenant-partitioned index cannot express a platform-wide read, so keeping
        either method would have meant either a broken query or a non-partitioned
        index surviving the re-key.
        """
        assert not hasattr(repo, "list_internal_templates_by_domain")
        assert not hasattr(repo, "query_standalone_by_kind")


class TestPartitionResolution:
    def _make(self, template_id: str) -> InternalTemplate:
        return InternalTemplate(template_id=template_id, name="N", domain="pipeline")

    def test_resolves_own_partition_first(self, repo) -> None:
        repo.put_internal_template("t-1", self._make("tpl-shared"))
        repo.put_internal_template(PLATFORM_TENANT_ID, self._make("tpl-shared"))
        owner, template = repo.resolve_internal_template("tpl-shared", tenant_id="t-1")
        assert owner == "t-1"
        assert template.owner_tenant_id == "t-1"
        assert template.scope == "tenant"

    def test_resolves_platform_then_system(self, repo) -> None:
        repo.put_internal_template(PLATFORM_TENANT_ID, self._make("tpl-platform"))
        repo.put_internal_template(SYSTEM_TENANT_ID, self._make("tpl-shipped"))
        assert repo.resolve_internal_template("tpl-platform", tenant_id="t-1")[0] == (
            PLATFORM_TENANT_ID
        )
        assert repo.resolve_internal_template("tpl-shipped", tenant_id="t-1")[0] == SYSTEM_TENANT_ID

    def test_unknown_template_resolves_to_none(self, repo) -> None:
        assert repo.resolve_internal_template("nope", tenant_id="t-1") is None


class TestDerivedOwnership:
    def test_scope_derives_from_partition(self, repo) -> None:
        template = InternalTemplate(template_id="tpl-1", name="N", domain="pipeline")
        repo.put_internal_template(SYSTEM_TENANT_ID, template)
        repo.put_internal_template("t-1", template)
        assert repo.get_internal_template(SYSTEM_TENANT_ID, "tpl-1").scope == "platform"
        assert repo.get_internal_template(PLATFORM_TENANT_ID, "tpl-1") is None
        assert repo.get_internal_template("t-1", "tpl-1").scope == "tenant"

    def test_scope_and_owner_are_not_persisted(self, repo) -> None:
        repo.put_internal_template(
            "t-1", InternalTemplate(template_id="tpl-1", name="N", domain="pipeline")
        )
        item = next(i for i in _raw_items(repo) if i["entity_type"] == "InternalTemplate")
        assert "scope" not in item
        assert "owner_tenant_id" not in item

    def test_a_model_carried_owner_cannot_rehome_a_write(self, repo) -> None:
        """The explicit partition argument is the authority, not the model field."""
        lying = InternalTemplate(
            template_id="tpl-1", name="N", domain="pipeline", owner_tenant_id=SYSTEM_TENANT_ID
        )
        repo.put_internal_template("t-1", lying)
        assert repo.get_internal_template(SYSTEM_TENANT_ID, "tpl-1") is None
        assert repo.get_internal_template("t-1", "tpl-1").owner_tenant_id == "t-1"

    def test_scope_is_not_patchable(self, repo) -> None:
        repo.put_internal_template(
            "t-1", InternalTemplate(template_id="tpl-1", name="N", domain="pipeline")
        )
        updated = repo.update_internal_template(
            "t-1", "tpl-1", {"description": "d", "scope": "platform", "owner_tenant_id": "t-9"}
        )
        assert updated.scope == "tenant"
        assert updated.owner_tenant_id == "t-1"
        assert updated.description == "d"


class TestKeyShape:
    """Every item is keyed ``TENANT#{tenantId}``; the former PK is the SK prefix."""

    def test_every_partition_key_carries_the_bare_tenant_prefix(self, repo) -> None:
        repo.put_package(Package(package_id="p", name="P"))
        repo.put_package_release(PackageRelease(package_id="p", package_release_version="1.0.0"))
        repo.set_latest_release("p", "1.0.0")
        repo.put_resource_ref(
            "p",
            "1.0.0",
            ResolvedResource(
                resource_logical_id="s.x",
                kind="schema",
                standalone_resource_id="x",
                resource_version="1.0.0",
            ),
        )
        repo.put_dependency_edge("p", "1.0.0", "a", "b", "references")
        repo.put_standalone_root(
            StandaloneResourceRoot(standalone_resource_id="r", name="R", kind="prompt")
        )
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="r", resource_version="1.0.0", kind="prompt"
            )
        )
        repo.put_internal_template(
            "t-1", InternalTemplate(template_id="tpl-1", name="N", domain="pipeline")
        )
        repo.put_draft("t-1", "tpl-1", {"body": {}})
        repo.put_template_version(
            "t-1", TemplateVersion(template_id="tpl-1", version="1.0.0", domain="pipeline")
        )

        items = _raw_items(repo)
        assert len(items) == 10
        for item in items:
            assert item["PK"].startswith(_TENANT_PK_PREFIX), item
            # Bare partition key: exactly one ``#``, no entity segment.
            assert item["PK"].count("#") == 1, item
            if "GSI4PK" in item:
                assert item["GSI4PK"].startswith(_TENANT_PK_PREFIX), item

    def test_shipped_content_lands_in_the_system_partition(self, repo) -> None:
        repo.put_package(Package(package_id="p", name="P", allowed_regions=["us-east-1"]))
        repo.put_standalone_root(
            StandaloneResourceRoot(
                standalone_resource_id="r",
                name="R",
                kind="prompt",
                allowed_regions=["us-east-1"],
            )
        )
        for item in _raw_items(repo):
            assert item["PK"] == f"{_TENANT_PK_PREFIX}{SYSTEM_TENANT_ID}"
            assert item["GSI4PK"] == f"{_TENANT_PK_PREFIX}{SYSTEM_TENANT_ID}"
            assert item["GSI4SK"].startswith("REGION#us-east-1#")

    def test_former_partition_key_became_the_sort_key_prefix(self, repo) -> None:
        repo.put_package(Package(package_id="p", name="P"))
        repo.put_package_release(PackageRelease(package_id="p", package_release_version="1.0.0"))
        repo.put_resource_ref(
            "p",
            "1.0.0",
            ResolvedResource(
                resource_logical_id="s.x",
                kind="schema",
                standalone_resource_id="x",
                resource_version="1.0.0",
            ),
        )
        repo.put_dependency_edge("p", "1.0.0", "a", "b", "references")
        repo.put_standalone_root(
            StandaloneResourceRoot(standalone_resource_id="r", name="R", kind="prompt")
        )
        repo.put_internal_template(
            "t-1", InternalTemplate(template_id="tpl-1", name="N", domain="pipeline")
        )
        repo.put_draft("t-1", "tpl-1", {"body": {}})
        repo.put_template_version(
            "t-1", TemplateVersion(template_id="tpl-1", version="1.0.0", domain="pipeline")
        )
        sks = {i["SK"] for i in _raw_items(repo)}
        assert sks == {
            "PACKAGE#p#META",
            "PACKAGE#p#RELEASE#1.0.0",
            "PACKAGE#p#RELEASE#1.0.0#RESOURCE#s.x",
            "PACKAGE#p#RELEASE#1.0.0#EDGE#a#b",
            "RESOURCE#r#META",
            "TEMPLATE#tpl-1#META",
            "TEMPLATE#tpl-1#DRAFT",
            "TEMPLATE#tpl-1#VERSION#00001.00000.00000",
        }

    def test_only_gsi4_is_ever_written(self, repo) -> None:
        """GSI1/GSI2/GSI3/GSI5 are retired — writing one would need an index that
        no longer exists on the table, so it fails silently as a dead attribute."""
        repo.put_internal_template(
            "t-1", InternalTemplate(template_id="tpl-1", name="N", domain="pipeline")
        )
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="r", resource_version="1.0.0", kind="prompt"
            )
        )
        repo.put_package(Package(package_id="p", name="P", allowed_regions=["us-east-1"]))
        for item in _raw_items(repo):
            assert _RETIRED_GSI_ATTRS.isdisjoint(item.keys()), item


class TestDraftAndVersions:
    def test_draft_roundtrip(self, repo) -> None:
        repo.put_draft("t-1", "tpl-1", {"body": {"x": 1}, "variables": {}})
        draft = repo.get_draft("t-1", "tpl-1")
        assert draft == {"template_id": "tpl-1", "body": {"x": 1}, "variables": {}}

    def test_draft_is_partition_isolated(self, repo) -> None:
        repo.put_draft("t-1", "tpl-1", {"body": {"x": 1}})
        assert repo.get_draft("t-2", "tpl-1") is None

    def test_draft_roundtrip_preserves_numeric_types(self, repo) -> None:
        """Floats survive the DynamoDB round-trip as floats, ints as ints.

        DynamoDB has no float type: writing one raises outright, and reading a
        number back yields a ``Decimal``, which the artifact store would
        serialize as a string. Both directions are converted so a stored body is
        byte-identical to the JSON the author sent.
        """
        body = {
            "nodes": [{"configuration": {"confidence": 1.0, "threshold": 0.85, "retries": 3}}],
            "settings": {"timeout": 900, "autoStart": False},
        }
        repo.put_draft("t-1", "tpl-1", {"body": body, "variables": {}})
        draft = repo.get_draft("t-1", "tpl-1")
        assert draft["body"] == body
        config = draft["body"]["nodes"][0]["configuration"]
        # Fractional values stay floats; integral ones normalize to int (JSON
        # draws no distinction, and this matches the shared response serializer).
        assert isinstance(config["threshold"], float)
        assert config["confidence"] == 1
        assert isinstance(config["confidence"], int)
        assert isinstance(config["retries"], int)
        assert isinstance(draft["body"]["settings"]["timeout"], int)
        assert draft["body"]["settings"]["autoStart"] is False
        # The failure this guards against is a *string*, which no consumer coerces.
        assert not any(isinstance(v, str) for v in config.values())

    def test_version_with_fractional_variables_writes(self, repo) -> None:
        """A version's free-form ``variables`` carry the same author JSON as the body."""
        repo.put_template_version(
            "t-1",
            TemplateVersion(
                template_id="tpl-1",
                version="1.0.0",
                domain="pipeline",
                variables={"threshold": {"default": 0.75}},
            ),
        )
        stored = repo.get_template_version("t-1", "tpl-1", "1.0.0")
        assert float(stored.variables["threshold"]["default"]) == 0.75

    def test_versions_newest_first_and_immutable(self, repo) -> None:
        for v in ("1.0.0", "2.0.0", "2.1.0"):
            repo.put_template_version(
                "t-1", TemplateVersion(template_id="tpl-1", version=v, domain="pipeline")
            )
        listed = [v.version for v in repo.list_template_versions("t-1", "tpl-1")]
        assert listed == ["2.1.0", "2.0.0", "1.0.0"]
        assert repo.get_template_version("t-1", "tpl-1", "2.0.0") is not None
        with pytest.raises(ImmutableVersionError) as exc:
            repo.put_template_version(
                "t-1", TemplateVersion(template_id="tpl-1", version="2.1.0", domain="pipeline")
            )
        assert exc.value.error_code == "TEMPLATE-019"

    def test_versions_are_partition_isolated(self, repo) -> None:
        repo.put_template_version(
            "t-1", TemplateVersion(template_id="tpl-1", version="1.0.0", domain="pipeline")
        )
        assert repo.list_template_versions("t-2", "tpl-1") == []
        assert repo.get_template_version("t-2", "tpl-1", "1.0.0") is None

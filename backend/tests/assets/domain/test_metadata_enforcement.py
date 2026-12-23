"""B3.4 enforcement-order + versioning-degrade tests (domain, no AWS).

Pins metadata enforcement (validate → editability → grants → gate order; editable=false
422; grant-less 403; dry-run requires grant + editability) and the namespace write mode
(versioningEnabled=false simple-write; dry-run rejected) at the domain seam.
"""

from __future__ import annotations

import pytest
from domain.metadata_enforcement import (
    MetadataGrantDenied,
    assert_write_grant,
    editability_errors,
)
from domain.metadata_service import (
    NonVersionedDryRunRejected,
    apply_metadata_patch,
    record_system_namespace_write,
)
from domain.models import ComplianceStatus

from shared_utilities.metadata_grants import MetadataGrant
from tests.assets.domain.metadata_fakes import AcceptingValidator


class _FakeRepo:
    """Versioning-aware fake mirroring AssetRepository's metadata surface."""

    def __init__(self, core):
        self._core = core
        self.updated = None
        self.versions: dict[str, dict[int, dict]] = {}
        self.aliases: dict[str, dict] = {}

    def find_meta_core(self, tenant_id, asset_id):  # noqa: ARG002
        return self._core

    def update_meta_core(self, tenant_id, asset_id, updates, **_):  # noqa: ARG002
        self.updated = updates
        self._core = {**self._core, **updates}
        return self._core

    def get_meta_alias(self, tenant_id, asset_id, namespace):  # noqa: ARG002
        return self.aliases.get(namespace)

    def get_meta_version(self, tenant_id, asset_id, namespace, n):  # noqa: ARG002
        return self.versions.get(namespace, {}).get(int(n))

    def put_meta_version(self, tenant_id, asset_id, namespace, version, *, if_exists_ok=False):  # noqa: ARG002
        self.versions.setdefault(namespace, {})[int(version["version"])] = dict(version)

    def update_meta_alias(self, tenant_id, asset_id, namespace, updates):  # noqa: ARG002
        row = self.aliases.setdefault(namespace, {"namespace": namespace})
        row.update(updates)
        return dict(row)


class _DirectResolver:
    def __init__(self, versioning_enabled=True, write_mode="direct"):
        self._v = versioning_enabled
        self._wm = write_mode

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {"write_mode": self._wm, "versioning_enabled": self._v}


class _NoopValidator:
    """Validator that always passes (compliant/unvalidated) — isolates enforcement."""

    def __init__(self, status=ComplianceStatus.UNVALIDATED):
        self._status = status

    def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
        return self._status, [], {}


def _write_grant(namespaces=("*",)):
    return [MetadataGrant(actions=["write"], namespaces=list(namespaces))]


# ---------------------------------------------------------------------------
# editability_errors (pure)
# ---------------------------------------------------------------------------


def test_editability_errors_flags_non_editable_field():
    caps = {"dc": {"title": {"editable": False}, "note": {"editable": True}}}
    errors = editability_errors(caps, {"dc": {"title": "x", "note": "ok"}})
    assert errors == [
        {
            "field": "dc.title",
            "rule": "editable",
            "message": "Field 'title' in namespace 'dc' is not editable (editable=false).",
        }
    ]


def test_editability_errors_empty_when_all_editable_or_uncapped():
    caps = {"dc": {"title": {"editable": True}}}
    assert editability_errors(caps, {"dc": {"title": "x"}}) == []
    # Namespace with no capability block → no editability floor.
    assert editability_errors({}, {"other": {"a": 1}}) == []


# ---------------------------------------------------------------------------
# assert_write_grant (pure)
# ---------------------------------------------------------------------------


def test_assert_write_grant_denies_without_grant():
    with pytest.raises(MetadataGrantDenied):
        assert_write_grant([], "dc", grant_tenant_id="t1", resource_tenant_id="t1")


def test_assert_write_grant_denies_cross_tenant():
    with pytest.raises(MetadataGrantDenied):
        assert_write_grant(_write_grant(), "dc", grant_tenant_id="t1", resource_tenant_id="t2")


def test_assert_write_grant_allows_with_matching_grant():
    assert_write_grant(_write_grant(["dc"]), "dc", grant_tenant_id="t1", resource_tenant_id="t1")


# ---------------------------------------------------------------------------
# Enforcement order in apply_metadata_patch
# ---------------------------------------------------------------------------


class _ArtifactValidator:
    """Validator that returns a compiled artifact with a block-keyed capability block."""

    def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
        from domain.schema_validator import CAPABILITIES_KEY, CompiledArtifact

        artifact = CompiledArtifact(
            schema_id="dc",
            major=1,
            resolved_version="1.0.0",
            content_hash="h",
            compiled_schema={
                "type": "object",
                CAPABILITIES_KEY: {
                    "blk-1:fld-1": {"name": "locked", "editable": False},
                    "blk-1:fld-2": {"name": "open", "editable": True},
                },
            },
        )
        return ComplianceStatus.COMPLIANT, [], {"dc": artifact}


def test_editable_false_returns_422_nothing_persists():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"locked": "v"}},
        user_id="u1",
        validator=_ArtifactValidator(),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
    )
    assert not result.ok
    assert result.validation_errors[0]["rule"] == "editable"
    assert result.validation_errors[0]["field"] == "dc.locked"
    assert repo.updated is None  # nothing persisted


def test_an_editable_field_passes_the_floor():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"open": "v"}},
        user_id="u1",
        validator=_ArtifactValidator(),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
    )
    assert result.ok


def test_missing_write_grant_raises_403():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    with pytest.raises(MetadataGrantDenied):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"dc": {"title": "x"}},
            user_id="u1",
            validator=_NoopValidator(),
            write_mode_resolver=_DirectResolver(),
            grants=[],  # deny-by-default
        )
    assert repo.updated is None


def test_grants_precede_validation():
    """A caller without the grant is refused before the value is checked."""
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    calls = []

    class _FailValidator:
        def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
            calls.append(values)
            return (
                ComplianceStatus.NON_COMPLIANT,
                [{"field": "dc.title", "rule": "type", "message": "bad"}],
                {},
            )

    with pytest.raises(MetadataGrantDenied):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"dc": {"title": 1}},
            user_id="u1",
            validator=_FailValidator(),
            write_mode_resolver=_DirectResolver(),
            grants=[],
        )
    assert calls == []


def test_validation_precedes_editability():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})

    class _FailValidator:
        def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
            return (
                ComplianceStatus.NON_COMPLIANT,
                [{"field": "dc.title", "rule": "type", "message": "bad"}],
                {},
            )

    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"title": 1}},
        user_id="u1",
        validator=_FailValidator(),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
    )
    assert not result.ok
    assert result.validation_errors[0]["rule"] == "type"


# ---------------------------------------------------------------------------
# VersioningEnabled=false semantics
# ---------------------------------------------------------------------------


def test_versioning_disabled_user_patch_simple_write_no_version():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"title": "x"}},
        user_id="u1",
        validator=_NoopValidator(),
        write_mode_resolver=_DirectResolver(versioning_enabled=False),
        grants=_write_grant(),
    )
    assert result.ok
    # Mirror advanced, but NO MetaVersion / alias created.
    assert repo.updated["metadata"]["dc"] == {"title": "x"}
    assert repo.versions == {}
    assert repo.aliases == {}
    # Reported as production-advanced + non-versioned (drives versioned:false event).
    assert result.updated_namespaces == ["dc"]
    assert result.non_versioned_namespaces == ["dc"]
    assert result.results[0]["versioned"] is False


def test_versioning_disabled_system_dry_run_rejected():
    """A forced-candidate (test/draft) write has no candidate slot → reject."""
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    with pytest.raises(NonVersionedDryRunRejected):
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="dc",
            value={"title": "x"},
            principal="run-1",
            write_mode_resolver=_DirectResolver(versioning_enabled=False),
            validator=AcceptingValidator(),
            force_candidate=True,
        )
    assert repo.versions == {}


def test_versioning_disabled_system_write_simple():
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    outcome = record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="dc",
        value={"title": "x"},
        principal="run-1",
        write_mode_resolver=_DirectResolver(versioning_enabled=False),
        validator=AcceptingValidator(),
        force_candidate=False,
    )
    assert outcome["versioned"] is False
    assert outcome["version"] is None
    assert outcome["state"] == "production"
    assert repo._core["metadata"]["dc"] == {"title": "x"}
    assert repo.versions == {}

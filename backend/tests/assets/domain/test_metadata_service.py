"""Tests for in-process schema-scoped metadata validation + versioned writes (domain)."""

import pytest
from domain.metadata_service import (
    UnresolvedNamespaceReference,
    apply_metadata_patch,
    assert_namespace_resolved,
    project_version_record,
    record_system_namespace_write,
    repoint_production,
    resolve_metadata_read,
)
from domain.models import ComplianceStatus

from shared_utilities.namespace_governance import NamespaceNotGoverned, NamespaceNoUsableMajor
from shared_utilities.schema_client import SchemaUnavailableError
from tests.assets.domain.metadata_fakes import (
    AcceptingValidator,
    BindingResolver,
    no_block,
    no_usable_major,
    unavailable,
)


class _FakeRepo:
    """Versioning-aware fake mirroring AssetRepository's metadata surface."""

    def __init__(self, core):
        self._core = core
        self.updated = None
        self.versions: dict[str, dict[int, dict]] = {}  # ns -> {n: record}
        self.aliases: dict[str, dict] = {}  # ns -> alias row

    def find_meta_core(self, tenant_id, asset_id):  # noqa: ARG002
        return self._core

    def update_meta_core(self, tenant_id, asset_id, updates, **_):  # noqa: ARG002
        self.updated = updates
        return {**self._core, **updates}

    def get_meta_alias(self, tenant_id, asset_id, namespace):  # noqa: ARG002
        return self.aliases.get(namespace)

    def list_meta_aliases(self, tenant_id, asset_id):  # noqa: ARG002
        return [dict(a) for a in self.aliases.values()]

    def get_meta_version(self, tenant_id, asset_id, namespace, n):  # noqa: ARG002
        return self.versions.get(namespace, {}).get(int(n))

    def put_meta_version(self, tenant_id, asset_id, namespace, version, *, if_exists_ok=False):  # noqa: ARG002
        n = int(version["version"])
        ns_versions = self.versions.setdefault(namespace, {})
        if n in ns_versions:
            if if_exists_ok:
                return
            raise ValueError(f"Conflict: metadata version {namespace}#{n} already exists")
        ns_versions[n] = version

    def update_meta_alias(self, tenant_id, asset_id, namespace, updates):  # noqa: ARG002
        row = self.aliases.setdefault(namespace, {"namespace": namespace})
        row.update(updates)
        return dict(row)


class _FailingValidator:
    def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
        return (
            ComplianceStatus.NON_COMPLIANT,
            [{"field": "title", "rule": "required", "message": "missing"}],
            {},
        )


def test_unvalidated_when_no_schemas_persists_200():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"x": 1}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert result.ok
    assert result.compliance_status == ComplianceStatus.UNVALIDATED
    assert repo.updated["metadata"]["core"] == {"x": 1}
    assert result.updated_namespaces == ["core"]


def test_compliant_when_schemas_pinned():
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [{"schema_id": "s1", "major": 1}], "metadata": {}}
    )
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"s1": {"k": "v"}},
        user_id="u1",
        write_mode_resolver=BindingResolver([{"schema_id": "s1", "major": 1}]),
        validator=AcceptingValidator(),
    )

    assert result.ok
    assert result.compliance_status == ComplianceStatus.COMPLIANT


def test_non_compliant_rejects_without_persisting():
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [{"schema_id": "s1", "major": 1}], "metadata": {}}
    )
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"s1": {"bad": True}},
        user_id="u1",
        validator=_FailingValidator(),
        write_mode_resolver=BindingResolver([{"schema_id": "s1", "major": 1}]),
    )

    assert not result.ok
    assert result.updated_core is None
    assert repo.updated is None  # mirror not persisted
    assert repo.versions == {}  # no versions appended
    assert repo.aliases == {}  # no aliases touched
    assert result.validation_errors[0]["field"] == "title"


def test_merge_preserves_other_namespaces():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {"existing": {"a": 1}}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"new": {"b": 2}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert result.ok
    assert repo.updated["metadata"] == {"existing": {"a": 1}, "new": {"b": 2}}
    # untouched namespace is NOT migrated — lazy, on first touch only
    assert "existing" not in repo.versions


# ---------------------------------------------------------------------------
# Copy-on-write versioning
# ---------------------------------------------------------------------------


def test_fresh_namespace_creates_version_1_production_aliased():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"x": 1}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert result.created_versions == {"core": 1}
    assert repo.versions["core"][1]["value"] == {"x": 1}
    assert repo.versions["core"][1]["origin"] == "write"
    assert repo.versions["core"][1]["created_by"] == "u1"
    assert repo.aliases["core"]["production"] == 1
    assert repo.aliases["core"]["latest"] == 1


def test_existing_flat_namespace_lazily_migrates_to_version_1():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [],
            "metadata": {"core": {"old": "flat"}},
            "updated_by": "u-orig",
            "updated_at": "2026-01-01T00:00:00Z",
        }
    )
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"new": "field"}},
        user_id="u2",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    # VERSION#1 = pre-existing flat value, provenance from the core row
    v1 = repo.versions["core"][1]
    assert v1["value"] == {"old": "flat"}
    assert v1["origin"] == "migration"
    assert v1["created_by"] == "u-orig"
    assert v1["created_at"] == "2026-01-01T00:00:00Z"
    # VERSION#2 = merged result; production repointed
    v2 = repo.versions["core"][2]
    assert v2["value"] == {"old": "flat", "new": "field"}
    assert v2["origin"] == "write"
    assert v2["created_by"] == "u2"
    assert repo.aliases["core"]["production"] == 2
    assert repo.aliases["core"]["latest"] == 2
    assert result.created_versions == {"core": 2}
    # mirror (dual-home) equals the production value
    assert repo.updated["metadata"]["core"] == v2["value"]


def test_subsequent_write_appends_latest_plus_one():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"a": 1}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"b": 2}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert result.created_versions == {"core": 2}
    assert sorted(repo.versions["core"]) == [1, 2]
    # versions are immutable — v1 unchanged by the second write
    assert repo.versions["core"][1]["value"] == {"a": 1}
    assert repo.versions["core"][2]["value"] == {"b": 2}
    assert repo.aliases["core"]["production"] == 2


def test_migrated_namespace_not_remigrated_when_alias_exists():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {"core": {"a": 1}}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"b": 2}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    # second patch: alias exists → straight append, no second migration record
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": {"c": 3}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    origins = [v["origin"] for _, v in sorted(repo.versions["core"].items())]
    assert origins == ["migration", "write", "write"]
    assert repo.aliases["core"]["production"] == 3


def test_non_dict_patch_value_replaces():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {"core": {"a": 1}}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"core": ["now", "a", "list"]},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert repo.versions["core"][2]["value"] == ["now", "a", "list"]
    assert repo.updated["metadata"]["core"] == ["now", "a", "list"]


def test_merge_base_is_mirror_absorbs_worker_written_fields():
    """Fields merged straight into the mirror (technical worker) survive versioning."""
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"technical": {"codec": "h264"}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    # worker writes the mirror directly (bypasses the patch service)
    repo._core["metadata"] = {"technical": {"codec": "h264", "duration": 42}}

    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"technical": {"fps": 25}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    v2 = repo.versions["technical"][2]
    assert v2["value"] == {"codec": "h264", "duration": 42, "fps": 25}


def test_multi_namespace_patch_versions_each_namespace():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {"a": {"x": 1}}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"a": {"y": 2}, "b": {"z": 3}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert result.created_versions == {"a": 2, "b": 1}
    assert repo.aliases["a"]["production"] == 2
    assert repo.aliases["b"]["production"] == 1


def test_missing_asset_raises():
    repo = _FakeRepo(None)
    with pytest.raises(ValueError, match="not found"):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="ghost",
            patch={"core": {}},
            user_id="u1",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )


# ---------------------------------------------------------------------------
# Gate-aware write path
# ---------------------------------------------------------------------------


def _governed(ns, mode, **extra):
    return {"schema_id": ns, "major": 1, "write_mode": mode, **extra}


def test_review_mode_lands_as_candidate_production_and_mirror_untouched():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"title": "x"}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "review")]),
        validator=AcceptingValidator(),
    )

    assert result.ok  # not a validation failure
    assert repo.updated is None  # core/mirror untouched
    assert repo.aliases["dc"].get("candidate") == 1
    assert repo.aliases["dc"].get("production") is None
    assert repo.versions["dc"][1]["value"] == {"title": "x"}
    assert result.updated_namespaces == []  # nothing advanced → no event fields
    assert result.results == [
        {
            "namespace": "dc",
            "version": 1,
            "from_version": None,
            "state": "candidate",
            "write_mode": "review",
            "versioned": True,
        }
    ]


def test_gated_user_write_without_confidence_holds_candidate():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [_governed("dc", "gated", confidence_threshold=0.9)],
            "metadata": {},
        }
    )
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"k": "v"}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "gated", confidence_threshold=0.9)]),
        validator=AcceptingValidator(),
    )

    assert result.results[0]["state"] == "candidate"
    assert repo.aliases["dc"].get("candidate") == 1


# ---------------------------------------------------------------------------
# The namespace rule: no block / no usable major -> 422, unavailable -> 503, nothing stored
# ---------------------------------------------------------------------------


def _assert_nothing_stored(repo):
    assert repo.updated is None
    assert repo.versions == {}
    assert repo.aliases == {}


_REFUSALS = [
    (no_block, NamespaceNotGoverned, 422, "METADATA_NAMESPACE_NOT_GOVERNED"),
    (no_usable_major, NamespaceNoUsableMajor, 422, "METADATA_NAMESPACE_NO_USABLE_MAJOR"),
    (unavailable, SchemaUnavailableError, 503, "SCHEMA_UNAVAILABLE"),
]


@pytest.mark.parametrize(("make", "exc_type", "status", "code"), _REFUSALS)
def test_a_user_patch_is_refused_and_nothing_is_stored(make, exc_type, status, code):
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    with pytest.raises(exc_type) as raised:
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"dc": {"k": "v"}},
            user_id="u1",
            write_mode_resolver=make(),
            validator=AcceptingValidator(),
        )
    assert (raised.value.status_code, raised.value.error_code) == (status, code)
    _assert_nothing_stored(repo)


@pytest.mark.parametrize(("make", "exc_type", "status", "code"), _REFUSALS)
def test_a_system_write_is_refused_and_nothing_is_stored(make, exc_type, status, code):
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    with pytest.raises(exc_type) as raised:
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="dc",
            value={"k": "v"},
            principal="u1",
            write_mode_resolver=make(),
            validator=AcceptingValidator(),
        )
    assert (raised.value.status_code, raised.value.error_code) == (status, code)
    _assert_nothing_stored(repo)


def test_one_refused_namespace_leaves_every_namespace_of_the_patch_unwritten():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    resolver = no_block(only={"second"})
    with pytest.raises(NamespaceNotGoverned):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"first": {"a": 1}, "second": {"b": 2}},
            user_id="u1",
            write_mode_resolver=resolver,
            validator=AcceptingValidator(),
        )
    assert resolver.asked == ["first", "second"]
    _assert_nothing_stored(repo)


def test_an_unexpected_resolver_exception_is_a_503_not_a_candidate_write():
    class _ExplodingResolver:
        def resolve(self, applied_schemas, namespace):  # noqa: ARG002
            raise RuntimeError("boom")

    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    with pytest.raises(SchemaUnavailableError):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"dc": {"k": "v"}},
            user_id="u1",
            write_mode_resolver=_ExplodingResolver(),
            validator=AcceptingValidator(),
        )
    _assert_nothing_stored(repo)


def test_the_write_functions_have_no_default_resolver():
    import inspect

    import domain.metadata_service as service

    for fn in (apply_metadata_patch, record_system_namespace_write):
        param = inspect.signature(fn).parameters["write_mode_resolver"]
        assert param.default is inspect.Parameter.empty
    assert not hasattr(service, "SchemaBindingWriteModeResolver")
    assert not hasattr(service, "_DEFAULT_WRITE_MODE_RESOLVER")
    assert not hasattr(service, "record_migration_namespace_write")


def test_unknown_write_mode_fails_closed_to_candidate():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [_governed("dc", "banana")], "metadata": {}})
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"k": "v"}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "banana")]),
        validator=AcceptingValidator(),
    )

    assert result.results[0]["state"] == "candidate"


def test_mixed_patch_direct_advances_review_holds():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [_governed("gov", "review")],
            "metadata": {},
        }
    )
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"free": {"a": 1}, "gov": {"b": 2}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("gov", "review")]),
        validator=AcceptingValidator(),
    )

    # ungoverned namespace advanced; governed one held
    assert result.updated_namespaces == ["free"]
    assert repo.updated["metadata"] == {"free": {"a": 1}}  # gov absent from mirror
    states = {r["namespace"]: r["state"] for r in result.results}
    assert states == {"free": "production", "gov": "candidate"}
    assert repo.aliases["free"]["production"] == 1
    assert repo.aliases["gov"].get("candidate") == 1


def test_candidate_write_migrates_flat_value_first():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [_governed("dc", "review")],
            "metadata": {"dc": {"old": "flat"}},
        }
    )
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"new": "v"}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "review")]),
        validator=AcceptingValidator(),
    )

    # VERSION#1 = migrated flat value, production-aliased; VERSION#2 = candidate
    assert repo.versions["dc"][1]["origin"] == "migration"
    assert repo.aliases["dc"]["production"] == 1  # migration pinned production
    assert repo.aliases["dc"]["candidate"] == 2
    assert repo.versions["dc"][2]["value"] == {"old": "flat", "new": "v"}
    assert result.results[0]["state"] == "candidate"
    assert repo.updated is None  # mirror still the flat value


def test_next_write_after_candidate_appends_above_latest():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"a": 1}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "review")]),
        validator=AcceptingValidator(),
    )
    # namespace becomes ungoverned (config removed) → next write is direct
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"b": 2}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    # candidate at 1 survives; direct write appended at 2, never overwrote
    assert result.results[0] == {
        "namespace": "dc",
        "version": 2,
        "from_version": None,
        "state": "production",
        "write_mode": "direct",
        "versioned": True,
    }
    assert repo.aliases["dc"]["candidate"] == 1
    assert repo.aliases["dc"]["production"] == 2
    assert sorted(repo.versions["dc"]) == [1, 2]


# ---------------------------------------------------------------------------
# Provenance on every version
# ---------------------------------------------------------------------------


def test_system_write_stamps_run_provenance():
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )

    outcome = record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="system:source-media-info",
        run_id="exec-123",
        provenance={
            "origin": "system",
            "actor": {"kind": "service", "id": "video-media-info"},
            "contributions": [],
            "derivedFrom": [],
            "writtenAt": "t",
        },
        confidence=0.98,
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert outcome == {
        "namespace": "technical",
        "version": 1,
        "from_version": None,
        "state": "production",
        "compliance_status": "compliant",
        "effective_write_mode": "direct",
        "gate_reason": "gate_pass",
        "versioned": True,
    }
    v1 = repo.versions["technical"][1]
    assert v1["created_by_run_id"] == "exec-123"
    assert v1["provenance"]["actor"] == {"kind": "service", "id": "video-media-info"}
    assert "model_id" not in v1 and "generated_by" not in v1
    assert v1["confidence"] == 0.98
    assert v1["created_by"] == "system:source-media-info"


def test_system_write_force_candidate_overrides_direct_mode():
    """Trust boundary (ported): unverified/test runs never hit production."""
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    outcome = record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="nr-test-run",
        run_id="nr-test-run",
        force_candidate=True,
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    assert outcome["state"] == "candidate"
    assert outcome["gate_reason"] == "forced_candidate:unverified_or_test_run"
    # Candidate-held: the mirror must NOT advance.
    assert repo.updated is None
    assert repo.aliases["technical"].get("production") is None
    assert repo.aliases["technical"]["candidate"] == 1


def test_system_write_mode_override_applies_caller_precedence():
    """Namespace default ← caller override (review holds candidate)."""
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    outcome = record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="nr-1",
        run_id="nr-1",
        write_mode_override="review",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    assert outcome["state"] == "candidate"
    assert outcome["effective_write_mode"] == "review"
    # Unknown override values are ignored in favor of the namespace default.
    outcome2 = record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "hevc"},
        principal="nr-2",
        run_id="nr-2",
        write_mode_override="bogus",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    assert outcome2["state"] == "production"


def test_system_write_never_touches_compliance_fields():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [],
            "metadata": {},
            "compliance_status": "non_compliant",
            "validation_errors": [{"field": "x"}],
        }
    )

    record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="sys",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    assert "compliance_status" not in repo.updated
    assert "validation_errors" not in repo.updated
    assert repo.updated["metadata"]["technical"] == {"codec": "h264"}
    assert repo.updated["updated_by"] == "sys"


def test_system_write_replaces_not_merges():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [],
            "metadata": {"technical": {"stale": True, "codec": "old"}},
        }
    )

    record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="sys",
        run_id="exec-1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    # re-probe replaces the namespace wholesale — no stale keys survive
    assert repo.updated["metadata"]["technical"] == {"codec": "h264"}
    # but the OLD flat value was migrated to VERSION#1 first (no data loss)
    assert repo.versions["technical"][1]["value"] == {"stale": True, "codec": "old"}
    assert repo.versions["technical"][1]["origin"] == "migration"
    assert repo.versions["technical"][2]["value"] == {"codec": "h264"}


def test_system_write_governed_namespace_parks_candidate_no_mirror():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [_governed("technical", "gated", confidence_threshold=0.9)],
            "metadata": {},
            "compliance_status": "compliant",
        }
    )

    outcome = record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="sys",
        run_id="exec-1",
        confidence=0.4,
        write_mode_resolver=BindingResolver(
            [_governed("technical", "gated", confidence_threshold=0.9)]
        ),
        validator=AcceptingValidator(),
    )

    assert outcome["state"] == "candidate"  # low confidence held by the gate
    assert repo.updated is None  # mirror untouched
    assert repo.aliases["technical"].get("candidate") == 1


def test_system_write_high_confidence_passes_gate():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [_governed("technical", "gated", confidence_threshold=0.9)],
            "metadata": {},
            "compliance_status": "compliant",
        }
    )

    outcome = record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="sys",
        run_id="exec-1",
        confidence=0.95,
        write_mode_resolver=BindingResolver(
            [_governed("technical", "gated", confidence_threshold=0.9)]
        ),
        validator=AcceptingValidator(),
    )

    assert outcome["state"] == "production"


def test_system_write_missing_asset_raises():
    with pytest.raises(ValueError, match="not found"):
        record_system_namespace_write(
            _FakeRepo(None),
            tenant_id="t1",
            asset_id="ghost",
            namespace="technical",
            value={},
            principal="sys",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )


def test_user_write_provenance_is_server_stamped_never_from_body():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})

    # a body trying to smuggle provenance: top-level key = namespace named
    # "createdBy" (data); field-level keys = value payload (data)
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={
            "createdBy": {"attacker": True},
            "dc": {"created_by": "attacker", "created_by_run_id": "fake-run"},
        },
        user_id="u-real",
        write_mode_resolver=BindingResolver([_governed("dc", "review")]),
        validator=AcceptingValidator(),
    )

    # provenance fields on the version records are server-stamped only
    assert repo.versions["createdBy"][1]["created_by"] == "u-real"
    dc_v1 = repo.versions["dc"][1]
    assert dc_v1["created_by"] == "u-real"
    assert "created_by_run_id" not in dc_v1  # user writes carry no run identity
    # the smuggled keys are just value data
    assert dc_v1["value"] == {"created_by": "attacker", "created_by_run_id": "fake-run"}


# ---------------------------------------------------------------------------
# Promote / rollback
# ---------------------------------------------------------------------------


def _candidate_repo():
    """Namespace with candidate v1 parked (review mode), no production yet."""
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"title": "cand"}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "review")]),
        validator=AcceptingValidator(),
    )
    return repo


def test_promote_candidate_repoints_clears_candidate_and_syncs_mirror():
    repo = _candidate_repo()

    res = repoint_production(
        repo, tenant_id="t1", asset_id="a1", namespace="dc", n=1, user_id="u2", action="promote"
    )

    assert res == {"from_version": None, "to_version": 1, "value": {"title": "cand"}}
    assert repo.aliases["dc"]["production"] == 1
    assert repo.aliases["dc"].get("candidate") is None  # consumed
    assert repo.aliases["dc"]["latest"] == 1  # untouched
    assert repo.updated["metadata"]["dc"] == {"title": "cand"}  # mirror follows
    assert "compliance_status" not in repo.updated  # never recomputed by repoint


def test_promote_older_version_leaves_candidate_parked():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"a": 1}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"b": 2}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    # park a candidate at v3
    repo._core["metadata"] = {"dc": {"a": 1, "b": 2}}
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"c": 3}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "review")]),
        validator=AcceptingValidator(),
    )
    assert repo.aliases["dc"]["candidate"] == 3

    repoint_production(
        repo, tenant_id="t1", asset_id="a1", namespace="dc", n=1, user_id="u2", action="promote"
    )

    assert repo.aliases["dc"]["production"] == 1
    assert repo.aliases["dc"]["candidate"] == 3  # still parked for its reviewer


def test_rollback_repoints_without_copy_and_next_write_appends_above():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    for patch_val in ({"v": 1}, {"v": 2}, {"v": 3}):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"dc": patch_val},
            user_id="u1",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )
        repo._core["metadata"] = repo.updated["metadata"]

    res = repoint_production(
        repo, tenant_id="t1", asset_id="a1", namespace="dc", n=1, user_id="u2", action="rollback"
    )

    assert res["from_version"] == 3
    assert repo.aliases["dc"]["production"] == 1
    assert len(repo.versions["dc"]) == 3  # repoint, no copy
    assert repo.updated["metadata"]["dc"] == {"v": 1}

    # next write appends ABOVE the full history (latest untouched by rollback)
    repo._core["metadata"] = repo.updated["metadata"]
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"v": 4}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    assert result.created_versions == {"dc": 4}


def test_repoint_missing_version_raises_not_found():
    repo = _candidate_repo()
    with pytest.raises(ValueError, match="not found"):
        repoint_production(
            repo, tenant_id="t1", asset_id="a1", namespace="dc", n=9, user_id="u2", action="promote"
        )


def test_repoint_missing_asset_raises_not_found():
    with pytest.raises(ValueError, match="not found"):
        repoint_production(
            _FakeRepo(None),
            tenant_id="t1",
            asset_id="ghost",
            namespace="dc",
            n=1,
            user_id="u2",
            action="promote",
        )


# ---------------------------------------------------------------------------
# Alias-resolved reads
# ---------------------------------------------------------------------------


def test_resolve_metadata_read_missing_asset_returns_none():
    assert resolve_metadata_read(_FakeRepo(None), tenant_id="t1", asset_id="ghost") is None


def test_resolve_metadata_read_versioned_namespace_carries_version_metadata():
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [{"schema_id": "dc", "major": 1}], "metadata": {}}
    )
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"title": "x"}},
        user_id="u1",
        write_mode_resolver=BindingResolver([{"schema_id": "dc", "major": 1}]),
        validator=AcceptingValidator(),
    )
    repo._core["metadata"] = repo.updated["metadata"]
    repo._core["compliance_status"] = "compliant"

    read = resolve_metadata_read(repo, tenant_id="t1", asset_id="a1")

    assert read["metadata"] == {"dc": {"title": "x"}}
    (entry,) = read["namespaces"]
    assert entry["namespace"] == "dc"
    assert entry["active_version"] == 1
    assert entry["version_count"] == 1
    assert entry["provenance"]["created_by"] == "u1"
    assert entry["provenance"]["origin"] == "write"
    assert entry["provenance"]["created_at"]
    # pinned schema namespace carries the asset-level compliance status
    assert entry["compliance_status"] == "compliant"
    # direct-mode write → no parked candidate (banner slot)
    assert entry["candidate_version"] is None


def test_resolve_metadata_read_exposes_parked_candidate():
    """A gate-held candidate surfaces per-namespace (⚠ Review banner)."""
    repo = _candidate_repo()
    read = resolve_metadata_read(repo, tenant_id="t1", asset_id="a1")
    entries = {e["namespace"]: e for e in read["namespaces"]}
    assert entries["dc"]["candidate_version"] is not None


def test_candidate_only_namespace_is_attributed():
    """A parked candidate carries provenance for the version awaiting review.

    Provenance used to be built from the production version only, so a namespace
    whose sole content was a gate-held candidate reported ``provenance: None`` —
    the reviewer saw "⚠ Candidate v1 in review" with no author, run or time for
    the write they were being asked to approve. ``state``/``version`` say which
    version the attribution belongs to so it is never read as the live value's.
    """
    repo = _candidate_repo()

    read = resolve_metadata_read(repo, tenant_id="t1", asset_id="a1")
    entry = {e["namespace"]: e for e in read["namespaces"]}["dc"]

    assert entry["active_version"] is None, "nothing promoted in this fixture"
    prov = entry["provenance"]
    assert prov is not None, "candidate-only namespace must still be attributed"
    assert prov["created_by"] == "u1"
    assert prov["created_at"]
    assert prov["version"] == entry["candidate_version"]
    assert prov["state"] == "candidate"
    # Attribution is metadata ABOUT the write — never the written values.
    assert "value" not in prov


def test_promoted_namespace_attributes_production_not_candidate():
    """With a production version present, provenance describes production."""
    repo = _candidate_repo()
    repoint_production(
        repo, tenant_id="t1", asset_id="a1", namespace="dc", n=1, user_id="u2", action="promote"
    )
    repo._core["metadata"] = repo.updated["metadata"]

    read = resolve_metadata_read(repo, tenant_id="t1", asset_id="a1")
    entry = {e["namespace"]: e for e in read["namespaces"]}["dc"]

    assert entry["active_version"] == 1
    assert entry["provenance"]["state"] == "production"
    assert entry["provenance"]["version"] == 1


def test_resolve_metadata_read_mirror_only_namespace_degrades_honestly():
    repo = _FakeRepo(
        {
            "asset_id": "a1",
            "schemas": [],
            "metadata": {"technical": {"codec": "h264"}},
            "compliance_status": "compliant",
        }
    )

    read = resolve_metadata_read(repo, tenant_id="t1", asset_id="a1")

    (entry,) = read["namespaces"]
    assert entry["namespace"] == "technical"
    assert entry["active_version"] is None
    assert entry["version_count"] == 0
    assert entry["provenance"] is None
    # unpinned namespace never claims the asset-level compliance status
    assert entry["compliance_status"] == "unvalidated"


def test_resolve_metadata_read_union_is_sorted_and_complete():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {"zeta": {"z": 1}}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"alpha": {"a": 1}},
        user_id="u1",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    repo._core["metadata"] = repo.updated["metadata"]

    read = resolve_metadata_read(repo, tenant_id="t1", asset_id="a1")

    assert [e["namespace"] for e in read["namespaces"]] == ["alpha", "zeta"]


def test_project_version_record_drops_row_internals_and_coerces_numbers():
    from decimal import Decimal

    projected = project_version_record(
        {
            "version": Decimal("3"),
            "value": {"k": "v"},
            "origin": "write",
            "created_by": "u1",
            "confidence": Decimal("0.9"),
            "created_at": "2026-07-15T00:00:00Z",
            "entity_type": "meta_version",
            "tenant_id": "t1",
            "namespace": "dc",
            "PK": "TENANT#t1#ASSET#a1",
        }
    )

    assert projected["version"] == 3 and isinstance(projected["version"], int)
    assert projected["confidence"] == 0.9 and isinstance(projected["confidence"], float)
    for leaked in ("entity_type", "tenant_id", "namespace", "PK"):
        assert leaked not in projected


def test_system_write_stamps_execution_id_for_friendly_attribution():
    """The producing EXECUTION rides the version, not just the node-run id.

    ``created_by_run_id`` is a node-run id, which no read API can turn into a
    pipeline name — so the UI could only ever show a bare UUID. The route already
    resolves the execution while verifying the run for the gate, so the id is
    stamped here and the read side resolves it to the pipeline's friendly name.
    Only the stable id is stored; the display name would go stale on rename.
    """
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})

    record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="run-abc",
        run_id="run-abc",
        execution_id="exec-42",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    version = repo.versions["technical"][1]
    assert version["created_by_run_id"] == "run-abc"
    assert version["execution_id"] == "exec-42"

    read = resolve_metadata_read(repo, tenant_id="t1", asset_id="a1")
    entry = {e["namespace"]: e for e in read["namespaces"]}["technical"]
    assert entry["provenance"]["execution_id"] == "exec-42"


def test_system_write_without_execution_id_omits_the_field():
    """A manual/legacy system write (no verifiable run) stamps no execution."""
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})

    record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="technical",
        value={"codec": "h264"},
        principal="system",
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )

    version = repo.versions["technical"][1]
    assert "execution_id" not in version


# ---------------------------------------------------------------------------
# Unresolved template references as namespaces
#
# Found live on `<prefix>-<env>`: a transcription pipeline assembled outside its
# template package carried `{{ref:schema.transcript.summary}}` through to the
# write, and the asset-whole plane accepted it — minting a namespace literally
# named after the placeholder and holding a real transcript summary in it. The
# segment plane already 404s a namespace with no record; these are the
# asset-whole counterpart.
# ---------------------------------------------------------------------------


def test_system_write_rejects_an_unresolved_namespace_reference():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})

    with pytest.raises(UnresolvedNamespaceReference) as excinfo:
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="{{ref:schema.transcript.summary}}",
            value={"transcriptStatus": "completed"},
            principal="run-abc",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )

    assert excinfo.value.namespace == "{{ref:schema.transcript.summary}}"
    # Nothing persisted — not a version, not an alias, not the mirror.
    assert repo.versions == {}
    assert repo.aliases == {}
    assert repo.updated is None


def test_user_patch_rejects_an_unresolved_namespace_reference():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})

    with pytest.raises(UnresolvedNamespaceReference):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"{{ref:schema.review.output}}": {"x": 1}},
            user_id="u1",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )

    assert repo.versions == {}
    assert repo.updated is None


def test_a_patch_is_refused_whole_when_only_one_namespace_is_a_placeholder():
    """All-or-nothing: a good namespace in the same patch must not land alone.

    A partially applied patch is the worst outcome here — the caller is told the
    write failed while half of it persisted.
    """
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})

    with pytest.raises(UnresolvedNamespaceReference):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"technical": {"codec": "h264"}, "{{ref:schema.x}}": {"y": 2}},
            user_id="u1",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )

    assert repo.versions == {}
    assert repo.updated is None


def test_the_guard_is_refused_before_the_missing_asset_check():
    """A placeholder namespace and a missing asset have different fixes.

    Reporting 404 first would send someone looking for the asset.
    """
    repo = _FakeRepo(None)

    with pytest.raises(UnresolvedNamespaceReference):
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="ghost",
            namespace="{{ref:schema.transcript.summary}}",
            value={},
            principal="system",
            write_mode_resolver=BindingResolver(),
            validator=AcceptingValidator(),
        )


def test_legitimate_namespace_ids_are_not_refused():
    """No false positives: the guard matches mustache delimiters only.

    `technical` has no namespace record on a live deployment and is still
    written by the technical-metadata worker, which is why this guard does not
    require one.
    """
    for namespace in ("technical", "audio.transcript", "sch-af77311f-9f3b-4581-829d-aad9692917e8"):
        assert_namespace_resolved(namespace)  # does not raise


def test_system_write_stamps_the_provenance_stamp_verbatim():
    """An AI-produced value carries the ONE stamp: which prompt version and model
    produced it (as contributions), from which run — as the route built it."""
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    stamp = {
        "origin": "pipeline",
        "actor": {"kind": "pipeline", "id": "pipe-1"},
        "writerRun": {
            "executionId": "exec-1",
            "nodeRunId": "nr-1",
            "pipeline": {"kind": "pipeline", "id": "pipe-1", "nameAtWrite": "Products"},
            "node": {
                "kind": "node",
                "id": "update-asset-metadata",
                "nameAtWrite": "update-asset-metadata",
            },
        },
        "contributions": [
            {
                "role": "description",
                "invocationId": "inv-1",
                "assurance": "asserted",
                "model": {
                    "kind": "model",
                    "id": "m",
                    "coordinate": "bedrock/anthropic.claude-3-haiku",
                    "nameAtWrite": "Claude 3 Haiku",
                },
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3PSD",
                    "version": 3,
                    "coordinate": "product-shot-description",
                    "nameAtWrite": "Product Shot Description",
                },
            }
        ],
        "derivedFrom": [],
        "writtenAt": "t",
    }
    record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="descriptive",
        value={"product_description": "A red mug."},
        principal="nr-1",
        run_id="nr-1",
        provenance=stamp,
        write_mode_resolver=BindingResolver(),
        validator=AcceptingValidator(),
    )
    v1 = repo.versions["descriptive"][1]
    assert v1["provenance"] == stamp
    assert "generated_by" not in v1 and "model_id" not in v1


# ---------------------------------------------------------------------------
# The value checked is the value stored; nothing pins a major (phase 5)
# ---------------------------------------------------------------------------


def test_a_patch_is_checked_as_merged_into_the_stored_value():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {"dc": {"a": 1, "b": 2}}})
    validator = AcceptingValidator()
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"b": 3}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "direct")]),
        validator=validator,
    )
    [seen] = validator.seen
    assert seen["values"] == {"dc": {"a": 1, "b": 3}}
    assert seen["sent_keys"] == {"dc": frozenset({"b"})}
    assert seen["bindings"] == {"dc": [{"schemaId": "dc", "major": 1}]}


def test_a_new_namespace_is_checked_whole():
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    validator = AcceptingValidator()
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"b": 3}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "direct")]),
        validator=validator,
    )
    assert validator.seen[0]["sent_keys"] == {}


def test_an_unpinned_asset_is_checked_against_the_namespaces_own_binding():
    """No ``schemas`` list on the asset: the binding comes from the resolved config."""
    repo = _FakeRepo({"asset_id": "a1", "metadata": {}})
    validator = AcceptingValidator()
    result = apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"b": 3}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "direct", major=4)]),
        validator=validator,
    )
    assert result.compliance_status == ComplianceStatus.COMPLIANT
    assert validator.seen[0]["bindings"]["dc"] == [{"schemaId": "dc", "major": 4}]


def test_a_system_write_is_checked_whole_and_refused_before_anything_is_stored():
    from domain.metadata_service import MetadataValidationFailed

    repo = _FakeRepo({"asset_id": "a1", "metadata": {}, "compliance_status": "compliant"})

    class _Refusing:
        def validate(self, bindings, values, *, sent_keys=None):
            assert sent_keys is None
            return ComplianceStatus.NON_COMPLIANT, [{"field": "x", "rule": "type"}], {}

    with pytest.raises(MetadataValidationFailed) as refused:
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="dc",
            value={"x": 1},
            principal="svc",
            write_mode_resolver=BindingResolver([_governed("dc", "direct")]),
            validator=_Refusing(),
        )
    assert refused.value.errors == [{"field": "x", "rule": "type"}]
    assert repo.versions == {}
    assert repo.updated is None


def test_the_writers_read_no_pin_off_the_row():
    import inspect

    from domain import metadata_service

    for fn in (
        metadata_service.apply_metadata_patch,
        metadata_service.record_system_namespace_write,
        metadata_service._resolve_gate_cfg,
    ):
        source = inspect.getsource(fn)
        for pin in ("_binding_major", "_ensure_pinned", "_pinned_major", 'core.get("schemas"'):
            assert pin not in source, (fn.__name__, pin)


class _StampingValidator:
    """Checks nothing and reports the artifact version it 'checked' against."""

    def __init__(self, version):
        self.version = version

    def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
        from domain.schema_validator import CompiledArtifact

        artifacts = {
            ns: CompiledArtifact(
                schema_id=ns,
                major=1,
                resolved_version=self.version,
                content_hash="h",
                compiled_schema={"type": "object"},
            )
            for ns in values
            if bindings.get(ns)
        }
        return ComplianceStatus.COMPLIANT, [], artifacts


def test_a_user_write_stores_the_full_block_version_beside_the_value():
    repo = _FakeRepo({"asset_id": "a1", "metadata": {}})
    resolver = BindingResolver([_governed("dc", "direct")])
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"a": 1}},
        user_id="u1",
        write_mode_resolver=resolver,
        validator=_StampingValidator("1.0.0"),
    )
    # a minor publishes; the next write records the minor
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"a": 2}},
        user_id="u1",
        write_mode_resolver=resolver,
        validator=_StampingValidator("1.1.0"),
    )
    assert [repo.versions["dc"][n]["block_version"] for n in (1, 2)] == ["1.0.0", "1.1.0"]
    assert "block_version" not in repo.versions["dc"][2]["value"]
    assert project_version_record(repo.versions["dc"][2])["block_version"] == "1.1.0"


def test_a_system_write_stores_the_block_version():
    repo = _FakeRepo({"asset_id": "a1", "metadata": {}, "compliance_status": "compliant"})
    record_system_namespace_write(
        repo,
        tenant_id="t1",
        asset_id="a1",
        namespace="dc",
        value={"a": 1},
        principal="svc",
        write_mode_resolver=BindingResolver([_governed("dc", "direct")]),
        validator=_StampingValidator("2.3.4"),
    )
    assert repo.versions["dc"][1]["block_version"] == "2.3.4"


def test_the_metadata_read_returns_the_stamp_of_the_production_version():
    repo = _FakeRepo({"asset_id": "a1", "metadata": {}})
    apply_metadata_patch(
        repo,
        tenant_id="t1",
        asset_id="a1",
        patch={"dc": {"a": 1}},
        user_id="u1",
        write_mode_resolver=BindingResolver([_governed("dc", "direct")]),
        validator=_StampingValidator("1.4.0"),
    )
    repo._core["metadata"] = {"dc": {"a": 1}}
    read = resolve_metadata_read(repo, tenant_id="t1", asset_id="a1")
    assert read["namespaces"][0]["block_version"] == "1.4.0"


# ---------------------------------------------------------------------------
# An asset-level write refuses a per-file (representation scope) namespace
# ---------------------------------------------------------------------------


def _per_file(namespace):
    return BindingResolver([{"schema_id": namespace, "scope": "representation"}])


@pytest.mark.parametrize("namespace", ["embedded.exif", "technical.video"])
def test_a_user_patch_to_a_representation_namespace_is_refused_and_stores_nothing(namespace):
    from shared_utilities.namespace_governance import NamespaceWrongScope

    repo = _FakeRepo({"asset_id": "a1", "metadata": {}})
    with pytest.raises(NamespaceWrongScope) as refused:
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={namespace: {"make": "x"}},
            user_id="u1",
            write_mode_resolver=_per_file(namespace),
            validator=AcceptingValidator(),
        )
    assert (refused.value.status_code, refused.value.error_code) == (
        422,
        "METADATA_NAMESPACE_WRONG_SCOPE",
    )
    assert repo.versions == {} and repo.updated is None


def test_a_system_envelope_to_a_representation_namespace_is_refused_and_stores_nothing():
    from shared_utilities.namespace_governance import NamespaceWrongScope

    repo = _FakeRepo({"asset_id": "a1", "metadata": {}, "compliance_status": "compliant"})
    with pytest.raises(NamespaceWrongScope):
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            asset_id="a1",
            namespace="technical.video",
            value={"width": 1},
            principal="svc",
            write_mode_resolver=_per_file("technical.video"),
            validator=AcceptingValidator(),
        )
    assert repo.versions == {} and repo.updated is None


def test_one_per_file_namespace_refuses_the_whole_patch():
    from shared_utilities.namespace_governance import NamespaceWrongScope

    repo = _FakeRepo({"asset_id": "a1", "metadata": {}})
    with pytest.raises(NamespaceWrongScope):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            asset_id="a1",
            patch={"dc": {"a": 1}, "embedded.exif": {"make": "x"}},
            user_id="u1",
            write_mode_resolver=BindingResolver(
                [{"schema_id": "embedded.exif", "scope": "representation"}]
            ),
            validator=AcceptingValidator(),
        )
    assert repo.versions == {} and repo.updated is None

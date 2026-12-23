"""B3.5 enforcement-order + versioning-degrade tests (entity domain, no AWS).

Entity-scope mirror of the Asset pinned set. Pins metadata enforcement
(validate → editability → grants → gate order; editable=false 422; grant-less
403; dry-run requires grant + editability; scope="entity") and the namespace write mode
(versioningEnabled=false simple-write; dry-run rejected) at the domain seam.

Collection hard-deny + cross-tenant deny + the gate truth table are pinned once
at the shared-matcher/gate level (``layers/shared-utilities/tests``); the
entity path reuses ``grants_allow``/``resolve_gate_outcome`` verbatim, so a
representative collection-deny + tenant-deny assertion here proves the entity
scope is wired through the same fail-closed matcher.
"""

from __future__ import annotations

import pytest
from domain.metadata_enforcement import (
    MetadataGrantDenied,
    assert_write_grant,
    editability_errors,
)
from domain.metadata_models import ComplianceStatus
from domain.metadata_service import (
    NonVersionedDryRunRejected,
    apply_metadata_patch,
    record_system_namespace_write,
)

from shared_utilities.metadata_grants import MetadataGrant
from tests._support.activity import make_test_ctx
from tests.entities.domain.metadata_fakes import (
    AcceptingValidator,
    ArtifactValidator,
    BindingResolver,
)


class _FakeRepo:
    """Versioning-aware fake mirroring EntityRepository's metadata surface."""

    def __init__(self, entity):
        self._entity = entity
        self.updated = None
        self.versions: dict[str, dict[int, dict]] = {}
        self.aliases: dict[str, dict] = {}
        self.writes: list = []

    def get(self, tenant_id, entity_id, *, with_metadata=True):  # noqa: ARG002
        return dict(self._entity)

    def list_meta_aliases(self, tenant_id, entity_id):  # noqa: ARG002
        return [dict(a) for a in self.aliases.values()]

    def write_metadata(
        self, tenant_id, entity_id, writes, *, ctx, core_before=None, core_updates=None
    ):  # noqa: ARG002
        """Apply planned writes the way the repository's transaction does."""
        for write in writes:
            if write.record is not None:
                bucket = self.versions.setdefault(write.namespace, {})
                assert write.version not in bucket, "version taken"
                bucket[write.version] = {**write.record, "version": write.version}
            self.aliases[write.namespace] = dict(write.alias)
            self.writes.append(write)
        metadata = {
            ns: a["production_value"] for ns, a in self.aliases.items() if "production_value" in a
        }
        self.updated = {"metadata": metadata, **(core_updates or {})}
        self._entity = {**self._entity, **self.updated}
        return []

    def get_meta_alias(self, tenant_id, entity_id, namespace):  # noqa: ARG002
        return self.aliases.get(namespace)

    def get_meta_version(self, tenant_id, entity_id, namespace, n):  # noqa: ARG002
        return self.versions.get(namespace, {}).get(int(n))

    def list_meta_versions(self, tenant_id, entity_id, namespace):  # noqa: ARG002
        return [self.versions[namespace][n] for n in sorted(self.versions.get(namespace, {}))]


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
    caps = {"person-core": {"birthplace": {"editable": False}, "note": {"editable": True}}}
    errors = editability_errors(caps, {"person-core": {"birthplace": "Oslo", "note": "ok"}})
    assert errors == [
        {
            "field": "person-core.birthplace",
            "rule": "editable",
            "message": (
                "Field 'birthplace' in namespace 'person-core' is not editable (editable=false)."
            ),
        }
    ]


def test_editability_errors_empty_when_all_editable_or_uncapped():
    caps = {"person-core": {"birthplace": {"editable": True}}}
    assert editability_errors(caps, {"person-core": {"birthplace": "Oslo"}}) == []
    assert editability_errors({}, {"other": {"a": 1}}) == []


# ---------------------------------------------------------------------------
# assert_write_grant (pure) — scope="entity"
# ---------------------------------------------------------------------------


def test_assert_write_grant_denies_without_grant():
    with pytest.raises(MetadataGrantDenied):
        assert_write_grant([], "person-core", grant_tenant_id="t1", resource_tenant_id="t1")


def test_assert_write_grant_denies_cross_tenant():
    with pytest.raises(MetadataGrantDenied):
        assert_write_grant(
            _write_grant(), "person-core", grant_tenant_id="t1", resource_tenant_id="t2"
        )


def test_assert_write_grant_allows_with_matching_grant():
    assert_write_grant(
        _write_grant(["person-core"]),
        "person-core",
        grant_tenant_id="t1",
        resource_tenant_id="t1",
    )


def test_collection_scope_denied_through_shared_matcher():
    """Dormant collection-scope is hard-denied even for the entity write path."""
    with pytest.raises(MetadataGrantDenied):
        assert_write_grant(
            [MetadataGrant(actions=["write"], namespaces=["*"], scopes=["collection"])],
            "person-core",
            grant_tenant_id="t1",
            resource_tenant_id="t1",
            scope="collection",
        )


# ---------------------------------------------------------------------------
# Enforcement order in apply_metadata_patch
# ---------------------------------------------------------------------------


def _entity(schemas=None):
    return {"entity_id": "e1", "schemas": schemas or [], "metadata": {}}


def test_editable_false_returns_422_nothing_persists():
    repo = _FakeRepo(_entity([{"schema_id": "person-core", "major": 1}]))
    result = apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {"locked": "v"}},
        user_id="u1",
        validator=ArtifactValidator({"person-core": {"locked": {"editable": False}}}),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
    )
    assert not result.ok
    assert result.validation_errors[0]["rule"] == "editable"
    assert repo.updated is None  # nothing persisted


def test_missing_write_grant_raises_403():
    repo = _FakeRepo(_entity())
    with pytest.raises(MetadataGrantDenied):
        apply_metadata_patch(
            repo,
            ctx=make_test_ctx(),
            tenant_id="t1",
            entity_id="e1",
            patch={"person-core": {"birthplace": "Oslo"}},
            user_id="u1",
            validator=_NoopValidator(),
            write_mode_resolver=_DirectResolver(),
            grants=[],  # deny-by-default
        )
    assert repo.updated is None


def test_grants_precede_validation():
    """A caller without the grant is refused before the value is checked."""
    repo = _FakeRepo(_entity())
    calls = []

    class _FailValidator:
        def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
            calls.append(values)
            return (
                ComplianceStatus.NON_COMPLIANT,
                [{"field": "person-core.age", "rule": "type", "message": "bad"}],
                {},
            )

    with pytest.raises(MetadataGrantDenied):
        apply_metadata_patch(
            repo,
            ctx=make_test_ctx(),
            tenant_id="t1",
            entity_id="e1",
            patch={"person-core": {"age": "notanumber"}},
            user_id="u1",
            validator=_FailValidator(),
            write_mode_resolver=_DirectResolver(),
            grants=[],
        )
    assert calls == []


def test_validation_precedes_editability():
    repo = _FakeRepo(_entity())

    class _FailValidator:
        def validate(self, bindings, values, *, sent_keys=None):  # noqa: ARG002
            return (
                ComplianceStatus.NON_COMPLIANT,
                [{"field": "person-core.age", "rule": "type", "message": "bad"}],
                {},
            )

    result = apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {"age": "notanumber"}},
        user_id="u1",
        validator=_FailValidator(),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
    )
    assert not result.ok
    assert result.validation_errors[0]["rule"] == "type"


def test_successful_patch_advances_production_and_mirror():
    repo = _FakeRepo(_entity())
    result = apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {"birthplace": "Oslo"}},
        user_id="u1",
        validator=_NoopValidator(),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
    )
    assert result.ok
    assert result.updated_namespaces == ["person-core"]
    assert repo.updated["metadata"]["person-core"] == {"birthplace": "Oslo"}
    assert repo.versions["person-core"][1]["value"] == {"birthplace": "Oslo"}


# ---------------------------------------------------------------------------
# VersioningEnabled=false semantics
# ---------------------------------------------------------------------------


def test_versioning_disabled_user_patch_simple_write_no_version():
    repo = _FakeRepo(_entity())
    result = apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {"birthplace": "Oslo"}},
        user_id="u1",
        validator=_NoopValidator(),
        write_mode_resolver=_DirectResolver(versioning_enabled=False),
        grants=_write_grant(),
    )
    assert result.ok
    # The value advanced, but NO MetaVersion: it lives on the alias row only.
    assert repo.updated["metadata"]["person-core"] == {"birthplace": "Oslo"}
    assert repo.versions == {}
    assert repo.aliases["person-core"]["versioned"] is False
    assert "production" not in repo.aliases["person-core"]
    # Reported as production-advanced + non-versioned (drives versioned:false event).
    assert result.updated_namespaces == ["person-core"]
    assert result.non_versioned_namespaces == ["person-core"]
    assert result.results[0]["versioned"] is False


def test_versioning_disabled_system_dry_run_rejected():
    """A forced-candidate (test/draft) write has no candidate slot → reject."""
    repo = _FakeRepo(
        {"entity_id": "e1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    with pytest.raises(NonVersionedDryRunRejected):
        record_system_namespace_write(
            repo,
            ctx=make_test_ctx(),
            tenant_id="t1",
            entity_id="e1",
            namespace="person-core",
            value={"birthplace": "Oslo"},
            principal="run-1",
            write_mode_resolver=_DirectResolver(versioning_enabled=False),
            validator=AcceptingValidator(),
            force_candidate=True,
        )
    assert repo.versions == {}


def test_versioning_disabled_system_write_simple():
    repo = _FakeRepo(
        {"entity_id": "e1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    outcome = record_system_namespace_write(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        namespace="person-core",
        value={"birthplace": "Oslo"},
        principal="run-1",
        write_mode_resolver=_DirectResolver(versioning_enabled=False),
        validator=AcceptingValidator(),
        force_candidate=False,
    )
    assert outcome["versioned"] is False
    assert outcome["version"] is None
    assert outcome["state"] == "production"
    assert repo._entity["metadata"]["person-core"] == {"birthplace": "Oslo"}
    assert repo.versions == {}


def _minted_repo() -> _FakeRepo:
    """The minted interview as the repository holds it: one alias per flat key (the
    entity row's metadata is read from the aliases' production values)."""
    entity = _minted_live_interview()
    repo = _FakeRepo(entity)
    repo.aliases = {
        key: {"namespace": key, "production_value": value}
        for key, value in entity["metadata"].items()
    }
    return repo


def _minted_live_interview():
    return {
        "entity_id": "e1",
        "entity_type_id": "interview",
        "schemas": [],
        "compliance_status": "compliant",
        "metadata": {
            "analysisStatus": "live",
            "description": "Questioning of the guest begins",
            "startTime": "00:01:29.427",
            "hourAssetId": "h1",
        },
    }


@pytest.mark.parametrize("versioning", [True, False])
def test_own_type_namespace_write_refreshes_the_flat_minted_keys(versioning):
    """A live interview minted flat and closed through its own namespace reads final
    at both levels (a test deployment: the flat copy stayed live with its first description)."""
    repo = _minted_repo()
    final = {
        "analysisStatus": "final",
        "closedReason": "complete",
        "description": "Interview with Bill Dudley on Treasury debt",
        "startTime": "00:01:29.427",
        "endTime": "00:06:40.652",
    }
    outcome = record_system_namespace_write(
        repo,
        tenant_id="t1",
        entity_id="e1",
        namespace="entity.interview",
        value=final,
        principal="run-1",
        ctx=make_test_ctx(),
        write_mode_resolver=_DirectResolver(versioning_enabled=versioning),
        validator=AcceptingValidator(),
        force_candidate=False,
    )
    metadata = repo._entity["metadata"]
    assert outcome["state"] == "production"
    assert metadata["entity.interview"] == final
    assert metadata["analysisStatus"] == "final"
    assert metadata["description"] == "Interview with Bill Dudley on Treasury debt"
    # Only keys already flat are refreshed; nothing new appears at the top level.
    assert "closedReason" not in metadata
    assert "endTime" not in metadata
    assert metadata["hourAssetId"] == "h1"


def test_another_namespace_never_overwrites_the_flat_keys():
    repo = _minted_repo()
    record_system_namespace_write(
        repo,
        tenant_id="t1",
        entity_id="e1",
        namespace="editorial.summary",
        value={"description": "something else", "analysisStatus": "final"},
        principal="run-1",
        ctx=make_test_ctx(),
        write_mode_resolver=_DirectResolver(),
        validator=AcceptingValidator(),
        force_candidate=False,
    )
    metadata = repo._entity["metadata"]
    assert metadata["analysisStatus"] == "live"
    assert metadata["description"] == "Questioning of the guest begins"


def test_a_held_candidate_write_leaves_the_flat_keys():
    repo = _minted_repo()
    record_system_namespace_write(
        repo,
        tenant_id="t1",
        entity_id="e1",
        namespace="entity.interview",
        value={"analysisStatus": "final", "description": "candidate"},
        principal="run-1",
        ctx=make_test_ctx(),
        write_mode_resolver=_DirectResolver(),
        validator=AcceptingValidator(),
        force_candidate=True,
    )
    assert repo._entity["metadata"]["analysisStatus"] == "live"


# ---------------------------------------------------------------------------
# clear_fields — explicit removals
# ---------------------------------------------------------------------------


def test_clear_fields_removes_in_the_same_version_as_the_sets():
    """The compiled schema admits no JSON null, so a clear travels as a removal and
    lands in the SAME version as the sets — one fact, not two."""
    entity = _entity()
    entity["metadata"] = {"person-core": {"birthplace": "Oslo", "note": "x", "keep": "y"}}
    repo = _FakeRepo(entity)
    result = apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {"birthplace": "Bergen"}},
        user_id="u1",
        validator=_NoopValidator(),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
        clear_fields={"person-core": {"note", "never-there"}},
    )
    assert result.ok
    stored = repo.updated["metadata"]["person-core"]
    assert stored == {"birthplace": "Bergen", "keep": "y"}
    # No lazy migration of a flat value any more: the first write is version 1.
    assert repo.versions["person-core"][1]["value"] == {"birthplace": "Bergen", "keep": "y"}


def test_clear_fields_alone_is_a_write_with_an_empty_set_map():
    entity = _entity()
    entity["metadata"] = {"person-core": {"birthplace": "Oslo"}}
    repo = _FakeRepo(entity)
    result = apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {}},
        user_id="u1",
        validator=_NoopValidator(),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
        clear_fields={"person-core": {"birthplace"}},
    )
    assert result.ok
    assert repo.updated["metadata"]["person-core"] == {}


def test_clearing_a_locked_field_is_held_to_the_editability_floor():
    """A removal is a write. ``editable=false`` refuses it exactly like a set."""
    repo = _FakeRepo(_entity([{"schema_id": "person-core", "major": 1}]))
    result = apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {}},
        user_id="u1",
        validator=ArtifactValidator({"person-core": {"locked": {"editable": False}}}),
        write_mode_resolver=_DirectResolver(),
        grants=_write_grant(),
        clear_fields={"person-core": {"locked"}},
    )
    assert not result.ok
    assert result.validation_errors[0]["rule"] == "editable"
    assert repo.updated is None


def test_system_write_records_execution_and_prompt_attribution():
    """The entity plane records what the asset plane always did: the producing
    execution (a reader's pipeline name + canvas link) and the prompt/model."""
    repo = _FakeRepo(
        {"entity_id": "e1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    record_system_namespace_write(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        namespace="person-core",
        value={"birthplace": "Oslo"},
        principal="run-1",
        run_id="run-1",
        write_mode_resolver=_DirectResolver(),
        validator=AcceptingValidator(),
        execution_id="exec-1",
        provenance={
            "origin": "pipeline",
            "actor": {"kind": "pipeline", "id": "pipe-1"},
            "contributions": [
                {
                    "role": "bio",
                    "invocationId": "inv-1",
                    "assurance": "asserted",
                    "model": {
                        "kind": "model",
                        "id": "claude",
                        "coordinate": "bedrock/claude",
                        "nameAtWrite": "Claude",
                    },
                    "prompt": {"kind": "prompt", "id": "bio", "version": 2, "nameAtWrite": "Bio"},
                }
            ],
            "derivedFrom": [],
            "writtenAt": "t",
        },
    )
    [record] = repo.versions["person-core"].values()
    assert record["created_by_run_id"] == "run-1"
    assert record["execution_id"] == "exec-1"
    assert record["provenance"]["contributions"][0]["prompt"]["id"] == "bio"
    assert "generated_by" not in record and "model_id" not in record


def test_system_write_without_attribution_stores_none():
    repo = _FakeRepo(
        {"entity_id": "e1", "schemas": [], "metadata": {}, "compliance_status": "compliant"}
    )
    record_system_namespace_write(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        namespace="person-core",
        value={"birthplace": "Oslo"},
        principal="run-1",
        run_id="run-1",
        write_mode_resolver=_DirectResolver(),
        validator=AcceptingValidator(),
    )
    [record] = repo.versions["person-core"].values()
    assert "execution_id" not in record
    assert "generated_by" not in record


# ---------------------------------------------------------------------------
# The namespace rule on the domain write functions
# ---------------------------------------------------------------------------


class _RuleRepo:
    """Records every write so a refusal can be shown to have stored nothing."""

    def __init__(self):
        self.writes = []
        self.entity = {"entity_id": "e1", "schemas": [], "metadata": {}}

    def get(self, tenant_id, entity_id, **_):  # noqa: ARG002
        return dict(self.entity)

    def get_meta_alias(self, *_a, **_k):
        return None

    def list_meta_aliases(self, *_a, **_k):
        return []

    def list_meta_versions(self, *_a, **_k):
        return []

    def write_metadata(self, *args, **kwargs):  # noqa: ARG002
        self.writes.append((args, kwargs))
        return []


def _rule_refusals():
    from shared_utilities.namespace_governance import NamespaceNotGoverned, NamespaceNoUsableMajor
    from shared_utilities.schema_client import SchemaUnavailableError
    from tests.entities.domain.metadata_fakes import no_block, no_usable_major, unavailable

    return [
        (no_block, NamespaceNotGoverned, 422, "METADATA_NAMESPACE_NOT_GOVERNED"),
        (no_usable_major, NamespaceNoUsableMajor, 422, "METADATA_NAMESPACE_NO_USABLE_MAJOR"),
        (unavailable, SchemaUnavailableError, 503, "SCHEMA_UNAVAILABLE"),
    ]


@pytest.mark.parametrize("case", range(3))
def test_a_user_patch_is_refused_and_nothing_is_stored(case):
    from domain.metadata_service import apply_metadata_patch

    make, exc_type, status, code = _rule_refusals()[case]
    repo = _RuleRepo()
    with pytest.raises(exc_type) as raised:
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            entity_id="e1",
            patch={"person-core": {"k": "v"}, "other": {"a": 1}},
            user_id="u1",
            write_mode_resolver=make(only={"other"}),
            validator=AcceptingValidator(),
            ctx=None,
        )
    assert (raised.value.status_code, raised.value.error_code) == (status, code)
    assert repo.writes == []


@pytest.mark.parametrize("case", range(3))
def test_a_system_write_is_refused_and_nothing_is_stored(case):
    from domain.metadata_service import record_system_namespace_write

    make, exc_type, status, code = _rule_refusals()[case]
    repo = _RuleRepo()
    with pytest.raises(exc_type) as raised:
        record_system_namespace_write(
            repo,
            tenant_id="t1",
            entity_id="e1",
            namespace="person-core",
            value={"k": "v"},
            principal="u1",
            ctx=None,
            write_mode_resolver=make(),
            validator=AcceptingValidator(),
        )
    assert (raised.value.status_code, raised.value.error_code) == (status, code)
    assert repo.writes == []


def test_an_unexpected_resolver_exception_is_a_503_not_a_candidate_write():
    from domain.metadata_service import apply_metadata_patch

    from shared_utilities.schema_client import SchemaUnavailableError

    class _Exploding:
        def resolve(self, applied_schemas, namespace):  # noqa: ARG002
            raise RuntimeError("boom")

    repo = _RuleRepo()
    with pytest.raises(SchemaUnavailableError):
        apply_metadata_patch(
            repo,
            tenant_id="t1",
            entity_id="e1",
            patch={"person-core": {"k": "v"}},
            user_id="u1",
            write_mode_resolver=_Exploding(),
            validator=AcceptingValidator(),
            ctx=None,
        )
    assert repo.writes == []


def test_the_write_functions_have_no_default_resolver():
    import inspect

    import domain.metadata_service as service

    for fn in (service.apply_metadata_patch, service.record_system_namespace_write):
        assert (
            inspect.signature(fn).parameters["write_mode_resolver"].default
            is inspect.Parameter.empty
        )
    assert not hasattr(service, "SchemaBindingWriteModeResolver")
    assert not hasattr(service, "_DEFAULT_WRITE_MODE_RESOLVER")


# ---------------------------------------------------------------------------
# The value checked is the value stored; the version stamp; no pins
# ---------------------------------------------------------------------------


def _governed_resolver(major=1):
    return BindingResolver([{"schema_id": "person-core", "major": major}])


def test_a_patch_is_checked_as_merged_into_the_stored_value_and_clears_are_applied():
    repo = _FakeRepo({"entity_id": "e1", "metadata": {"person-core": {"a": 1, "b": 2, "c": 3}}})
    validator = AcceptingValidator()
    apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {"b": 5}},
        clear_fields={"person-core": {"c"}},
        user_id="u1",
        validator=validator,
        write_mode_resolver=_governed_resolver(3),
    )
    [seen] = validator.seen
    assert seen["values"] == {"person-core": {"a": 1, "b": 5}}
    assert seen["sent_keys"] == {"person-core": frozenset({"b", "c"})}
    assert seen["bindings"] == {"person-core": [{"schemaId": "person-core", "major": 3}]}


def test_each_write_records_the_full_block_version_beside_the_value():
    repo = _FakeRepo({"entity_id": "e1", "metadata": {}})
    for version, birthplace in (("1.0.0", "Oslo"), ("1.1.0", "Bergen")):
        apply_metadata_patch(
            repo,
            ctx=make_test_ctx(),
            tenant_id="t1",
            entity_id="e1",
            patch={"person-core": {"birthplace": birthplace}},
            user_id="u1",
            validator=ArtifactValidator({"person-core": {}}, version=version),
            write_mode_resolver=_governed_resolver(),
        )
    versions = repo.versions["person-core"]
    assert [versions[n]["block_version"] for n in (1, 2)] == ["1.0.0", "1.1.0"]
    assert "block_version" not in versions[2]["value"]


def test_a_system_write_is_checked_whole_and_stamped():
    from domain.metadata_service import MetadataValidationFailed, record_system_namespace_write

    repo = _FakeRepo({"entity_id": "e1", "metadata": {}})
    record_system_namespace_write(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        namespace="person-core",
        value={"birthplace": "Oslo"},
        principal="svc",
        validator=ArtifactValidator({"person-core": {}}, version="2.0.1"),
        write_mode_resolver=_governed_resolver(),
    )
    assert repo.versions["person-core"][1]["block_version"] == "2.0.1"

    class _Refusing:
        def validate(self, bindings, values, *, sent_keys=None):
            assert sent_keys is None
            return ComplianceStatus.NON_COMPLIANT, [{"field": "x", "rule": "type"}], {}

    with pytest.raises(MetadataValidationFailed):
        record_system_namespace_write(
            repo,
            ctx=make_test_ctx(),
            tenant_id="t1",
            entity_id="e1",
            namespace="person-core",
            value={"x": 1},
            principal="svc",
            validator=_Refusing(),
            write_mode_resolver=_governed_resolver(),
        )
    assert sorted(repo.versions["person-core"]) == [1]


def test_the_writers_read_no_pin_off_the_row():
    import inspect

    from domain import metadata_service

    for fn in (
        metadata_service.apply_metadata_patch,
        metadata_service.record_system_namespace_write,
        metadata_service._resolve_gate_cfg,
    ):
        source = inspect.getsource(fn)
        for pin in ("_binding_major", "_ensure_pinned", "_pinned_major", 'entity.get("schemas"'):
            assert pin not in source, (fn.__name__, pin)


def test_an_entity_write_to_a_namespace_that_is_not_entity_scope_is_refused():
    from shared_utilities.namespace_governance import NamespaceWrongScope

    repo = _FakeRepo({"entity_id": "e1", "metadata": {}})
    with pytest.raises(NamespaceWrongScope) as refused:
        apply_metadata_patch(
            repo,
            ctx=make_test_ctx(),
            tenant_id="t1",
            entity_id="e1",
            patch={"descriptive.base": {"description": "x"}},
            user_id="u1",
            validator=AcceptingValidator(),
            write_mode_resolver=BindingResolver(
                [{"schema_id": "descriptive.base", "scope": "asset"}]
            ),
        )
    assert refused.value.error_code == "METADATA_NAMESPACE_WRONG_SCOPE"
    assert repo.versions == {} and repo.updated is None


def test_an_entity_write_to_an_entity_scope_namespace_is_accepted():
    repo = _FakeRepo({"entity_id": "e1", "metadata": {}})
    result = apply_metadata_patch(
        repo,
        ctx=make_test_ctx(),
        tenant_id="t1",
        entity_id="e1",
        patch={"person-core": {"birthplace": "Oslo"}},
        user_id="u1",
        validator=AcceptingValidator(),
        write_mode_resolver=BindingResolver([{"schema_id": "person-core", "scope": "entity"}]),
    )
    assert result.ok

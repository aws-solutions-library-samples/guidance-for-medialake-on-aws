"""Route tests — versioned entity metadata writes (E1 shape).

The write is ``PATCH /entities/{id}/metadata`` with the namespace in the BODY
(one route, parity with the Assets scope owner). Covers: 200 with
``{metaVersion, alias}``, envelope validation (400), 404 on unknown entity,
the trust boundary (unverified/test runs forced candidate), the entity-row
mirror on production, scope-owner event emission, and the versions listing.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest

from tests._support.activity import forward_committed


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")


class _DirectResolver:
    """Namespace-config resolver stub → direct (governed, versioned) for tests.

    The real resolver (NamespaceConfigWriteModeResolver) fails closed to
    candidate without a Schema endpoint; these system-envelope tests predate
    namespace write modes and assert the direct-write behavior, so they inject a direct resolver.
    """

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {"write_mode": "direct", "versioning_enabled": True}


@pytest.fixture(autouse=True)
def _direct_resolver(monkeypatch):
    monkeypatch.setattr("routes.versioned_metadata._write_mode_resolver", _DirectResolver())
    # Default grant wiring: a wildcard write grant so the legacy system-write
    # tests (which include an unverified/manual run) clear the
    # manual-write grant gate. The grant gate itself is exercised by the
    # dedicated tests below.
    from shared_utilities.metadata_grants import MetadataGrant

    monkeypatch.setattr(
        "routes.versioned_metadata.resolve_effective_grants",
        lambda ctx, **_: [MetadataGrant(actions=["write"], namespaces=["*"])],
    )


def _event(method, path, body=None, path_params=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _ctx(principal_type: str = "user"):
    return MagicMock(
        tenant_id="t1",
        user_id="u1",
        correlation_id="req-1",
        is_admin=True,
        principal_type=principal_type,
    )


class _InMemoryRepo:
    """Versioning-aware fake mirroring EntityRepository's metadata surface."""

    def __init__(self):
        self.versions = {}
        self.aliases = {}
        self.entity = {"entity_id": "e1", "metadata": {}}
        self.updated = None

    def get(self, tenant_id, entity_id, *, with_metadata=True):  # noqa: ARG002
        return dict(self.entity)

    def get_meta_alias(self, tenant_id, resource_id, namespace):
        return self.aliases.get((tenant_id, resource_id, namespace))

    def list_meta_aliases(self, tenant_id, resource_id):
        return [a for (t, r, _n), a in self.aliases.items() if (t, r) == (tenant_id, resource_id)]

    def write_metadata(
        self, tenant_id, resource_id, writes, *, ctx, core_before=None, core_updates=None
    ):  # noqa: ARG002
        """Apply the planned writes the way the repository's transaction does."""
        forward_committed("routes.versioned_metadata", writes)
        for write in writes:
            if write.record is not None:
                key = (tenant_id, resource_id, write.namespace, write.version)
                assert key not in self.versions, "version taken"
                self.versions[key] = {
                    **write.record,
                    "version": write.version,
                    "meta_version": write.version,
                }
            self.aliases[(tenant_id, resource_id, write.namespace)] = dict(write.alias)
        metadata = {
            n: a["production_value"]
            for (t, r, n), a in self.aliases.items()
            if (t, r) == (tenant_id, resource_id) and "production_value" in a
        }
        self.updated = {"metadata": metadata, **(core_updates or {})}
        self.entity = {**self.entity, **self.updated}
        return []

    def list_meta_versions(self, tenant_id, resource_id, namespace):
        return [
            rec
            for (t, r, n, _v), rec in sorted(self.versions.items())
            if (t, r, n) == (tenant_id, resource_id, namespace)
        ]


def _verification(*, verified=True, is_test=False, is_draft=False):
    from infra.execution_verifier import ExecutionVerification

    return ExecutionVerification(
        verified=verified,
        is_test=is_test,
        is_draft=is_draft,
        execution_id="exec-1",
        writer_run={
            "executionId": "exec-1",
            "pipeline": {"kind": "pipeline", "id": "pipe-1", "nameAtWrite": "People"},
            "node": {
                "kind": "node",
                "id": "update-entity-metadata",
                "nameAtWrite": "update-entity-metadata",
            },
        }
        if verified
        else None,
    )


def _write_event(body=None):
    return _event(
        "PATCH",
        "/entities/e1/metadata",
        body=body
        or {
            "namespace": "person-core",
            "value": {"birthplace": "Oslo"},
            "createdByRunId": "nr-1",
        },
        path_params={"entity_id": "e1"},
    )


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_write_returns_meta_version_and_alias(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()

    resp = handler(_write_event(), lambda_context)

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["metaVersion"] == 1
    assert data["alias"] == "production"
    assert data["provenanceVerified"] is True
    # Mirror invariant: the entity row's metadata follows production.
    assert repo.updated == {"metadata": {"person-core": {"birthplace": "Oslo"}}}
    detail_types = [c.args[0].detail_type for c in mock_publish.call_args_list]
    assert "EntityMetadataUpdated" in detail_types
    assert "MetadataAliasUpdated" in detail_types


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_test_run_forced_candidate(mock_ctx, repo, mock_verifier, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification(is_test=True)

    resp = handler(_write_event(), lambda_context)

    data = json.loads(resp["body"])["data"]
    assert data["alias"] == "candidate"
    assert data["gateReason"] == "forced_candidate:unverified_or_test_run"
    # Candidate-held: no production pointer and no production value.
    assert repo.updated["metadata"] == {}
    alias = repo.aliases[("t1", "e1", "person-core")]
    assert "production" not in alias and "production_value" not in alias


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_unverified_run_forced_candidate(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification(verified=False)

    resp = handler(_write_event(), lambda_context)

    data = json.loads(resp["body"])["data"]
    assert data["alias"] == "candidate"
    assert data["provenanceVerified"] is False


# ---------------------------------------------------------------------------
# Manual/legacy system-envelope grant gate (Finding A parity)
# ---------------------------------------------------------------------------


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_manual_envelope_without_grant_403_nothing_persists(
    mock_ctx, repo, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    """A manual envelope (no run) needs the caller's write grant on the entity path."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr("routes.versioned_metadata.resolve_effective_grants", lambda ctx, **_: [])

    resp = handler(
        _write_event({"namespace": "person-core", "value": {"birthplace": "Oslo"}}),
        lambda_context,
    )
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["error"]["code"] == "FORBIDDEN"
    assert repo.versions == {}  # nothing persists
    mock_publish.assert_not_called()


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_manual_envelope_with_caller_write_grant_succeeds(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    """A manual envelope succeeds when the caller holds the namespace write grant.

    The autouse fixture injects a wildcard write grant, and no ``createdByRunId``
    is supplied → the verifier is never consulted for a manual write.
    """
    from api.handler import handler

    mock_ctx.return_value = _ctx()

    resp = handler(
        _write_event({"namespace": "person-core", "value": {"birthplace": "Oslo"}}),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["metaVersion"] == 1
    mock_verifier.verify.assert_not_called()


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_verified_run_succeeds_without_caller_grant(
    mock_ctx, repo, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    """A verified producing run writes via pipeline authority — no caller grant —
    when the caller IS the pipeline (the node's IAM-signed service call)."""
    from api.handler import handler

    mock_ctx.return_value = _ctx(principal_type="service")
    mock_verifier.verify.return_value = _verification()
    # grants=[] — the caller has NO write grant; the verified run carries it.
    monkeypatch.setattr("routes.versioned_metadata.resolve_effective_grants", lambda ctx, **_: [])

    resp = handler(_write_event(), lambda_context)

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["metaVersion"] == 1
    assert data["provenanceVerified"] is True


@pytest.mark.parametrize("principal_type", ["user", "api_key"])
@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_a_replayed_production_run_id_does_not_mint_authority_for_a_user(
    mock_ctx, repo, mock_verifier, mock_publish, monkeypatch, lambda_context, principal_type
):
    """Any tenant user can read a historical production node_run_id off the
    executions API. Presenting it must NOT bypass the caller's namespace grant —
    only the pipeline's own service principal gets run-backed authority."""
    from api.handler import handler

    mock_ctx.return_value = _ctx(principal_type=principal_type)
    mock_verifier.verify.return_value = _verification()  # verified, production-eligible
    monkeypatch.setattr("routes.versioned_metadata.resolve_effective_grants", lambda ctx, **_: [])

    resp = handler(_write_event(), lambda_context)

    assert resp["statusCode"] == 403, resp["body"]
    assert "grant" in json.loads(resp["body"])["error"]["message"].lower()
    assert repo.versions == {}
    mock_publish.assert_not_called()


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository")
@patch("routes.versioned_metadata.get_current_context")
def test_unknown_entity_404(mock_ctx, mock_repo, mock_verifier, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()
    mock_repo.get.return_value = None

    resp = handler(_write_event(), lambda_context)
    assert resp["statusCode"] == 404


class _AlwaysMovedRepo(_InMemoryRepo):
    """A namespace another writer moves before every commit."""

    def write_metadata(self, *_args, **_kwargs):
        from domain.write_errors import ConditionFailed

        raise ConditionFailed("version:person-core")


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_AlwaysMovedRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_a_write_that_keeps_losing_the_race_is_409_not_502(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    """Exhausted version-allocation retries answer a typed 409 the caller can retry,
    not an unhandled ``ConditionFailed`` the API gateway reports as 502."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()

    resp = handler(_write_event(), lambda_context)

    assert resp["statusCode"] == 409
    error = json.loads(resp["body"])["error"]
    assert error["code"] == "VERSION_CONFLICT"


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_non_object_body_400(mock_ctx, repo, mock_verifier, mock_publish, lambda_context):
    """A non-object body is rejected — one write route, two dict-shaped forms."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()

    # A JSON array is neither a system envelope nor a schema-scoped user patch.
    resp = handler(
        _event(
            "PATCH",
            "/entities/e1/metadata",
            body=["not", "an", "object"],
            path_params={"entity_id": "e1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 400
    mock_publish.assert_not_called()


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_versions_listing(mock_ctx, repo, mock_verifier, mock_publish, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()

    handler(_write_event(), lambda_context)
    handler(_write_event(), lambda_context)

    resp = handler(
        _event(
            "GET",
            "/entities/e1/metadata/person-core/versions",
            path_params={"entity_id": "e1", "namespace": "person-core"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["latestVersion"] == 2
    assert data["aliases"]["production"] == 2
    assert len(data["versions"]) == 2


# ---------------------------------------------------------------------------
# Prompt/model attribution (lineage) — recorded for runs, refused for people
# ---------------------------------------------------------------------------

_GENERATED_BY = {"promptId": "bio", "promptVersion": 2, "modelId": "claude", "invocationId": "i-1"}


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_run_write_records_execution_and_attribution(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    """The execution the verifier resolves is stored (it used to be discarded),
    and the prompt block rides the version and the written event."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()
    body = {
        "namespace": "person-core",
        "value": {"birthplace": "Oslo"},
        "createdByRunId": "nr-1",
        "generatedBy": _GENERATED_BY,
    }
    resp = handler(_write_event(body), lambda_context)

    assert resp["statusCode"] == 200
    [record] = repo.versions.values()
    assert record["execution_id"] == "exec-1"
    stamp = record["provenance"]
    assert "generated_by" not in record
    # Legacy single block → one identities-only contribution (the 2.x writer path).
    [c] = stamp["contributions"]
    assert c["prompt"]["id"] == "bio" and c["prompt"]["version"] == 2
    assert c["model"]["id"] == "claude"
    written = next(
        c.args[0]
        for c in mock_publish.call_args_list
        if c.args[0].detail_type == "EntityMetadataUpdated"
    )
    assert written.execution_id == "exec-1"
    assert written.provenance == stamp
    assert (
        stamp["origin"] == "pipeline" and stamp["writerRun"]["pipeline"]["nameAtWrite"] == "People"
    )


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_run_write_records_the_contribution_list(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()
    contribution = {
        "role": "bio",
        "invocationId": "inv-1",
        "model": {
            "kind": "model",
            "id": "mdl",
            "coordinate": "bedrock/claude",
            "nameAtWrite": "Claude",
        },
        "prompt": {"kind": "prompt", "id": "01M3BIO", "version": 2, "nameAtWrite": "Biography"},
    }
    body = {
        "namespace": "person-core",
        "value": {"birthplace": "Oslo"},
        "createdByRunId": "nr-1",
        "contributions": [contribution, {"junk": 1}],
        "generatedBy": _GENERATED_BY,
    }
    resp = handler(_write_event(body), lambda_context)
    assert resp["statusCode"] == 200
    [record] = repo.versions.values()
    [c] = record["provenance"]["contributions"]
    assert c["invocationId"] == "inv-1" and c["prompt"]["nameAtWrite"] == "Biography"


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_manual_write_cannot_claim_a_prompt(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    """No run → a person or API key wrote it; a body-supplied prompt block would
    be self-attribution and is ignored."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    body = {
        "namespace": "person-core",
        "value": {"birthplace": "Oslo"},
        "generatedBy": _GENERATED_BY,
    }
    resp = handler(_write_event(body), lambda_context)

    assert resp["statusCode"] == 200
    [record] = repo.versions.values()
    assert "generated_by" not in record
    assert "model_id" not in record


# ---------------------------------------------------------------------------
# The namespace rule: 422 no block / no usable major, 503 unavailable, nothing stored
# ---------------------------------------------------------------------------


def _refusals():
    from tests.entities.domain.metadata_fakes import no_block, no_usable_major, unavailable

    return [
        pytest.param(no_block, 422, "METADATA_NAMESPACE_NOT_GOVERNED", id="no-block"),
        pytest.param(no_usable_major, 422, "METADATA_NAMESPACE_NO_USABLE_MAJOR", id="no-major"),
        pytest.param(unavailable, 503, "SCHEMA_UNAVAILABLE", id="unavailable"),
    ]


@pytest.mark.parametrize(("make", "status", "code"), _refusals())
@pytest.mark.parametrize("form", ["envelope", "user-patch"])
@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata._repository", new_callable=_InMemoryRepo)
@patch("routes.versioned_metadata.get_current_context")
def test_a_namespace_refusal_stores_nothing(
    mock_ctx,
    repo,
    mock_verifier,
    mock_publish,
    lambda_context,
    monkeypatch,
    form,
    make,
    status,
    code,
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()
    monkeypatch.setattr("routes.versioned_metadata._write_mode_resolver", make())
    body = None if form == "envelope" else {"person-core": {"birthplace": "Oslo"}}

    resp = handler(_write_event(body), lambda_context)

    assert resp["statusCode"] == status
    error = json.loads(resp["body"])["error"]
    assert error["code"] == code
    if status == 422:
        assert error["field"] == "person-core"
    assert repo.versions == {}
    assert repo.aliases == {}
    assert repo.updated is None
    mock_publish.assert_not_called()

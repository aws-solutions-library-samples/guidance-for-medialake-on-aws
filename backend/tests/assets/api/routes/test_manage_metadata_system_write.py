"""PATCH /assets/{id}/metadata — the system-write envelope branch (E1 shape).

The ONE metadata write route dispatches on body form: a schema-scoped user
patch, or the sanctioned node envelope ``{namespace, value, createdByRunId,
…}`` routed to ``record_system_namespace_write`` with the system-write trust
boundary (unverified/test/draft runs forced candidate). Covers: 200 with
``{metaVersion, alias}``, the trust boundary, the mirror invariant,
contract-shaped event emission, and that user patches still take the
schema-scoped path.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _ctx():
    return MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True)


def _patch_event(body: dict) -> dict:
    return {
        "httpMethod": "PATCH",
        "path": "/assets/a1/metadata",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": {"asset_id": "a1"},
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body),
        "isBase64Encoded": False,
    }


class _FakeRepo:
    """Versioning-aware fake mirroring AssetRepository's metadata surface."""

    def __init__(self):
        self.core = {
            "asset_id": "a1",
            "schemas": [],
            "metadata": {},
            "compliance_status": "compliant",
        }
        self.versions = {}
        self.aliases = {}
        self.core_updates = None

    def find_meta_core(self, tenant_id, asset_id):  # noqa: ARG002
        return self.core

    def update_meta_core(self, tenant_id, asset_id, updates, **_):  # noqa: ARG002
        self.core_updates = updates
        self.core = {**self.core, **updates}
        return self.core

    def get_meta_alias(self, tenant_id, asset_id, namespace):  # noqa: ARG002
        return self.aliases.get(namespace)

    def put_meta_version(self, tenant_id, asset_id, namespace, version, *, if_exists_ok=False):  # noqa: ARG002
        self.versions.setdefault(namespace, {})[int(version["version"])] = dict(version)

    def update_meta_alias(self, tenant_id, asset_id, namespace, updates):  # noqa: ARG002
        self.aliases[namespace] = {**self.aliases.get(namespace, {}), **updates}
        return self.aliases[namespace]


def _verification(*, verified=True, is_test=False):
    from infra.execution_verifier import ExecutionVerification

    return ExecutionVerification(
        verified=verified,
        is_test=is_test,
        is_draft=False,
        execution_id="exec-1",
        writer_run={
            "executionId": "exec-1",
            "pipeline": {"kind": "pipeline", "id": "pipe-1", "nameAtWrite": "Labels Pipeline"},
            "node": {
                "kind": "node",
                "id": "update-asset-metadata",
                "nameAtWrite": "update-asset-metadata",
            },
            "isTest": is_test,
            "isDraft": False,
        }
        if verified
        else None,
    )


class _DirectResolver:
    """Namespace-config resolver stub → direct (governed, versioned) for tests.

    The real resolver (NamespaceConfigWriteModeResolver) fails closed to
    candidate without a Schema endpoint; these legacy tests pre-date namespace write modes and
    assert the direct-write behavior, so they inject a direct resolver.
    """

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {"write_mode": "direct", "versioning_enabled": True}


@pytest.fixture(autouse=True)
def _direct_resolver(monkeypatch):
    monkeypatch.setattr("routes.manage_metadata._write_mode_resolver", _DirectResolver())
    # User-patch grants: a wildcard write grant so the enforcement order lets the
    # legacy user-patch test through (grant enforcement is exercised separately).
    from shared_utilities.metadata_grants import MetadataGrant

    monkeypatch.setattr(
        "routes.manage_metadata.resolve_effective_grants",
        lambda ctx, **_: [MetadataGrant(actions=["write"], namespaces=["*"])],
    )
    # System-envelope value validation: default validator is exercised elsewhere;
    # here the envelope namespace is unpinned so it validates as unvalidated.


class _RefusingValidator:
    """A compiled-schema validator whose block refuses every value."""

    def validate(self, bindings_by_namespace, values, *, sent_keys=None):  # noqa: ARG002
        from domain.models import ComplianceStatus

        return (
            ComplianceStatus.NON_COMPLIANT,
            [{"field": "labels", "rule": "type", "message": "labels must be text"}],
            {},
        )


_ENVELOPE = {
    "namespace": "ai-labels",
    "value": {"labels": ["boat"]},
    "createdByRunId": "nr-1",
    "confidence": 0.97,
}


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_envelope_writes_version_and_mirror(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()

    resp = handler(_patch_event(_ENVELOPE), lambda_context)

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["metaVersion"] == 1
    assert data["alias"] == "production"
    assert data["provenanceVerified"] is True
    # Mirror invariant: META#CORE.metadata follows production.
    assert repo.core["metadata"] == {"ai-labels": {"labels": ["boat"]}}
    # Run provenance stamped verbatim.
    assert repo.versions["ai-labels"][1]["created_by_run_id"] == "nr-1"
    # Contract-shaped events: written + alias_moved.
    detail_types = [c.args[0].detail_type for c in mock_publish.call_args_list]
    assert "AssetMetadataUpdated" in detail_types
    assert "MetadataAliasUpdated" in detail_types
    written = next(
        c.args[0]
        for c in mock_publish.call_args_list
        if c.args[0].detail_type == "AssetMetadataUpdated"
    )
    assert written.meta_version == 1
    assert written.created_by_run_id == "nr-1"
    assert written.scope == "asset"


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_envelope_test_run_forced_candidate(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification(is_test=True)

    resp = handler(_patch_event(_ENVELOPE), lambda_context)

    data = json.loads(resp["body"])["data"]
    assert data["alias"] == "candidate"
    assert data["gateReason"] == "forced_candidate:unverified_or_test_run"
    # Candidate-held: the mirror must NOT advance.
    assert repo.core["metadata"] == {}
    assert repo.aliases["ai-labels"].get("production") is None


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_user_patch_still_takes_schema_scoped_path(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    """A schema-scoped patch (namespace ids → objects) is NOT the envelope."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()

    resp = handler(_patch_event({"dc": {"title": "Boat"}}), lambda_context)

    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    # User-patch response shape (aggregate), not the envelope response.
    assert "results" in data
    assert "metaVersion" not in data
    # The verifier is never consulted for user patches.
    mock_verifier.verify.assert_not_called()


# ---------------------------------------------------------------------------
# Unresolved template reference as the namespace (both body forms)
#
# The route check sits ahead of the grant gates on purpose. Before it existed, a
# manual write to a '{{ref:...}}' namespace was refused with "Principal lacks the
# 'write' metadata grant for namespace '{{ref:schema.transcript.summary}}'" —
# true, and a diagnosis that sends the reader to the permissions model instead of
# to the placeholder that was never rebound.
# ---------------------------------------------------------------------------

_UNRESOLVED = "{{ref:schema.transcript.summary}}"


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_envelope_with_an_unresolved_namespace_is_422(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()

    resp = handler(
        _patch_event({**_ENVELOPE, "namespace": _UNRESOLVED}),
        lambda_context,
    )

    assert resp["statusCode"] == 422
    error = json.loads(resp["body"])["error"]
    assert error["code"] == "ASSET_VALIDATION_FAILED"
    assert error["validationErrors"][0]["rule"] == "namespace_unresolved_reference"
    assert error["validationErrors"][0]["field"] == _UNRESOLVED
    # Nothing persisted, nothing announced.
    assert repo.versions == {}
    assert repo.core["metadata"] == {}
    assert mock_publish.call_count == 0


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_user_patch_with_an_unresolved_namespace_is_422(
    mock_ctx, repo, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()

    resp = handler(_patch_event({_UNRESOLVED: {"transcriptStatus": "completed"}}), lambda_context)

    assert resp["statusCode"] == 422
    error = json.loads(resp["body"])["error"]
    assert error["validationErrors"][0]["rule"] == "namespace_unresolved_reference"
    assert repo.versions == {}
    assert repo.core["metadata"] == {}
    assert mock_publish.call_count == 0


# ---------------------------------------------------------------------------
# Prompt attribution is a claim about a RUN — a manual envelope cannot make it
# ---------------------------------------------------------------------------

_CONTRIBUTION = {
    "role": "labels",
    "invocationId": "inv-1",
    "model": {
        "kind": "model",
        "id": "mdl",
        "coordinate": "bedrock/claude",
        "nameAtWrite": "Claude",
    },
    "prompt": {"kind": "prompt", "id": "01M3LABELS", "version": 2, "nameAtWrite": "Labels"},
}
_GENERATED_BY = {
    "promptId": "labels",
    "promptVersion": 2,
    "modelId": "claude",
    "invocationId": "inv-9",
}


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_run_envelope_records_the_provenance_stamp(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    """The version carries ONE stamp: origin pipeline (verified run), the writer
    run snapshot and the contribution list; the written event carries the same."""
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()
    resp = handler(
        _patch_event({**_ENVELOPE, "contributions": [_CONTRIBUTION, {"junk": 1}]}), lambda_context
    )

    assert resp["statusCode"] == 200
    stamp = repo.versions["ai-labels"][1]["provenance"]
    assert "generated_by" not in repo.versions["ai-labels"][1]
    assert stamp["origin"] == "pipeline"
    assert [c["invocationId"] for c in stamp["contributions"]] == ["inv-1"]
    assert stamp["contributions"][0]["prompt"]["nameAtWrite"] == "Labels"
    assert stamp["writerRun"]["nodeRunId"] == _ENVELOPE["createdByRunId"]
    written = next(
        c.args[0]
        for c in mock_publish.call_args_list
        if c.args[0].detail_type == "AssetMetadataUpdated"
    )
    assert written.provenance == stamp


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_a_legacy_generated_by_block_is_one_identities_only_contribution(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()
    resp = handler(_patch_event({**_ENVELOPE, "generatedBy": _GENERATED_BY}), lambda_context)

    assert resp["statusCode"] == 200
    [c] = repo.versions["ai-labels"][1]["provenance"]["contributions"]
    assert c["invocationId"] == "inv-9"
    assert c["prompt"] == {"kind": "prompt", "id": "labels", "version": 2, "nameAtWrite": ""}
    assert c["model"]["id"] == "claude"


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_manual_envelope_cannot_claim_a_prompt(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    body = {k: v for k, v in _ENVELOPE.items() if k != "createdByRunId"}
    resp = handler(_patch_event({**body, "generatedBy": _GENERATED_BY}), lambda_context)

    assert resp["statusCode"] == 200
    stamp = repo.versions["ai-labels"][1]["provenance"]
    assert stamp["origin"] == "user" and stamp["contributions"] == []
    written = next(
        c.args[0]
        for c in mock_publish.call_args_list
        if c.args[0].detail_type == "AssetMetadataUpdated"
    )
    assert written.provenance["contributions"] == []


# ---------------------------------------------------------------------------
# A write conflict is a 409, not a 404
# ---------------------------------------------------------------------------


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_persistent_version_conflict_is_409_not_404(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context, monkeypatch
):
    """When allocation never wins (retry budget spent), the client is told to
    retry (409 CONFLICT) instead of that the asset does not exist (404)."""
    from api.handler import handler
    from domain import metadata_service
    from infra.repositories import WriteConflict

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(metadata_service, "_VERSION_ALLOC_ATTEMPTS", 2)

    def _always_collides(*_a, **_k):
        raise WriteConflict("Conflict: metadata version dc#2 already exists", colliding_version=2)

    monkeypatch.setattr(repo, "put_meta_version", _always_collides)

    resp = handler(_patch_event({"dc": {"title": "Boat"}}), lambda_context)

    assert resp["statusCode"] == 409, resp["body"]
    body = json.loads(resp["body"])
    assert body["error"]["code"] == "CONFLICT"
    mock_publish.assert_not_called()


# ---------------------------------------------------------------------------
# The namespace rule on both forms of the route: 422 / 503, nothing stored
# ---------------------------------------------------------------------------


def _refusals():
    from tests.assets.domain.metadata_fakes import no_block, no_usable_major, unavailable

    return [
        pytest.param(no_block, 422, "METADATA_NAMESPACE_NOT_GOVERNED", id="no-block"),
        pytest.param(no_usable_major, 422, "METADATA_NAMESPACE_NO_USABLE_MAJOR", id="no-major"),
        pytest.param(unavailable, 503, "SCHEMA_UNAVAILABLE", id="unavailable"),
    ]


@pytest.mark.parametrize(("make", "status", "code"), _refusals())
@pytest.mark.parametrize("form", ["envelope", "user-patch"])
@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_a_namespace_refusal_stores_and_announces_nothing(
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
    monkeypatch.setattr("routes.manage_metadata._write_mode_resolver", make())
    body = _ENVELOPE if form == "envelope" else {"ai-labels": {"labels": ["boat"]}}

    resp = handler(_patch_event(body), lambda_context)

    assert resp["statusCode"] == status
    error = json.loads(resp["body"])["error"]
    assert error["code"] == code
    if status == 422:
        assert error["details"][0]["field"] == "ai-labels"
    assert repo.versions == {}
    assert repo.aliases == {}
    assert repo.core_updates is None
    mock_publish.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_a_refused_namespace_leaves_the_other_namespaces_of_a_patch_unwritten(
    mock_ctx, repo, mock_publish, lambda_context, monkeypatch
):
    from api.handler import handler

    from tests.assets.domain.metadata_fakes import no_block

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr("routes.manage_metadata._write_mode_resolver", no_block(only={"second"}))

    resp = handler(_patch_event({"first": {"a": 1}, "second": {"b": 2}}), lambda_context)

    assert resp["statusCode"] == 422
    assert repo.versions == {} and repo.aliases == {} and repo.core_updates is None
    mock_publish.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata._repository", new_callable=_FakeRepo)
@patch("routes.manage_metadata.get_current_context")
def test_an_envelope_value_that_breaks_the_block_is_422_and_stores_nothing(
    mock_ctx, repo, mock_verifier, mock_publish, lambda_context, monkeypatch
):
    from api.handler import handler

    monkeypatch.setattr("routes.manage_metadata._validator", _RefusingValidator())
    mock_ctx.return_value = _ctx()
    mock_verifier.verify.return_value = _verification()

    resp = handler(_patch_event(_ENVELOPE), lambda_context)

    assert resp["statusCode"] == 422
    error = json.loads(resp["body"])["error"]
    assert error["code"] == "ASSET_VALIDATION_FAILED"
    assert error["validationErrors"][0]["field"] == "labels"
    assert repo.versions == {}
    assert repo.core["metadata"] == {}
    mock_publish.assert_not_called()

"""B3.4 route-level enforcement tests for PATCH/GET /assets/{id}/metadata.

Pins metadata enforcement (grant-less 403, editable=false 422, diff grant gating,
envelope value validation, undeclared-namespace rejection)
and the versioned:false event at the route boundary.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest

from shared_utilities.metadata_grants import MetadataGrant


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _ctx(principal_type="user"):
    return MagicMock(
        tenant_id="t1",
        user_id="u1",
        correlation_id="req-1",
        is_admin=True,
        principal_type=principal_type,
    )


def _event(method, path, body=None, path_params=None, query=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "t1", "sub": "u1"}},
            "requestId": "req-1",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


class _DirectResolver:
    def __init__(self, versioning_enabled=True, require_distinct=False):
        self._v = versioning_enabled
        self._d = require_distinct

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {
            "write_mode": "direct",
            "versioning_enabled": self._v,
            "require_distinct_promoter": self._d,
        }


class _FakeRepo:
    def __init__(self, core):
        self.core = core
        self.versions = {}
        self.aliases = {}

    def find_meta_core(self, tenant_id, asset_id):  # noqa: ARG002
        return self.core

    def update_meta_core(self, tenant_id, asset_id, updates, **_):  # noqa: ARG002
        self.core = {**self.core, **updates}
        return self.core

    def get_meta_alias(self, tenant_id, asset_id, namespace):  # noqa: ARG002
        return self.aliases.get(namespace)

    def put_meta_version(self, tenant_id, asset_id, namespace, version, *, if_exists_ok=False):  # noqa: ARG002
        self.versions.setdefault(namespace, {})[int(version["version"])] = dict(version)

    def update_meta_alias(self, tenant_id, asset_id, namespace, updates):  # noqa: ARG002
        self.aliases[namespace] = {**self.aliases.get(namespace, {}), **updates}
        return self.aliases[namespace]

    def get_meta_version(self, tenant_id, asset_id, namespace, n):  # noqa: ARG002
        return self.versions.get(namespace, {}).get(int(n))


class _FakeValidator:
    """The compiled-schema validator stood in: a fixed outcome and per-namespace capabilities."""

    def __init__(self, outcome=None, capabilities=None):
        from domain.models import ComplianceStatus

        self._status, self._errors = outcome or (ComplianceStatus.UNVALIDATED, [])
        self._caps = capabilities or {}
        self.calls = []

    def validate(self, bindings_by_namespace, values, *, sent_keys=None):
        from domain.schema_validator import CompiledArtifact

        self.calls.append((bindings_by_namespace, values, sent_keys))
        artifacts = {
            ns: CompiledArtifact(
                schema_id=ns,
                major=1,
                resolved_version="1.0.0",
                content_hash="h",
                compiled_schema={"type": "object", "x-medialake-capabilities": self._caps[ns]},
            )
            for ns in values
            if ns in self._caps
        }
        return self._status, self._errors, artifacts


def _wire(monkeypatch, *, grants, resolver=None, capabilities=None, validator_status=None):
    monkeypatch.setattr("routes.manage_metadata.resolve_effective_grants", lambda ctx, **_: grants)
    monkeypatch.setattr(
        "routes.manage_metadata._write_mode_resolver", resolver or _DirectResolver()
    )
    validator = _FakeValidator(validator_status, capabilities)
    monkeypatch.setattr("routes.manage_metadata._validator", validator)
    return validator


_WRITE = [MetadataGrant(actions=["write"], namespaces=["*"])]


# ---------------------------------------------------------------------------
# Grant-less 403, editable=false 422
# ---------------------------------------------------------------------------


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_user_patch_without_write_grant_403(mock_ctx, mock_publish, monkeypatch, lambda_context):
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.manage_metadata._repository",
        _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}}),
    )
    _wire(monkeypatch, grants=[], validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"dc": {"title": "x"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["error"]["code"] == "FORBIDDEN"
    mock_publish.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_user_patch_editable_false_422(mock_ctx, mock_publish, monkeypatch, lambda_context):
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.manage_metadata._repository",
        _FakeRepo({"asset_id": "a1", "schemas": [{"schema_id": "dc", "major": 1}], "metadata": {}}),
    )
    _wire(
        monkeypatch,
        grants=_WRITE,
        capabilities={"dc": {"locked": {"editable": False}}},
        validator_status=(ComplianceStatus.COMPLIANT, []),
    )

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"dc": {"locked": "v"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 422
    err = json.loads(resp["body"])["error"]
    assert err["code"] == "ASSET_VALIDATION_FAILED"
    assert err["validationErrors"][0]["rule"] == "editable"
    mock_publish.assert_not_called()


# ---------------------------------------------------------------------------
# Versioned:false event
# ---------------------------------------------------------------------------


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_user_patch_non_versioned_emits_versioned_false(
    mock_ctx, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(
        monkeypatch,
        grants=_WRITE,
        resolver=_DirectResolver(versioning_enabled=False),
        validator_status=(ComplianceStatus.UNVALIDATED, []),
    )

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"dc": {"title": "x"}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    # AssetMetadataUpdated still emitted (audit invariant) — no MetaVersion created.
    assert repo.versions == {}
    evt = mock_publish.call_args[0][0]
    assert evt.detail_type == "AssetMetadataUpdated"
    assert repo.core["metadata"]["dc"] == {"title": "x"}


# ---------------------------------------------------------------------------
# System envelope guards
# ---------------------------------------------------------------------------


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata.get_current_context")
def test_envelope_undeclared_namespace_403(
    mock_ctx, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.manage_metadata._repository",
        _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}}),
    )
    _wire(monkeypatch, grants=_WRITE)

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={
                "namespace": "secret",
                "value": {"x": 1},
                "declaredWriteTargets": ["dc", "ai-labels"],
            },
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403
    mock_publish.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata.get_current_context")
def test_envelope_value_schema_violation_422_never_recorded(
    mock_ctx, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo(
        {"asset_id": "a1", "schemas": [{"schema_id": "dc", "major": 1}], "metadata": {}}
    )
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(
        monkeypatch,
        grants=_WRITE,
        validator_status=(
            ComplianceStatus.NON_COMPLIANT,
            [{"field": "dc.n", "rule": "type", "message": "bad"}],
        ),
    )

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"namespace": "dc", "value": {"n": "notanumber"}, "declaredWriteTargets": ["dc"]},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "ASSET_VALIDATION_FAILED"
    assert repo.versions == {}  # never recorded
    mock_publish.assert_not_called()


# ---------------------------------------------------------------------------
# Manual/legacy system-envelope grant gate (Finding A)
# ---------------------------------------------------------------------------


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata.get_current_context")
def test_bare_envelope_without_grant_403_nothing_persists(
    mock_ctx, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    """A manual envelope (no declaredWriteTargets, no run) needs the caller's grant."""
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(monkeypatch, grants=[], validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"namespace": "ai-labels", "value": {"labels": ["boat"]}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["error"]["code"] == "FORBIDDEN"
    assert repo.versions == {}  # nothing persists
    mock_publish.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata.get_current_context")
def test_bare_envelope_with_caller_write_grant_succeeds(
    mock_ctx, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    """A manual envelope succeeds when the caller holds the namespace write grant."""
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(monkeypatch, grants=_WRITE, validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"namespace": "ai-labels", "value": {"labels": ["boat"]}},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["metaVersion"] == 1
    # No createdByRunId → the verifier is never consulted for a manual write.
    mock_verifier.verify.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata.get_current_context")
def test_verified_run_declared_target_succeeds_without_caller_grant(
    mock_ctx, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    """The pipeline's own signed call for a verified run writes via pipeline authority."""
    from api.handler import handler
    from domain.models import ComplianceStatus
    from infra.execution_verifier import ExecutionVerification

    mock_ctx.return_value = _ctx(principal_type="service")
    mock_verifier.verify.return_value = ExecutionVerification(
        verified=True, is_test=False, is_draft=False, execution_id="exec-1"
    )
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    # grants=[] — the caller has NO write grant; pipeline authority carries it.
    _wire(monkeypatch, grants=[], validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={
                "namespace": "ai-labels",
                "value": {"labels": ["boat"]},
                "createdByRunId": "nr-1",
                "declaredWriteTargets": ["ai-labels"],
            },
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["metaVersion"] == 1
    assert data["provenanceVerified"] is True


def _verified(mock_verifier):
    from infra.execution_verifier import ExecutionVerification

    mock_verifier.verify.return_value = ExecutionVerification(
        verified=True, is_test=False, is_draft=False, execution_id="exec-1"
    )


@pytest.mark.parametrize(
    "extra",
    [
        # The body names its own target: body content is never authority.
        {"declaredWriteTargets": ["ai-labels"]},
        # A replayed, genuinely verified production run id.
        {"createdByRunId": "nr-1"},
        # Both together.
        {"createdByRunId": "nr-1", "declaredWriteTargets": ["ai-labels"]},
    ],
    ids=["declared-targets", "verified-run", "both"],
)
@pytest.mark.parametrize("principal_type", ["user", "api_key"])
@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata.get_current_context")
def test_non_service_envelope_needs_caller_grant(
    mock_ctx, mock_verifier, mock_publish, principal_type, extra, monkeypatch, lambda_context
):
    """A user or API key cannot skip its namespace grant through the system envelope."""
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx(principal_type=principal_type)
    _verified(mock_verifier)
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(monkeypatch, grants=[], validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={"namespace": "ai-labels", "value": {"labels": ["boat"]}, **extra},
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403
    assert repo.versions == {}
    mock_publish.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata.get_current_context")
def test_service_envelope_with_declared_targets_but_no_run_needs_grant(
    mock_ctx, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    """Declared targets alone give a service no authority; a verified run is required."""
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx(principal_type="service")
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(monkeypatch, grants=[], validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={
                "namespace": "ai-labels",
                "value": {"labels": ["boat"]},
                "declaredWriteTargets": ["ai-labels"],
            },
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403
    assert repo.versions == {}
    mock_verifier.verify.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata._execution_verifier")
@patch("routes.manage_metadata.get_current_context")
def test_user_with_grant_and_verified_run_still_writes(
    mock_ctx, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    """The fix removes a bypass only: a user who holds the grant keeps writing."""
    from api.handler import handler
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx(principal_type="user")
    _verified(mock_verifier)
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(monkeypatch, grants=_WRITE, validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/assets/a1/metadata",
            body={
                "namespace": "ai-labels",
                "value": {"labels": ["boat"]},
                "createdByRunId": "nr-1",
            },
            path_params={"asset_id": "a1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200


# ---------------------------------------------------------------------------
# Diff grant gating
# ---------------------------------------------------------------------------


@patch("routes.manage_metadata.get_current_context")
def test_diff_without_value_grant_403(mock_ctx, monkeypatch, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.manage_metadata._repository",
        _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}}),
    )
    # A plain reader with no write/promote/rollback grant.
    monkeypatch.setattr("routes.manage_metadata.resolve_effective_grants", lambda ctx, **_: [])

    resp = handler(
        _event(
            "GET",
            "/assets/a1/metadata/dc/diff",
            path_params={"asset_id": "a1", "ns": "dc"},
            query={"from": "1", "to": "2"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403


@patch("routes.manage_metadata.get_current_context")
def test_diff_with_promote_grant_returns_document(mock_ctx, monkeypatch, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    repo.versions["dc"] = {
        1: {"version": 1, "value": {"title": "a"}},
        2: {"version": 2, "value": {"title": "b"}},
    }
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    monkeypatch.setattr(
        "routes.manage_metadata.resolve_effective_grants",
        lambda ctx, **_: [MetadataGrant(actions=["promote"], namespaces=["dc"])],
    )

    resp = handler(
        _event(
            "GET",
            "/assets/a1/metadata/dc/diff",
            path_params={"asset_id": "a1", "ns": "dc"},
            query={"from": "1", "to": "2"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["namespace"] == "dc"
    assert data["changes"][0]["field"] == "title"
    assert data["changes"][0]["change"] == "modified"


# ---------------------------------------------------------------------------
# writeModeOverride and confidence on the whole-asset envelope
# ---------------------------------------------------------------------------


class _PolicyResolver:
    """A namespace with an explicit write mode and confidence threshold."""

    def __init__(self, write_mode, confidence_threshold=None):
        self._cfg = {
            "write_mode": write_mode,
            "confidence_threshold": confidence_threshold,
            "require_compliant": False,
            "versioning_enabled": True,
        }

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return dict(self._cfg)


_WRITE_ONLY = [MetadataGrant(actions=["write"], namespaces=["*"])]
_WRITE_AND_PROMOTE = [MetadataGrant(actions=["write", "promote"], namespaces=["*"])]


def _envelope(**extra):
    return _event(
        "PATCH",
        "/assets/a1/metadata",
        body={"namespace": "ai-labels", "value": {"labels": ["boat"]}, **extra},
        path_params={"asset_id": "a1"},
    )


def _override_case(monkeypatch, *, grants, write_mode, threshold=None, principal_type="user"):
    from domain.models import ComplianceStatus

    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(
        monkeypatch,
        grants=grants,
        resolver=_PolicyResolver(write_mode, threshold),
        validator_status=(ComplianceStatus.UNVALIDATED, []),
    )
    return repo, _ctx(principal_type=principal_type)


@pytest.mark.parametrize("principal_type", ["user", "service"])
@pytest.mark.parametrize("policy", ["gated", "review", "whenever"])
@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_loosening_override_without_promote_is_403(
    mock_ctx, mock_publish, policy, principal_type, monkeypatch, lambda_context
):
    """`direct` past a stricter (or unknown) policy needs `promote`, for every caller."""
    from api.handler import handler

    repo, ctx = _override_case(
        monkeypatch, grants=_WRITE_ONLY, write_mode=policy, principal_type=principal_type
    )
    mock_ctx.return_value = ctx

    resp = handler(_envelope(writeModeOverride="direct"), lambda_context)

    assert resp["statusCode"] == 403
    assert "promote" in json.loads(resp["body"])["error"]["message"]
    assert repo.versions == {}
    mock_publish.assert_not_called()


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_loosening_override_with_promote_publishes(
    mock_ctx, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler

    repo, ctx = _override_case(monkeypatch, grants=_WRITE_AND_PROMOTE, write_mode="review")
    mock_ctx.return_value = ctx

    resp = handler(_envelope(writeModeOverride="direct"), lambda_context)

    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["data"]["alias"] == "production"
    assert repo.aliases["ai-labels"]["production"] == 1


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_tightening_override_needs_no_promote(mock_ctx, mock_publish, monkeypatch, lambda_context):
    from api.handler import handler

    repo, ctx = _override_case(monkeypatch, grants=_WRITE_ONLY, write_mode="direct")
    mock_ctx.return_value = ctx

    resp = handler(_envelope(writeModeOverride="review"), lambda_context)

    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["data"]["alias"] == "candidate"
    assert "production" not in repo.aliases["ai-labels"]


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_unreadable_grants_refuse_a_loosening_override(
    mock_ctx, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler

    repo, ctx = _override_case(monkeypatch, grants=_WRITE_ONLY, write_mode="review")
    mock_ctx.return_value = ctx
    calls = {"n": 0}

    def _grants(ctx, **_):
        # The caller's write grant reads fine; the promote check's read fails.
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("permissions table unreachable")
        return _WRITE_ONLY

    monkeypatch.setattr("routes.manage_metadata.resolve_effective_grants", _grants)

    resp = handler(_envelope(writeModeOverride="direct"), lambda_context)

    assert resp["statusCode"] == 403
    assert "could not be authorized" in json.loads(resp["body"])["error"]["message"]
    assert repo.versions == {}


@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_degraded_config_takes_no_override(mock_ctx, mock_publish, monkeypatch, lambda_context):
    """An unresolvable namespace config holds the write; an override can't lift that."""
    from api.handler import handler

    repo, ctx = _override_case(monkeypatch, grants=_WRITE_AND_PROMOTE, write_mode=None)
    mock_ctx.return_value = ctx

    resp = handler(_envelope(writeModeOverride="direct"), lambda_context)

    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["data"]["alias"] == "candidate"


@pytest.mark.parametrize(
    ("principal_type", "alias"),
    [("user", "candidate"), ("api_key", "candidate"), ("service", "production")],
)
@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_body_confidence_counts_only_from_a_service(
    mock_ctx, mock_publish, principal_type, alias, monkeypatch, lambda_context
):
    """A user can't satisfy a confidence threshold by declaring confidence 1.0."""
    from api.handler import handler

    repo, ctx = _override_case(
        monkeypatch,
        grants=_WRITE_ONLY,
        write_mode="gated",
        threshold=0.8,
        principal_type=principal_type,
    )
    mock_ctx.return_value = ctx

    resp = handler(_envelope(confidence=1.0), lambda_context)

    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["data"]["alias"] == alias
    stored = repo.versions["ai-labels"][1]
    assert ("confidence" in stored) is (principal_type == "service")


# ---------------------------------------------------------------------------
# Size limits at the route
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("form", ["patch", "envelope"])
@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_oversized_metadata_is_413_and_nothing_persists(
    mock_ctx, mock_publish, form, monkeypatch, lambda_context
):
    from api.handler import handler
    from domain.metadata_enforcement import MAX_NAMESPACE_VALUE_BYTES
    from domain.models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(monkeypatch, grants=_WRITE, validator_status=(ComplianceStatus.UNVALIDATED, []))
    value = {"text": "x" * MAX_NAMESPACE_VALUE_BYTES}
    body = {"dc": value} if form == "patch" else {"namespace": "dc", "value": value}

    resp = handler(
        _event("PATCH", "/assets/a1/metadata", body=body, path_params={"asset_id": "a1"}),
        lambda_context,
    )

    assert resp["statusCode"] == 413
    assert json.loads(resp["body"])["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert repo.versions == {}
    assert repo.aliases == {}
    mock_publish.assert_not_called()


@patch("routes.manage_metadata.get_current_context")
def test_body_over_the_raw_cap_is_413_before_parsing(mock_ctx, monkeypatch, lambda_context):
    from api.handler import handler
    from routes.manage_metadata import MAX_BODY_BYTES

    mock_ctx.return_value = _ctx()
    repo = MagicMock()
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    event = _event("PATCH", "/assets/a1/metadata", path_params={"asset_id": "a1"})
    event["body"] = json.dumps({"dc": {"text": "x" * MAX_BODY_BYTES}})

    resp = handler(event, lambda_context)

    assert resp["statusCode"] == 413
    repo.find_meta_core.assert_not_called()


@patch("routes.manage_metadata.get_current_context")
def test_versions_page_stops_before_the_response_limit(mock_ctx, monkeypatch, lambda_context):
    """Large versions page by bytes; the cursor resumes after the last row returned."""
    from api.handler import handler
    from domain.metadata_enforcement import MAX_NAMESPACE_VALUE_BYTES

    mock_ctx.return_value = _ctx()
    big = {"text": "x" * (MAX_NAMESPACE_VALUE_BYTES - 64)}
    rows = [
        {"version": n, "value": big, "created_by": "u1", "created_at": "2026-11-12T00:00:00Z"}
        for n in range(1, 31)
    ]
    repo = MagicMock()
    repo.find_meta_core.return_value = {"asset_id": "a1", "metadata": {"dc": big}}
    repo.list_meta_versions.return_value = rows
    monkeypatch.setattr("routes.manage_metadata._repository", repo)

    seen: list[int] = []
    cursor = None
    for _ in range(10):
        query = {"limit": "100", **({"cursor": cursor} if cursor else {})}
        resp = handler(
            _event(
                "GET",
                "/assets/a1/metadata/dc/versions",
                path_params={"asset_id": "a1", "ns": "dc"},
                query=query,
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 200
        assert len(resp["body"].encode()) < 6 * 1024 * 1024
        payload = json.loads(resp["body"])
        seen += [item["version"] for item in payload["data"]["items"]]
        cursor = payload["data"]["pagination"]["nextCursor"]
        if not cursor:
            break

    assert seen == list(range(30, 0, -1))


class _PerFileResolver:
    """The namespace config of a per-file block: governed, versioned, scope ``representation``."""

    def resolve(self, applied_schemas, namespace):  # noqa: ARG002
        return {"write_mode": "direct", "versioning_enabled": True, "scope": "representation"}


@pytest.mark.parametrize("system_envelope", [False, True])
@patch("routes.manage_metadata.publish_event")
@patch("routes.manage_metadata.get_current_context")
def test_an_asset_write_to_a_per_file_namespace_is_422_wrong_scope(
    mock_ctx, mock_publish, system_envelope, monkeypatch, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"asset_id": "a1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.manage_metadata._repository", repo)
    _wire(monkeypatch, grants=_WRITE, resolver=_PerFileResolver())

    body = (
        {"namespace": "embedded.exif", "value": {"make": "x"}}
        if system_envelope
        else {"embedded.exif": {"make": "x"}}
    )
    resp = handler(
        _event("PATCH", "/assets/a1/metadata", body=body, path_params={"asset_id": "a1"}),
        lambda_context,
    )

    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "METADATA_NAMESPACE_WRONG_SCOPE"
    assert repo.versions == {} and repo.core["metadata"] == {}
    mock_publish.assert_not_called()

"""B3.5 route-level enforcement tests for PATCH/GET /entities/{id}/metadata.

Entity-scope mirror of the Asset route tests. Pins metadata enforcement (grant-less
403, editable=false 422, scope="entity"), promote/rollback grant gating,
diff grant gating, EntityMetadataUpdated + MetadataAliasUpdated, and
the versioned:false event at the route boundary.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest
from domain.metadata_models import ComplianceStatus

from shared_utilities.metadata_grants import MetadataGrant
from tests._support.activity import forward_committed


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")


def _ctx():
    return MagicMock(tenant_id="t1", user_id="u1", correlation_id="req-1", is_admin=True)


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
    def __init__(self, entity):
        self.entity = entity
        self.versions = {}
        self.aliases = {}

    def get(self, tenant_id, entity_id, *, with_metadata=True):  # noqa: ARG002
        return dict(self.entity)

    def get_meta_alias(self, tenant_id, entity_id, namespace):  # noqa: ARG002
        return self.aliases.get(namespace)

    def list_meta_aliases(self, tenant_id, entity_id):  # noqa: ARG002
        return [dict(a) for a in self.aliases.values()]

    def get_meta_version(self, tenant_id, entity_id, namespace, n):  # noqa: ARG002
        return self.versions.get(namespace, {}).get(int(n))

    def write_metadata(
        self, tenant_id, entity_id, writes, *, ctx, core_before=None, core_updates=None
    ):  # noqa: ARG002
        """Apply the planned writes the way the repository's transaction does."""
        forward_committed("routes.versioned_metadata", writes)
        for write in writes:
            if write.record is not None:
                bucket = self.versions.setdefault(write.namespace, {})
                assert write.version not in bucket, "version taken"
                bucket[write.version] = {**write.record, "version": write.version}
            self.aliases[write.namespace] = dict(write.alias)
        metadata = {
            ns: a["production_value"] for ns, a in self.aliases.items() if "production_value" in a
        }
        self.entity = {**self.entity, "metadata": metadata, **(core_updates or {})}
        return []


class _FakeValidator:
    """The compiled-schema validator stood in: a fixed outcome and per-namespace capabilities."""

    def __init__(self, outcome=None, capabilities=None):
        self._status, self._errors = outcome or (ComplianceStatus.UNVALIDATED, [])
        self._caps = capabilities or {}

    def validate(self, bindings_by_namespace, values, *, sent_keys=None):  # noqa: ARG002
        from domain.schema_validator import CompiledArtifact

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
    monkeypatch.setattr(
        "routes.versioned_metadata.resolve_effective_grants", lambda ctx, **_: grants
    )
    monkeypatch.setattr(
        "routes.versioned_metadata._write_mode_resolver", resolver or _DirectResolver()
    )
    monkeypatch.setattr(
        "routes.versioned_metadata._validator", _FakeValidator(validator_status, capabilities)
    )


_WRITE = [MetadataGrant(actions=["write"], namespaces=["*"])]


# ---------------------------------------------------------------------------
# Grant-less 403, editable=false 422
# ---------------------------------------------------------------------------


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata.get_current_context")
def test_user_patch_without_write_grant_403(mock_ctx, mock_publish, monkeypatch, lambda_context):
    from api.handler import handler
    from domain.metadata_models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.versioned_metadata._repository",
        _FakeRepo({"entity_id": "e1", "schemas": [], "metadata": {}}),
    )
    _wire(monkeypatch, grants=[], validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/entities/e1/metadata",
            body={"person-core": {"birthplace": "Oslo"}},
            path_params={"entity_id": "e1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["error"]["code"] == "FORBIDDEN"
    mock_publish.assert_not_called()


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata.get_current_context")
def test_user_patch_editable_false_422(mock_ctx, mock_publish, monkeypatch, lambda_context):
    from api.handler import handler
    from domain.metadata_models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.versioned_metadata._repository",
        _FakeRepo(
            {
                "entity_id": "e1",
                "schemas": [{"schema_id": "person-core", "major": 1}],
                "metadata": {},
            }
        ),
    )
    _wire(
        monkeypatch,
        grants=_WRITE,
        capabilities={"person-core": {"locked": {"editable": False}}},
        validator_status=(ComplianceStatus.COMPLIANT, []),
    )

    resp = handler(
        _event(
            "PATCH",
            "/entities/e1/metadata",
            body={"person-core": {"locked": "v"}},
            path_params={"entity_id": "e1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 422
    err = json.loads(resp["body"])["error"]
    assert err["code"] == "ENTITY_VALIDATION_FAILED"
    assert err["validationErrors"][0]["rule"] == "editable"
    mock_publish.assert_not_called()


# ---------------------------------------------------------------------------
# Production write emits EntityMetadataUpdated (scope=entity)
# ---------------------------------------------------------------------------


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata.get_current_context")
def test_user_patch_production_emits_entity_metadata_updated(
    mock_ctx, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler
    from domain.metadata_models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.versioned_metadata._repository",
        _FakeRepo({"entity_id": "e1", "schemas": [], "metadata": {}}),
    )
    _wire(monkeypatch, grants=_WRITE, validator_status=(ComplianceStatus.UNVALIDATED, []))

    resp = handler(
        _event(
            "PATCH",
            "/entities/e1/metadata",
            body={"person-core": {"birthplace": "Oslo"}},
            path_params={"entity_id": "e1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    evt = mock_publish.call_args[0][0]
    assert evt.detail_type == "EntityMetadataUpdated"
    assert evt.scope == "entity"
    assert evt.grain == "whole"


# ---------------------------------------------------------------------------
# Versioned:false event
# ---------------------------------------------------------------------------


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata.get_current_context")
def test_user_patch_non_versioned_emits_versioned_false(
    mock_ctx, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler
    from domain.metadata_models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"entity_id": "e1", "schemas": [], "metadata": {}})
    monkeypatch.setattr("routes.versioned_metadata._repository", repo)
    _wire(
        monkeypatch,
        grants=_WRITE,
        resolver=_DirectResolver(versioning_enabled=False),
        validator_status=(ComplianceStatus.UNVALIDATED, []),
    )

    resp = handler(
        _event(
            "PATCH",
            "/entities/e1/metadata",
            body={"person-core": {"birthplace": "Oslo"}},
            path_params={"entity_id": "e1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    # EntityMetadataUpdated still emitted (audit invariant) — no MetaVersion created.
    assert repo.versions == {}
    evt = mock_publish.call_args[0][0]
    assert evt.detail_type == "EntityMetadataUpdated"
    assert evt.versioned is False
    assert repo.entity["metadata"]["person-core"] == {"birthplace": "Oslo"}


# ---------------------------------------------------------------------------
# System envelope value validation
# ---------------------------------------------------------------------------


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata._execution_verifier")
@patch("routes.versioned_metadata.get_current_context")
def test_envelope_value_schema_violation_422_never_recorded(
    mock_ctx, mock_verifier, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler
    from domain.metadata_models import ComplianceStatus

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo(
        {"entity_id": "e1", "schemas": [{"schema_id": "person-core", "major": 1}], "metadata": {}}
    )
    monkeypatch.setattr("routes.versioned_metadata._repository", repo)
    _wire(
        monkeypatch,
        grants=_WRITE,
        validator_status=(
            ComplianceStatus.NON_COMPLIANT,
            [{"field": "person-core.age", "rule": "type", "message": "bad"}],
        ),
    )

    resp = handler(
        _event(
            "PATCH",
            "/entities/e1/metadata",
            body={
                "namespace": "person-core",
                "value": {"age": "notanumber"},
                "createdByRunId": "nr-1",
            },
            path_params={"entity_id": "e1"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 422
    assert json.loads(resp["body"])["error"]["code"] == "ENTITY_VALIDATION_FAILED"
    assert repo.versions == {}  # never recorded
    mock_publish.assert_not_called()


# ---------------------------------------------------------------------------
# Diff grant gating
# ---------------------------------------------------------------------------


@patch("routes.versioned_metadata.get_current_context")
def test_diff_without_value_grant_403(mock_ctx, monkeypatch, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    monkeypatch.setattr(
        "routes.versioned_metadata._repository",
        _FakeRepo({"entity_id": "e1", "schemas": [], "metadata": {}}),
    )
    monkeypatch.setattr("routes.versioned_metadata.resolve_effective_grants", lambda ctx, **_: [])

    resp = handler(
        _event(
            "GET",
            "/entities/e1/metadata/person-core/diff",
            path_params={"entity_id": "e1", "namespace": "person-core"},
            query={"from": "1", "to": "2"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403


@patch("routes.versioned_metadata.get_current_context")
def test_diff_with_promote_grant_returns_document(mock_ctx, monkeypatch, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"entity_id": "e1", "schemas": [], "metadata": {}})
    repo.versions["person-core"] = {
        1: {"version": 1, "value": {"name": "a"}},
        2: {"version": 2, "value": {"name": "b"}},
    }
    monkeypatch.setattr("routes.versioned_metadata._repository", repo)
    monkeypatch.setattr(
        "routes.versioned_metadata.resolve_effective_grants",
        lambda ctx, **_: [MetadataGrant(actions=["promote"], namespaces=["person-core"])],
    )

    resp = handler(
        _event(
            "GET",
            "/entities/e1/metadata/person-core/diff",
            path_params={"entity_id": "e1", "namespace": "person-core"},
            query={"from": "1", "to": "2"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["namespace"] == "person-core"
    assert data["changes"][0]["field"] == "name"
    assert data["changes"][0]["change"] == "modified"


# ---------------------------------------------------------------------------
# Promote/rollback grant gating + event
# ---------------------------------------------------------------------------


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata.get_current_context")
def test_promote_without_grant_403(mock_ctx, mock_publish, monkeypatch, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"entity_id": "e1", "schemas": [], "metadata": {}})
    repo.versions["person-core"] = {2: {"version": 2, "value": {"name": "b"}, "created_by": "u2"}}
    repo.aliases["person-core"] = {"production": 1, "candidate": 2, "latest": 2}
    monkeypatch.setattr("routes.versioned_metadata._repository", repo)
    # Only a write grant — promote is a distinct action.
    _wire(monkeypatch, grants=_WRITE)

    resp = handler(
        _event(
            "POST",
            "/entities/e1/metadata/person-core/versions/2/promote",
            path_params={"entity_id": "e1", "namespace": "person-core", "n": "2"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 403
    mock_publish.assert_not_called()


@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata.get_current_context")
def test_promote_with_grant_emits_alias_updated(
    mock_ctx, mock_publish, monkeypatch, lambda_context
):
    from api.handler import handler

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"entity_id": "e1", "schemas": [], "metadata": {}})
    repo.versions["person-core"] = {2: {"version": 2, "value": {"name": "b"}, "created_by": "u2"}}
    repo.aliases["person-core"] = {"production": 1, "candidate": 2, "latest": 2}
    monkeypatch.setattr("routes.versioned_metadata._repository", repo)
    _wire(monkeypatch, grants=[MetadataGrant(actions=["promote"], namespaces=["*"])])

    resp = handler(
        _event(
            "POST",
            "/entities/e1/metadata/person-core/versions/2/promote",
            path_params={"entity_id": "e1", "namespace": "person-core", "n": "2"},
        ),
        lambda_context,
    )
    assert resp["statusCode"] == 200
    data = json.loads(resp["body"])["data"]
    assert data["version"] == 2
    assert data["previousVersion"] == 1
    evt = mock_publish.call_args[0][0]
    assert evt.detail_type == "MetadataAliasUpdated"
    assert evt.scope == "entity"
    assert evt.action == "promoted"
    # Dual-home mirror followed production.
    assert repo.entity["metadata"]["person-core"] == {"name": "b"}


@pytest.mark.parametrize("action", ["promote", "rollback"])
@pytest.mark.parametrize(
    ("make", "status", "code"),
    [
        ("unavailable", 503, "SCHEMA_UNAVAILABLE"),
        ("no_block", 422, "METADATA_NAMESPACE_NOT_GOVERNED"),
        ("no_usable_major", 422, "METADATA_NAMESPACE_NO_USABLE_MAJOR"),
    ],
)
@patch("routes.versioned_metadata.publish_event", create=True)
@patch("routes.versioned_metadata.get_current_context")
def test_a_state_change_that_cannot_read_the_namespace_config_moves_nothing(
    mock_ctx, mock_publish, monkeypatch, lambda_context, action, make, status, code
):
    """The four-eyes flag lives in the config: unreadable means refused, never "off"."""
    from api.handler import handler

    from tests.entities.domain import metadata_fakes

    mock_ctx.return_value = _ctx()
    repo = _FakeRepo({"entity_id": "e1", "schemas": [], "metadata": {}})
    repo.versions["person-core"] = {2: {"version": 2, "value": {"name": "b"}, "created_by": "u1"}}
    repo.aliases["person-core"] = {"production": 1, "candidate": 2, "latest": 2}
    before = dict(repo.aliases["person-core"])
    monkeypatch.setattr("routes.versioned_metadata._repository", repo)
    _wire(
        monkeypatch,
        grants=[MetadataGrant(actions=["promote", "rollback"], namespaces=["*"])],
        resolver=getattr(metadata_fakes, make)(),
    )

    resp = handler(
        _event(
            "POST",
            f"/entities/e1/metadata/person-core/versions/2/{action}",
            path_params={"entity_id": "e1", "namespace": "person-core", "n": "2"},
        ),
        lambda_context,
    )

    assert resp["statusCode"] == status
    assert json.loads(resp["body"])["error"]["code"] == code
    assert repo.aliases["person-core"] == before
    assert repo.entity["metadata"] == {}
    mock_publish.assert_not_called()

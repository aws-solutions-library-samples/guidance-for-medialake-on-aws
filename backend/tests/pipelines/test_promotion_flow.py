"""The "Promote With Confidence" flow — promotion guard, server-composed diff,
and enforcement on the alias-move operation.

Covers:
* Environment truth: alias reads carry environment + served
  version + ``versions_behind`` (the "N behind" nudge is server-computed).
* GET /pipelines/{id}/environments/{envId}/promotion-preview:
  ONE response composing definition diff (added/modified/removed node),
  variable-override before/after, blast radius, and the ``promotionSource``
  guard result. Gated by the promote decision.
* Enforcement on the alias-move operation itself: API-direct
  calls (no UI) hit ``authorize('promote', pipeline)`` and the server-side
  guard; rejected moves share one error contract; successful moves audit.

No moto / real AWS — repository and authorize are patched per test.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.environment import EnvironmentConfig, EnvironmentManager
from domain.models import DeploymentStatus, Pipeline, PipelineConfiguration
from domain.promotion import (
    compose_blast_radius,
    compose_override_delta,
    derive_source_environment,
    evaluate_promotion_guard,
    versions_behind,
)

from shared_utilities import register_exception_handlers
from shared_utilities.exceptions import ForbiddenError

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TENANT_ID = "tenant-abc"
USER_ID = "user-xyz"
PIPELINE_ID = "abcdef01-1234-5678-9012-abcdefabcdef"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _MockCtx:
    tenant_id = TENANT_ID
    user_id = USER_ID
    raw_claims: dict = {}


def _make_pipeline(current_version: int = 3) -> Pipeline:
    return Pipeline(
        pipeline_id=PIPELINE_ID,
        tenant_id=TENANT_ID,
        name="my-pipeline",
        description="test",
        active=True,
        status=DeploymentStatus.DEPLOYED,
        configuration=PipelineConfiguration(),
        current_version=current_version,
        resource_manifest={
            "sfn_arn": "arn:aws:states:us-east-1:123:stateMachine:x",
            "lambdas": {"a": {}, "b": {}},
            "triggers": {"t1": {}},
        },
    )


def _node(instance_id: str, node_type: str = "transcode", extra: str = "") -> dict:
    return {
        "instance_id": instance_id,
        "node_type": node_type,
        "config": {"quality": extra or "default"},
    }


def _snapshot_v1() -> dict:
    """Target env currently serves this (nodes A, B)."""
    return {
        "nodes": [_node("node-a"), _node("node-b")],
        "edges": [{"id": "e1", "source": "node-a", "target": "node-b"}],
        "settings": {"timeout": 30},
    }


def _snapshot_v3() -> dict:
    """Candidate: node-b modified, node-c added, node-a removed."""
    return {
        "nodes": [_node("node-b", extra="high"), _node("node-c")],
        "edges": [{"id": "e2", "source": "node-b", "target": "node-c"}],
        "settings": {"timeout": 60},
    }


def _version_items() -> list[dict]:
    return [
        {"version": 1, "snapshot": json.dumps(_snapshot_v1())},
        {"version": 2, "snapshot": json.dumps(_snapshot_v1())},
        {"version": 3, "snapshot": json.dumps(_snapshot_v3())},
    ]


def _make_event(method: str, path: str, body: dict | None = None, qs: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": qs,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


def _resolve(resolver: APIGatewayRestResolver, event: dict, patches: list) -> dict:
    with patch("shared_utilities.get_current_context", return_value=_MockCtx()):
        stack = []
        try:
            for p in patches:
                stack.append(p.start())
            response = resolver.resolve(event, {})
        finally:
            for p in patches:
                p.stop()
    body_str = response.get("body", "")
    parsed = json.loads(body_str) if body_str else {}
    return {"statusCode": response.get("statusCode", 200), "body": parsed}


# ---------------------------------------------------------------------------
# Domain: guard evaluation
# ---------------------------------------------------------------------------


class TestEvaluatePromotionGuard:
    def _manager(self) -> EnvironmentManager:
        return EnvironmentManager()  # default dev → staging → production

    def test_allowed_path_staging_to_production(self):
        result = evaluate_promotion_guard(
            self._manager(), source_env="staging", target_env="production"
        )
        assert result.allowed is True
        assert result.code is None
        assert result.promotion_sources == ["staging"]

    def test_blocked_path_dev_to_production(self):
        result = evaluate_promotion_guard(
            self._manager(), source_env="development", target_env="production"
        )
        assert result.allowed is False
        assert result.code == "ENV_002"
        assert "not allowed" in result.reason

    def test_no_source_env_blocks_guarded_target(self):
        result = evaluate_promotion_guard(self._manager(), source_env=None, target_env="production")
        assert result.allowed is False
        assert result.code == "ENV_003"

    def test_unguarded_entry_environment_allows_direct_assignment(self):
        result = evaluate_promotion_guard(
            self._manager(), source_env=None, target_env="development"
        )
        assert result.allowed is True

    def test_unknown_target_raises_env_001(self):
        from domain.environment import EnvironmentError

        with pytest.raises(EnvironmentError):
            evaluate_promotion_guard(self._manager(), source_env="staging", target_env="nope")

    def test_custom_environment_guard(self):
        mgr = EnvironmentManager(
            {
                "qa": EnvironmentConfig(slug="qa", name="QA", promotion_source=["dev"]),
                "dev": EnvironmentConfig(slug="dev", name="Dev"),
            }
        )
        assert evaluate_promotion_guard(mgr, source_env="dev", target_env="qa").allowed
        blocked = evaluate_promotion_guard(mgr, source_env="qa", target_env="qa")
        assert blocked.allowed is False


class TestDeriveSourceEnvironment:
    def test_finds_environment_serving_candidate(self):
        aliases = {
            "staging": {"version": 3, "environment": "staging"},
            "production": {"version": 1, "environment": "production"},
        }
        assert (
            derive_source_environment(aliases, candidate_version=3, target_env="production")
            == "staging"
        )

    def test_none_when_nothing_serves_candidate(self):
        aliases = {"production": {"version": 1, "environment": "production"}}
        assert (
            derive_source_environment(aliases, candidate_version=3, target_env="production") is None
        )

    def test_target_env_alias_is_not_its_own_source(self):
        aliases = {"production": {"version": 3, "environment": "production"}}
        assert (
            derive_source_environment(aliases, candidate_version=3, target_env="production") is None
        )


class TestVersionsBehind:
    def test_up_to_date(self):
        assert versions_behind(3, 3) == 0

    def test_behind(self):
        assert versions_behind(1, 3) == 2

    def test_none_version_is_fully_behind(self):
        assert versions_behind(None, 4) == 4

    def test_never_negative(self):
        assert versions_behind(5, 3) == 0


# ---------------------------------------------------------------------------
# Domain: override delta + blast radius
# ---------------------------------------------------------------------------


class TestComposeOverrideDelta:
    DEFS = [
        {"name": "bitrate", "default": "1000"},
        {"name": "bucket", "default": "media-dev"},
    ]

    def test_changed_override_between_envs(self):
        env_overrides = {
            "staging": {"bucket": "media-staging"},
            "production": {"bucket": "media-prod", "bitrate": "5000"},
        }
        delta = compose_override_delta(
            self.DEFS, env_overrides, source_env="staging", target_env="production"
        )
        by_name = {d["name"]: d for d in delta}
        assert by_name["bucket"]["before"] == "media-staging"
        assert by_name["bucket"]["after"] == "media-prod"
        assert by_name["bucket"]["changed"] is True
        assert by_name["bitrate"]["before"] == "1000"
        assert by_name["bitrate"]["before_layer"] == "default"
        assert by_name["bitrate"]["after"] == "5000"
        assert by_name["bitrate"]["after_layer"] == "override"

    def test_unchanged_variable(self):
        delta = compose_override_delta(self.DEFS, {}, source_env="staging", target_env="production")
        assert all(d["changed"] is False for d in delta)

    def test_no_source_env_uses_defaults_as_before(self):
        env_overrides = {"production": {"bitrate": "9000"}}
        delta = compose_override_delta(
            self.DEFS, env_overrides, source_env=None, target_env="production"
        )
        by_name = {d["name"]: d for d in delta}
        assert by_name["bitrate"]["before"] == "1000"
        assert by_name["bitrate"]["after"] == "9000"

    def test_override_without_definition_still_visible(self):
        env_overrides = {"production": {"orphan": "x"}}
        delta = compose_override_delta(
            self.DEFS, env_overrides, source_env=None, target_env="production"
        )
        names = [d["name"] for d in delta]
        assert "orphan" in names


class TestComposeBlastRadius:
    def test_facts_from_manifest(self):
        pipeline = _make_pipeline().model_dump(mode="json")
        facts = compose_blast_radius(pipeline, buffered_event_count=7)
        assert facts["active"] is True
        assert facts["trigger_count"] == 1
        assert facts["lambda_count"] == 2
        assert facts["buffered_event_count"] == 7

    def test_missing_manifest_is_zero(self):
        facts = compose_blast_radius({"active": False}, buffered_event_count=None)
        assert facts["trigger_count"] == 0
        assert facts["lambda_count"] == 0


# ---------------------------------------------------------------------------
# Route fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def alias_resolver(monkeypatch):
    """Resolver with alias + promotion-preview routes, mocked repo/authorize."""
    monkeypatch.setenv("PIPELINES_TABLE_NAME", "test-pipelines")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")

    import pipelines.api.routes.manage_aliases as aliases_mod
    import pipelines.api.routes.promotion_diff as preview_mod
    from pipelines.api.routes.manage_variables import (
        _stub_environments,
        _stub_variables,
    )

    aliases_mod._repository = None
    preview_mod._repository = None
    _stub_environments.clear()
    _stub_variables.clear()

    r = APIGatewayRestResolver(enable_validation=True)
    register_exception_handlers(r)
    aliases_mod.register_alias_routes(r)
    preview_mod.register_promotion_diff_route(r)

    yield r

    aliases_mod._repository = None
    preview_mod._repository = None
    _stub_environments.clear()
    _stub_variables.clear()


def _mock_repo(pipeline: Pipeline | None = None) -> MagicMock:
    repo = MagicMock()
    repo.get.return_value = pipeline if pipeline is not None else _make_pipeline()
    repo.list_versions.return_value = (_version_items(), None)
    # Functional, DynamoDB-free alias store on the mock so set_alias/list_aliases
    # persist within a test the same way the real repository does (aliases
    # moved from an in-memory module stub to PipelineRepository).
    store: dict[str, dict[str, dict]] = {}

    def _set_alias(tenant_id, pipeline_id, alias, *, version, environment, updated_at):
        store.setdefault(pipeline_id, {})[alias] = {
            "version": version,
            "environment": environment,
            "updated_at": updated_at,
        }

    def _list_aliases(tenant_id, pipeline_id):
        return dict(store.get(pipeline_id, {}))

    repo.set_alias.side_effect = _set_alias
    repo.list_aliases.side_effect = _list_aliases
    repo._alias_store = store  # test-visible handle for seeding/asserting
    return repo


def _install_repo(repo: MagicMock) -> None:
    import pipelines.api.routes.manage_aliases as aliases_mod
    import pipelines.api.routes.promotion_diff as preview_mod

    aliases_mod._repository = repo
    preview_mod._repository = repo


def _ctx_patches() -> list:
    return [
        patch(
            "pipelines.api.routes.manage_aliases.get_current_context",
            return_value=_MockCtx(),
        ),
        patch(
            "pipelines.api.routes.promotion_diff.get_current_context",
            return_value=_MockCtx(),
        ),
    ]


def _allow_authorize() -> list:
    return [
        patch("pipelines.api.routes.manage_aliases.authorize"),
        patch("pipelines.api.routes.promotion_diff.authorize"),
    ]


def _deny_authorize() -> list:
    deny = ForbiddenError("Access denied: no grant for pipelines action 'promote'")
    return [
        patch("pipelines.api.routes.manage_aliases.authorize", side_effect=deny),
        patch("pipelines.api.routes.promotion_diff.authorize", side_effect=deny),
    ]


def _seed_alias(alias: str, version: int, environment: str | None) -> None:
    """Seed an alias on the installed mock repo's store (DynamoDB-backed)."""
    import pipelines.api.routes.manage_aliases as aliases_mod

    repo = aliases_mod._repository
    assert repo is not None, "install a mock repo (via _install_repo) before seeding aliases"
    repo._alias_store.setdefault(PIPELINE_ID, {})[alias] = {
        "version": version,
        "environment": environment,
        "updated_at": "2026-07-13T00:00:00Z",
    }


# ---------------------------------------------------------------------------
# Environment truth on alias reads
# ---------------------------------------------------------------------------


class TestListAliasesEnvironmentTruth:
    def test_aliases_carry_environment_version_and_gap(self, alias_resolver):
        _install_repo(_mock_repo(_make_pipeline(current_version=3)))
        _seed_alias("production", 1, "production")
        _seed_alias("staging", 3, "staging")

        event = _make_event("GET", f"/pipelines/{PIPELINE_ID}/aliases")
        result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["latestVersion"] == 3
        by_alias = {a["alias"]: a for a in data["aliases"]}
        assert by_alias["production"]["versionsBehind"] == 2
        assert by_alias["production"]["environment"] == "production"
        assert by_alias["staging"]["versionsBehind"] == 0


# ---------------------------------------------------------------------------
# Server-composed promotion preview
# ---------------------------------------------------------------------------


class TestPromotionPreview:
    def test_preview_composes_diff_overrides_guard_and_blast_radius(self, alias_resolver):
        """Fixture pipeline: added/modified/removed node + override delta."""
        _install_repo(_mock_repo(_make_pipeline(current_version=3)))
        # production serves v1; staging serves the candidate v3.
        _seed_alias("production", 1, "production")
        _seed_alias("staging", 3, "staging")

        # Variable definitions + env overrides for the delta.
        from domain.models import VariableDefinition, VariableType

        from pipelines.api.routes.manage_variables import get_variables_state

        config = get_variables_state(PIPELINE_ID)
        config.definitions = [
            VariableDefinition(name="bucket", type=VariableType.STRING, default="media-dev")
        ]
        config.environments = {
            "staging": {"bucket": "media-staging"},
            "production": {"bucket": "media-prod"},
        }

        event = _make_event(
            "GET",
            f"/pipelines/{PIPELINE_ID}/environments/production/promotion-preview",
            qs={"candidateVersion": "3"},
        )
        result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())

        assert result["statusCode"] == 200
        data = result["body"]["data"]

        # Composition — everything in ONE response.
        assert data["targetEnvironment"] == "production"
        assert data["currentVersion"] == 1
        assert data["candidateVersion"] == 3
        assert data["sourceEnvironment"] == "staging"

        # Guard: staging → production is allowed by default guards.
        assert data["guard"]["allowed"] is True
        assert data["guard"]["promotionSources"] == ["staging"]

        # Definition diff: node-c added, node-b modified, node-a removed.
        diff = data["definitionDiff"]
        assert diff["nodes"]["added"] == ["node-c"]
        assert diff["nodes"]["modified"] == ["node-b"]
        assert diff["nodes"]["removed"] == ["node-a"]
        assert diff["settings"]["changed"]["timeout"] == {"old": 30, "new": 60}

        # Override delta: staging → production before/after.
        overrides = {o["name"]: o for o in data["variableOverrides"]}
        assert overrides["bucket"]["before"] == "media-staging"
        assert overrides["bucket"]["after"] == "media-prod"
        assert overrides["bucket"]["changed"] is True

        # Blast radius facts.
        assert data["blastRadius"]["triggerCount"] == 1
        assert data["blastRadius"]["lambdaCount"] == 2
        assert data["blastRadius"]["active"] is True

    def test_preview_reports_blocking_guard(self, alias_resolver):
        _install_repo(_mock_repo(_make_pipeline(current_version=3)))
        # Candidate v3 is served by development → dev→production is blocked.
        _seed_alias("development", 3, "development")
        _seed_alias("production", 1, "production")

        event = _make_event(
            "GET",
            f"/pipelines/{PIPELINE_ID}/environments/production/promotion-preview",
            qs={"candidateVersion": "3"},
        )
        result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())

        assert result["statusCode"] == 200
        guard = result["body"]["data"]["guard"]
        assert guard["allowed"] is False
        assert guard["code"] == "ENV_002"
        assert guard["sourceEnvironment"] == "development"

    def test_preview_gated_by_promote_decision(self, alias_resolver):
        _install_repo(_mock_repo())
        event = _make_event(
            "GET", f"/pipelines/{PIPELINE_ID}/environments/production/promotion-preview"
        )
        result = _resolve(alias_resolver, event, _ctx_patches() + _deny_authorize())
        assert result["statusCode"] == 403

    def test_preview_unknown_environment_404(self, alias_resolver):
        _install_repo(_mock_repo())
        event = _make_event("GET", f"/pipelines/{PIPELINE_ID}/environments/mars/promotion-preview")
        result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())
        assert result["statusCode"] == 404

    def test_preview_unknown_pipeline_404(self, alias_resolver):
        repo = MagicMock()
        repo.get.return_value = None
        _install_repo(repo)
        event = _make_event(
            "GET", f"/pipelines/{PIPELINE_ID}/environments/production/promotion-preview"
        )
        result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())
        assert result["statusCode"] == 404


# ---------------------------------------------------------------------------
# Enforcement on the alias-move operation (API-direct)
# ---------------------------------------------------------------------------


class TestAliasMoveEnforcement:
    """API-direct tests — no UI in the loop; the operation itself enforces."""

    def test_api_direct_move_without_promote_grant_is_403(self, alias_resolver):
        """Bypassing the UI does not bypass authorize('promote', pipeline)."""
        _install_repo(_mock_repo())
        event = _make_event(
            "PUT",
            f"/pipelines/{PIPELINE_ID}/aliases/production",
            body={"version": 3, "environment": "production"},
        )
        result = _resolve(alias_resolver, event, _ctx_patches() + _deny_authorize())

        assert result["statusCode"] == 403
        # Alias store untouched — the move never happened.
        import pipelines.api.routes.manage_aliases as aliases_mod

        assert PIPELINE_ID not in aliases_mod._repository._alias_store

    def test_api_direct_move_blocked_by_guard_same_error_contract(self, alias_resolver):
        """dev → production is blocked; error contract is the shared envelope."""
        _install_repo(_mock_repo(_make_pipeline(current_version=3)))
        _seed_alias("development", 3, "development")
        _seed_alias("production", 1, "production")

        event = _make_event(
            "PUT",
            f"/pipelines/{PIPELINE_ID}/aliases/production",
            body={"version": 3, "environment": "production"},
        )
        result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())

        assert result["statusCode"] == 409
        error = result["body"]["error"]
        assert error["code"] == "PROMOTION_BLOCKED"
        assert "not allowed" in error["message"]
        assert error["details"][0]["message"] == "ENV_002"

        # Move rejected — production alias still serves v1.
        import pipelines.api.routes.manage_aliases as aliases_mod

        assert aliases_mod._repository._alias_store[PIPELINE_ID]["production"]["version"] == 1

    def test_allowed_move_updates_alias_and_returns_guard(self, alias_resolver):
        _install_repo(_mock_repo(_make_pipeline(current_version=3)))
        _seed_alias("staging", 3, "staging")
        _seed_alias("production", 1, "production")

        event = _make_event(
            "PUT",
            f"/pipelines/{PIPELINE_ID}/aliases/production",
            body={"version": 3, "environment": "production"},
        )
        with patch("pipelines.api.routes.manage_aliases.publish_event") as mock_publish:
            result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())

        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["version"] == 3
        assert data["previousVersion"] == 1
        assert data["guard"]["allowed"] is True

        # Alias moved.
        import pipelines.api.routes.manage_aliases as aliases_mod

        assert aliases_mod._repository._alias_store[PIPELINE_ID]["production"]["version"] == 3

        # Audit emitted (all promotions auditable).
        mock_publish.assert_called_once()
        audit = mock_publish.call_args[0][0]
        assert audit.detail_type == "PipelineAliasUpdated"
        assert audit.from_version == 1
        assert audit.to_version == 3
        assert audit.environment == "production"

    def test_move_to_entry_environment_without_source_is_allowed(self, alias_resolver):
        """development has no promotion guard — direct assignment allowed."""
        _install_repo(_mock_repo(_make_pipeline(current_version=3)))

        event = _make_event(
            "PUT",
            f"/pipelines/{PIPELINE_ID}/aliases/development",
            body={"version": 3, "environment": "development"},
        )
        with patch("pipelines.api.routes.manage_aliases.publish_event"):
            result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())
        assert result["statusCode"] == 200

    def test_move_uses_stored_environment_binding_when_body_omits_it(self, alias_resolver):
        """Omitting `environment` cannot bypass the guard on a bound alias."""
        _install_repo(_mock_repo(_make_pipeline(current_version=3)))
        _seed_alias("development", 3, "development")
        _seed_alias("production", 1, "production")

        event = _make_event(
            "PUT",
            f"/pipelines/{PIPELINE_ID}/aliases/production",
            body={"version": 3},  # no environment — stored binding applies
        )
        result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())

        assert result["statusCode"] == 409
        assert result["body"]["error"]["code"] == "PROMOTION_BLOCKED"

    def test_nonexistent_version_rejected(self, alias_resolver):
        _install_repo(_mock_repo(_make_pipeline(current_version=3)))
        event = _make_event(
            "PUT",
            f"/pipelines/{PIPELINE_ID}/aliases/production",
            body={"version": 9, "environment": "production"},
        )
        result = _resolve(alias_resolver, event, _ctx_patches() + _allow_authorize())
        assert result["statusCode"] == 400

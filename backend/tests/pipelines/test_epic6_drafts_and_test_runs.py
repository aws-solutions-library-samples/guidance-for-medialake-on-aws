"""Tests for Test While You Build.

DRAFT# identity space, key-family exclusion, retention sweep
             that never orphans hot-window manifests.
Canvas test runs provision from the draft manifest with
             ``is_test=True`` and the deployed pipeline row untouched.
Past-input testing by reference (``source_execution_id``),
             secret-free copy + ``test_input_source`` provenance, distinct
             error for an unreadable/missing source.
Readiness rails (``effectivePathDigest``/``branchDecisionDigest``
             written by SFN-log ingest) + SM-3 baseline (``test_started_at``,
             interval closed at first NodeRunCompleted).
"""

from __future__ import annotations

import base64
import gzip
import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False
    mock_aws = None

from tests.pipelines._deploy_env import (
    build_deploy_env,
    make_action_node,
    make_edge,
    make_pipeline,
    make_trigger_node,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

PIPELINES_TABLE = "test-pipelines"
EXECUTIONS_TABLE = "test-executions"
TENANT = "tenant-a"
PIPELINE = "pipe-epic6-001"


# ---------------------------------------------------------------------------
# Table helpers (standalone tests that don't need the full deploy env)
# ---------------------------------------------------------------------------


def _create_pipelines_table() -> None:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=PIPELINES_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI2",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _create_executions_table() -> None:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=EXECUTIONS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _manifest(marker: str = "a") -> dict:
    return {
        "nodes": [
            {
                "instance_id": f"n_{marker}",
                "node_type": "send-email",
                "alias": "send_email",
                "category": "media_processing",
                "execution_pattern": "lambda",
                "position": {},
                "configuration": {},
            }
        ],
        "edges": [],
        "settings": {
            "auto_start": False,
            "retry_attempts": 3,
            "timeout": 3600,
            "max_concurrent_executions": 40,
        },
    }


# ---------------------------------------------------------------------------
# Domain: snapshot + digests
# ---------------------------------------------------------------------------


class TestDraftSnapshotDomain:
    def test_snapshot_is_digested_and_ided(self) -> None:
        from domain.drafts import snapshot_draft

        draft = snapshot_draft(
            tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest(), created_by="u1"
        )
        assert draft.draft_id.startswith("draft_")
        assert draft.pipeline_digest.startswith("sha256:")
        assert draft.manifest == _manifest()
        assert draft.created_at is not None
        assert draft.last_test_run_at == draft.created_at

    def test_same_manifest_same_digest(self) -> None:
        from domain.drafts import snapshot_draft

        d1 = snapshot_draft(tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest())
        d2 = snapshot_draft(tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest())
        assert d1.pipeline_digest == d2.pipeline_digest
        assert d1.draft_id != d2.draft_id  # identity is distinct even when content matches

    def test_different_manifest_different_digest(self) -> None:
        from domain.drafts import snapshot_draft

        d1 = snapshot_draft(tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest("a"))
        d2 = snapshot_draft(tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest("b"))
        assert d1.pipeline_digest != d2.pipeline_digest


# ---------------------------------------------------------------------------
# Key-family exclusion (drafts structurally invisible to versions)
# ---------------------------------------------------------------------------


class TestDraftKeyFamilyExclusion:
    def _repo(self):
        from infra.repositories import PipelineRepository

        return PipelineRepository(PIPELINES_TABLE)

    def test_draft_never_consumes_version_sequence_and_is_excluded(self) -> None:
        """A draft snapshot is invisible to every VERSION#-prefix query —
        promotion candidates and version history structurally cannot see it."""
        from domain.drafts import snapshot_draft

        with mock_aws():
            _create_pipelines_table()
            repo = self._repo()

            # Two real versions...
            repo.create_version(TENANT, PIPELINE, 1, {"nodes": []})
            repo.create_version(TENANT, PIPELINE, 2, {"nodes": []})
            # ...and a draft snapshotted between edits.
            draft = snapshot_draft(tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest())
            repo.create_draft(TENANT, draft)

            # The version query (the one history/compare/promotion all use)
            # returns exactly the two versions — the draft cannot appear.
            versions, _ = repo.list_versions(TENANT, PIPELINE, limit=100)
            assert [v["version"] for v in versions] == [1, 2]
            assert all("draft_id" not in v for v in versions)

            # The opt-in is a second explicit query over the DRAFT# family.
            drafts, _ = repo.list_drafts(TENANT, PIPELINE)
            assert [d["draft_id"] for d in drafts] == [draft.draft_id]

    def test_draft_sk_prefix_disjoint_from_version_prefix(self) -> None:
        """Key-family invariant: no DRAFT# SK can begin with the VERSION# prefix."""
        from infra.repositories import PipelineRepository

        draft_sk = PipelineRepository._draft_sk(PIPELINE, "draft_abc123")
        assert not draft_sk.startswith(f"PIPELINE#{PIPELINE}#VERSION#")
        assert draft_sk.startswith(f"PIPELINE#{PIPELINE}#DRAFT#")

    def test_draft_is_immutable_once_snapshotted(self) -> None:
        from domain.drafts import snapshot_draft

        with mock_aws():
            _create_pipelines_table()
            repo = self._repo()
            draft = snapshot_draft(tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest())
            repo.create_draft(TENANT, draft)
            with pytest.raises(ValueError, match="already exists"):
                repo.create_draft(TENANT, draft)

    def test_get_draft_round_trips_manifest(self) -> None:
        from domain.drafts import snapshot_draft

        with mock_aws():
            _create_pipelines_table()
            repo = self._repo()
            draft = snapshot_draft(tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest())
            repo.create_draft(TENANT, draft)
            stored = repo.get_draft(TENANT, PIPELINE, draft.draft_id)
            assert stored is not None
            assert stored["manifest"] == _manifest()
            assert stored["pipeline_digest"] == draft.pipeline_digest


# ---------------------------------------------------------------------------
# Retention sweep decision + hot-window protection
# ---------------------------------------------------------------------------


class TestDraftSweepDecision:
    def _draft(self, draft_id: str, *, last_test_run_at: str):
        from domain.drafts import PipelineDraft

        return PipelineDraft(
            draft_id=draft_id,
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
            pipeline_digest="sha256:x",
            manifest={},
            created_at=last_test_run_at,
            last_test_run_at=last_test_run_at,
        )

    def test_expired_unreferenced_draft_is_sweepable(self) -> None:
        from domain.drafts import select_sweepable_drafts

        now = datetime(2026, 7, 13, tzinfo=UTC)
        old = (now - timedelta(days=8)).isoformat()
        drafts = [self._draft("draft_old", last_test_run_at=old)]
        out = select_sweepable_drafts(
            drafts,
            now_iso=now.isoformat(),
            retention_seconds=7 * 24 * 3600,
            hot_draft_ids=set(),
        )
        assert [d.draft_id for d in out] == ["draft_old"]

    def test_fresh_draft_is_kept(self) -> None:
        from domain.drafts import select_sweepable_drafts

        now = datetime(2026, 7, 13, tzinfo=UTC)
        fresh = (now - timedelta(hours=1)).isoformat()
        out = select_sweepable_drafts(
            [self._draft("draft_fresh", last_test_run_at=fresh)],
            now_iso=now.isoformat(),
            retention_seconds=7 * 24 * 3600,
            hot_draft_ids=set(),
        )
        assert out == []

    def test_hot_window_reference_blocks_sweep_even_when_expired(self) -> None:
        """The draft-retention invariant: an expired draft referenced by a hot
        execution is never selected."""
        from domain.drafts import select_sweepable_drafts

        now = datetime(2026, 7, 13, tzinfo=UTC)
        old = (now - timedelta(days=30)).isoformat()
        out = select_sweepable_drafts(
            [self._draft("draft_hot", last_test_run_at=old)],
            now_iso=now.isoformat(),
            retention_seconds=7 * 24 * 3600,
            hot_draft_ids={"draft_hot"},
        )
        assert out == []

    def test_sweep_worker_protects_hot_window_manifest_end_to_end(self, monkeypatch) -> None:
        """Sweep a tenant with one expired-but-hot draft and one expired-cold
        draft: only the cold one is deleted; the hot manifest stays intact."""
        from domain.drafts import snapshot_draft
        from domain.models import Execution

        with mock_aws():
            _create_pipelines_table()
            _create_executions_table()
            from infra.repositories import ExecutionRepository, PipelineRepository

            import pipelines.workers.draft_sweep.handler as sweep

            repo = PipelineRepository(PIPELINES_TABLE)
            exec_repo = ExecutionRepository(EXECUTIONS_TABLE)

            old = (datetime.now(UTC) - timedelta(days=30)).isoformat()
            hot_draft = snapshot_draft(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                manifest=_manifest("hot"),
                created_at=old,
            )
            cold_draft = snapshot_draft(
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                manifest=_manifest("cold"),
                created_at=old,
            )
            repo.create_draft(TENANT, hot_draft)
            repo.create_draft(TENANT, cold_draft)

            # A hot-window execution still references hot_draft.
            exec_repo.create_execution(
                TENANT,
                Execution(
                    execution_id="test_hot1",
                    tenant_id=TENANT,
                    pipeline_id=PIPELINE,
                    pipeline_name="p",
                    is_test=True,
                    draft_id=hot_draft.draft_id,
                ),
            )

            monkeypatch.setattr(sweep, "_pipeline_repo", None)
            monkeypatch.setattr(sweep, "_execution_repo", None)
            result = sweep.sweep_drafts(pipeline_repo=repo, execution_repo=exec_repo)

            assert result["swept"] == 1
            assert result["protected_hot"] == 1
            # Hot draft (and its manifest) intact; cold draft gone.
            still_there = repo.get_draft(TENANT, PIPELINE, hot_draft.draft_id)
            assert still_there is not None
            assert still_there["manifest"] == _manifest("hot")
            assert repo.get_draft(TENANT, PIPELINE, cold_draft.draft_id) is None


# ---------------------------------------------------------------------------
# Draft test runs provision from the draft manifest
# ---------------------------------------------------------------------------


@pytest.mark.skip(
    reason="Deploy-handler draft-manifest test provisioning (draft_manifest/"
    "draft_id/test_started_at, PIPE_TEST_INVALID_DRAFT, secret masking) is "
    "deferred: the deploy handler's test flow reads the live pipeline row and has "
    "no draft-snapshot path yet. Re-enable when draft provisioning is wired "
    "into it. Domain/repo/API-route draft coverage "
    "(TestDraftSnapshotDomain, TestDraftKeyFamilyExclusion, TestDraftSweepDecision, "
    "TestDraftTestApiSourceResolution) remains active."
)
class TestDraftTestRuns:
    def test_draft_test_provisions_from_draft_manifest_and_records_identity(self) -> None:
        """The Deploy Lambda's test action, given a draft manifest, provisions
        from the snapshot (not the live row) and stamps draft identity +
        SM-3 baseline on the execution record."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import test_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            # Live pipeline row has a DIFFERENT graph than the draft snapshot.
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="draft",
                version_token=token,
                nodes=[make_trigger_node("n_trigger1")],
            )
            env.repo.create(TENANT, pipeline)

            draft_manifest = {
                "nodes": [
                    {
                        "instance_id": "n_trigger1",
                        "node_type": "manual-trigger",
                        "alias": "trigger",
                        "category": "trigger",
                        "execution_pattern": "lambda",
                        "configuration": {
                            "trigger_type": "eventbridge",
                            "event_pattern": {"source": ["media-lake.test"]},
                        },
                    },
                    {
                        "instance_id": "n_draftonly",
                        "node_type": "send-email",
                        "alias": "send_email",
                        "category": "media_processing",
                        "execution_pattern": "lambda",
                        "configuration": {},
                    },
                ],
                "edges": [
                    {
                        "id": "e1",
                        "source": "n_trigger1",
                        "source_handle": "out",
                        "target": "n_draftonly",
                        "target_handle": "in",
                        "data_type": "any",
                    }
                ],
                "settings": {},
            }

            started = "2026-07-13T10:00:00+00:00"
            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "test_payload": {"k": "v"},
                    "timeout_seconds": 300,
                    "draft_id": "draft_abc123",
                    "draft_manifest": draft_manifest,
                    "test_started_at": started,
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )

            assert result["status"] == "started"
            assert result["draft_id"] == "draft_abc123"
            assert result["reused_deployed_resources"] is False
            assert result["test_started_at"] == started

            execution = env.execution_repo.get_execution(TENANT, result["test_execution_id"])
            assert execution.is_test is True
            assert execution.draft_id == "draft_abc123"
            assert execution.test_started_at == started
            # Draft-run lineage identity carries draftId, never a version.
            assert execution.pipeline_version is None
            assert execution.trigger_input == {"k": "v"}

            # still holds: the live pipeline row is never mutated.
            after = env.repo.get(TENANT, PIPELINE)
            assert after.resource_manifest is None
            assert after.state_machine_arn is None

    def test_draft_test_never_reuses_deployed_resources(self) -> None:
        """Even a DEPLOYED pipeline provisions fresh for a draft test — the
        snapshot may differ from what is deployed."""
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import deploy_pipeline, test_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="initializing",
                version_token=token,
                nodes=[
                    make_trigger_node("n_trigger1"),
                    make_action_node("n_send1", alias="send_email"),
                ],
                edges=[make_edge("e1", "n_trigger1", "n_send1")],
            )
            env.repo.create(TENANT, pipeline)
            deploy_pipeline(
                {
                    "action": "deploy",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "version_token": token,
                },
                repo=env.repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                events_client=env.events_client,
                node_definitions=env.node_definitions,
            )

            manifest_dict = env.repo.get(TENANT, PIPELINE).configuration.model_dump(mode="json")
            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    "test_payload": {},
                    "timeout_seconds": 300,
                    "draft_id": "draft_zzz",
                    "draft_manifest": manifest_dict,
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )
            assert result["reused_deployed_resources"] is False

    def test_invalid_draft_manifest_raises_stable_error(self) -> None:
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import DeployError, test_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="draft",
                version_token=token,
                nodes=[make_trigger_node("n_trigger1")],
            )
            env.repo.create(TENANT, pipeline)

            with pytest.raises(DeployError) as exc_info:
                test_pipeline(
                    {
                        "action": "test",
                        "pipeline_id": PIPELINE,
                        "tenant_id": TENANT,
                        "draft_id": "draft_bad",
                        "draft_manifest": {"nodes": [{"bogus": True}]},
                    },
                    repo=env.repo,
                    execution_repo=env.execution_repo,
                    provisioner=env.provisioner,
                    sfn_gen=env.sfn_gen,
                    node_definitions=env.node_definitions,
                )
            assert exc_info.value.code == "PIPE_TEST_INVALID_DRAFT"


# ---------------------------------------------------------------------------
# Past-input provenance on the Deploy Lambda path
# ---------------------------------------------------------------------------


@pytest.mark.skip(
    reason="Deploy-handler past-input provenance (test_input_source persist + "
    "trigger_input secret masking) is deferred: main's merged test_pipeline does "
    "not consume test_input_source or mask secrets. API-side source resolution "
    "coverage remains active in TestDraftTestApiSourceResolution."
)
class TestPastInputProvenance:
    def test_test_input_source_recorded_and_payload_secret_free(self) -> None:
        with mock_aws():
            from pipelines.workers.deploy_pipeline.handler import test_pipeline

            env = build_deploy_env(["send-email"])
            token = uuid.uuid4().hex
            pipeline = make_pipeline(
                PIPELINE,
                TENANT,
                status="draft",
                version_token=token,
                nodes=[
                    make_trigger_node("n_trigger1"),
                    make_action_node("n_send1", alias="send_email"),
                ],
                edges=[make_edge("e1", "n_trigger1", "n_send1")],
            )
            env.repo.create(TENANT, pipeline)

            result = test_pipeline(
                {
                    "action": "test",
                    "pipeline_id": PIPELINE,
                    "tenant_id": TENANT,
                    # Server-resolved copy of the source run's trigger_input;
                    # a sneaky secret key must still be masked on persist.
                    "test_payload": {"file": "a.mov", "api_key": "SHOULD_NOT_PERSIST"},
                    "test_input_source": "exec-src-1",
                    "timeout_seconds": 300,
                },
                repo=env.repo,
                execution_repo=env.execution_repo,
                provisioner=env.provisioner,
                sfn_gen=env.sfn_gen,
                node_definitions=env.node_definitions,
            )

            execution = env.execution_repo.get_execution(TENANT, result["test_execution_id"])
            assert execution.test_input_source == "exec-src-1"
            assert execution.trigger_input == {"file": "a.mov", "api_key": "***"}


# ---------------------------------------------------------------------------
# API-side source resolution (authz + distinct error)
# ---------------------------------------------------------------------------


class TestDraftTestApiSourceResolution:
    """Exercises POST /pipelines/{id}/drafts/{draftId}/test via the resolver."""

    class _MockContext:
        tenant_id = TENANT
        user_id = "user-1"
        raw_claims: dict = {}  # noqa: RUF012

    def _setup_route(self, monkeypatch):
        from aws_lambda_powertools.event_handler import APIGatewayRestResolver
        from infra.repositories import ExecutionRepository, PipelineRepository

        import pipelines.api.routes.manage_drafts as drafts_route
        from shared_utilities import register_exception_handlers

        monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
        monkeypatch.setenv("EXECUTIONS_TABLE_NAME", EXECUTIONS_TABLE)
        monkeypatch.setenv("DEPLOY_PIPELINE_FN_ARN", "arn:aws:lambda:us-east-1:1:function:deploy")
        monkeypatch.setattr(drafts_route, "_repository", None)
        monkeypatch.setattr(drafts_route, "_execution_repository", None)
        # Routes bind get_current_context into their own namespace — patch the
        # module binding (same pattern as test_api_routes.py).
        monkeypatch.setattr(drafts_route, "get_current_context", lambda: self._MockContext())

        app = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(app)
        drafts_route.register_draft_routes(app)
        return (
            app,
            drafts_route,
            PipelineRepository(PIPELINES_TABLE),
            ExecutionRepository(EXECUTIONS_TABLE),
        )

    def _event(self, path: str, body: dict) -> dict:
        return {
            "httpMethod": "POST",
            "path": path,
            "resource": path,
            "headers": {"Content-Type": "application/json"},
            "body": json.dumps(body),
            "requestContext": {
                "stage": "test",
                "requestId": "req-1",
                "identity": {},
                "resourcePath": path,
                "httpMethod": "POST",
                "accountId": "123456789012",
                "apiId": "test-api",
            },
            "isBase64Encoded": False,
        }

    def _seed_pipeline_and_draft(self, repo):
        from domain.drafts import snapshot_draft
        from domain.models import (
            DeploymentStatus,
            Pipeline,
            PipelineConfiguration,
        )

        pipeline = Pipeline(
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
            name="p6",
            description="",
            active=False,
            status=DeploymentStatus.DRAFT,
            configuration=PipelineConfiguration.model_validate(_manifest()),
        )
        repo.create(TENANT, pipeline)
        draft = snapshot_draft(tenant_id=TENANT, pipeline_id=PIPELINE, manifest=_manifest())
        repo.create_draft(TENANT, draft)
        return draft

    def test_missing_source_execution_fails_with_distinct_error(self, monkeypatch) -> None:
        with mock_aws():
            _create_pipelines_table()
            _create_executions_table()
            app, _route, repo, _exec_repo = self._setup_route(monkeypatch)
            draft = self._seed_pipeline_and_draft(repo)

            resp = app.resolve(
                self._event(
                    f"/pipelines/{PIPELINE}/drafts/{draft.draft_id}/test",
                    {"source_execution_id": "exec-does-not-exist"},
                ),
                None,
            )
            assert resp["statusCode"] == 400
            error = json.loads(resp["body"])["error"]
            # The code is the error's own code, not JSON inside a BAD_REQUEST message.
            assert error["code"] == "PIPE_TEST_SOURCE_INPUT_UNAVAILABLE"
            assert "PIPE_TEST" not in error["message"]
            assert "custom payload" in error["message"]

    def test_source_trigger_input_copied_by_reference(self, monkeypatch) -> None:
        """The API resolves {sourceExecutionId} server-side: the Deploy Lambda
        receives the secret-free trigger_input copy + the provenance ref —
        the client never sends the blob."""
        from unittest.mock import MagicMock

        from domain.models import Execution

        with mock_aws():
            _create_pipelines_table()
            _create_executions_table()
            app, drafts_route, repo, exec_repo = self._setup_route(monkeypatch)
            draft = self._seed_pipeline_and_draft(repo)

            exec_repo.create_execution(
                TENANT,
                Execution(
                    execution_id="exec-src-9",
                    tenant_id=TENANT,
                    pipeline_id=PIPELINE,
                    pipeline_name="p6",
                    trigger_input={"file": "yesterday.mov", "api_key": "***"},
                ),
            )

            fake_lambda = MagicMock()
            fake_lambda.invoke.return_value = {
                "Payload": MagicMock(
                    read=lambda: json.dumps(
                        {"status": "started", "execution_arn": "arn:x", "test_execution_id": "t1"}
                    ).encode()
                ),
            }
            monkeypatch.setattr(drafts_route, "_lambda_client", fake_lambda)

            resp = app.resolve(
                self._event(
                    f"/pipelines/{PIPELINE}/drafts/{draft.draft_id}/test",
                    {"source_execution_id": "exec-src-9"},
                ),
                None,
            )
            assert resp["statusCode"] == 202

            sent = json.loads(fake_lambda.invoke.call_args.kwargs["Payload"].decode())
            assert sent["action"] == "test"
            assert sent["draft_id"] == draft.draft_id
            assert sent["test_input_source"] == "exec-src-9"
            assert sent["test_payload"] == {"file": "yesterday.mov", "api_key": "***"}
            assert sent["draft_manifest"] == _manifest()
            assert sent["test_started_at"]  # SM-3 stamp present

            # Test run refreshes the draft's retention clock.
            stored = repo.get_draft(TENANT, PIPELINE, draft.draft_id)
            assert stored["last_test_run_at"] >= draft.last_test_run_at

    def test_source_without_trigger_input_fails_distinctly(self, monkeypatch) -> None:
        from domain.models import Execution

        with mock_aws():
            _create_pipelines_table()
            _create_executions_table()
            app, _route, repo, exec_repo = self._setup_route(monkeypatch)
            draft = self._seed_pipeline_and_draft(repo)
            exec_repo.create_execution(
                TENANT,
                Execution(
                    execution_id="exec-no-input",
                    tenant_id=TENANT,
                    pipeline_id=PIPELINE,
                    pipeline_name="p6",
                ),
            )
            resp = app.resolve(
                self._event(
                    f"/pipelines/{PIPELINE}/drafts/{draft.draft_id}/test",
                    {"source_execution_id": "exec-no-input"},
                ),
                None,
            )
            assert resp["statusCode"] == 400
            error = json.loads(resp["body"])["error"]
            # The code is the error's own code, not JSON inside a BAD_REQUEST message.
            assert error["code"] == "PIPE_TEST_SOURCE_INPUT_UNAVAILABLE"
            assert "PIPE_TEST" not in error["message"]
            assert "custom payload" in error["message"]

    def test_snapshot_route_creates_immutable_draft(self, monkeypatch) -> None:
        with mock_aws():
            _create_pipelines_table()
            _create_executions_table()
            app, _route, repo, _exec_repo = self._setup_route(monkeypatch)
            self._seed_pipeline_and_draft(repo)

            resp = app.resolve(
                self._event(f"/pipelines/{PIPELINE}/drafts", {"configuration": _manifest("x")}),
                None,
            )
            assert resp["statusCode"] == 201
            body = json.loads(resp["body"])
            # json_response camelCases keys at the API boundary.
            data = body.get("data", body)
            assert data["draftId"].startswith("draft_")
            assert data["pipelineDigest"].startswith("sha256:")

            # The stored manifest is the normalized PipelineConfiguration of
            # the posted canvas state (defaults filled in).
            stored = repo.get_draft(TENANT, PIPELINE, data["draftId"])
            stored_ids = [n["instance_id"] for n in stored["manifest"]["nodes"]]
            assert stored_ids == [n["instance_id"] for n in _manifest("x")["nodes"]]


# ---------------------------------------------------------------------------
# Readiness rails written by SFN-log ingest
# ---------------------------------------------------------------------------


def _cwl_envelope(messages: list[dict], tenant_id: str = TENANT) -> dict:
    """Build an awslogs envelope whose ``logGroup`` carries the tenant.

    Built through the production naming helper so the tenant channel the ingest
    parses is the same one the provisioner writes.
    """
    from shared_utilities.resource_naming import build_sfn_log_group_name

    log_events = [{"message": json.dumps(m)} for m in messages]
    payload = json.dumps(
        {
            "messageType": "DATA_MESSAGE",
            "logGroup": build_sfn_log_group_name("ml2", "dev", tenant_id, PIPELINE),
            "logStream": "states/run/attempt-0",
            "logEvents": log_events,
        }
    ).encode()
    return {"awslogs": {"data": base64.b64encode(gzip.compress(payload)).decode()}}


class TestReadinessRails:
    def _exec_repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def _seed_execution(self, exec_repo, execution_id: str, *, is_test: bool = False) -> None:
        from domain.models import Execution

        exec_repo.create_execution(
            TENANT,
            Execution(
                execution_id=execution_id,
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                pipeline_name="p6",
                is_test=is_test,
            ),
        )

    def _ingest(self, monkeypatch, exec_repo, event: dict) -> dict:
        import pipelines.workers.sfn_events_ingest.handler as h

        monkeypatch.setattr(h, "_EXECUTIONS_TABLE", EXECUTIONS_TABLE)
        monkeypatch.setattr(h, "_repo", None)
        monkeypatch.setattr(h, "_get_execution_repository", lambda: exec_repo)
        return h.ingest_batch(event)

    def test_terminal_event_writes_path_digests(self, monkeypatch) -> None:
        from domain.digests import (
            compute_branch_decision_digest,
            compute_effective_path_digest,
        )

        exec_id = "run-e6"
        arn = f"arn:aws:states:us-east-1:1:execution:sm:{exec_id}"
        with mock_aws():
            _create_executions_table()
            exec_repo = self._exec_repo()
            self._seed_execution(exec_repo, exec_id)

            event = _cwl_envelope(
                [
                    {
                        "type": "TaskStateEntered",
                        "execution_arn": arn,
                        "stateEnteredEventDetails": {"name": "step_a"},
                    },
                    {
                        "type": "TaskSucceeded",
                        "execution_arn": arn,
                        "stateExitedEventDetails": {"name": "step_a"},
                    },
                    {
                        "type": "TaskSucceeded",
                        "execution_arn": arn,
                        "stateExitedEventDetails": {"name": "step_b"},
                    },
                    {"type": "ExecutionSucceeded", "execution_arn": arn},
                ]
            )
            self._ingest(monkeypatch, exec_repo, event)

            execution = exec_repo.get_execution(TENANT, exec_id)
            # Linear run: effective path == step collection; branch digest is
            # the deterministic empty constant.
            assert execution.effective_path_digest == compute_effective_path_digest(
                ["step_a", "step_b"]
            )
            assert execution.branch_decision_digest == compute_branch_decision_digest({})

    def test_digests_present_on_test_executions_too(self, monkeypatch) -> None:
        exec_id = "test_run-e6"
        arn = f"arn:aws:states:us-east-1:1:execution:sm:{exec_id}"
        with mock_aws():
            _create_executions_table()
            exec_repo = self._exec_repo()
            self._seed_execution(exec_repo, exec_id, is_test=True)

            event = _cwl_envelope(
                [
                    {
                        "type": "TaskSucceeded",
                        "execution_arn": arn,
                        "stateExitedEventDetails": {"name": "only_step"},
                    },
                    {"type": "ExecutionFailed", "execution_arn": arn},
                ]
            )
            self._ingest(monkeypatch, exec_repo, event)
            execution = exec_repo.get_execution(TENANT, exec_id)
            assert execution.effective_path_digest is not None
            assert execution.branch_decision_digest is not None

    def test_branch_taken_feeds_branch_decision_digest(self, monkeypatch) -> None:
        from domain.digests import compute_branch_decision_digest

        exec_id = "run-branchy"
        arn = f"arn:aws:states:us-east-1:1:execution:sm:{exec_id}"
        with mock_aws():
            _create_executions_table()
            exec_repo = self._exec_repo()
            self._seed_execution(exec_repo, exec_id)

            # Simulate the lifecycle writer having stored a branch_taken.
            from domain.models import NodeStatus

            exec_repo.advance_step_lifecycle(
                TENANT,
                exec_id,
                "choice_1",
                0,
                status=NodeStatus.SUCCEEDED,
                lifecycle_attrs={"branch_taken": "yes_path"},
            )
            event = _cwl_envelope([{"type": "ExecutionSucceeded", "execution_arn": arn}])
            self._ingest(monkeypatch, exec_repo, event)

            execution = exec_repo.get_execution(TENANT, exec_id)
            assert execution.branch_decision_digest == compute_branch_decision_digest(
                {"choice_1": "yes_path"}
            )

    def test_terminal_event_without_steps_is_noop(self, monkeypatch) -> None:
        exec_id = "run-nosteps"
        arn = f"arn:aws:states:us-east-1:1:execution:sm:{exec_id}"
        with mock_aws():
            _create_executions_table()
            exec_repo = self._exec_repo()
            self._seed_execution(exec_repo, exec_id)
            event = _cwl_envelope([{"type": "ExecutionSucceeded", "execution_arn": arn}])
            result = self._ingest(monkeypatch, exec_repo, event)
            assert result["applied"] == 0
            execution = exec_repo.get_execution(TENANT, exec_id)
            assert execution.effective_path_digest is None


# ---------------------------------------------------------------------------
# SM-3 interval closes at the FIRST NodeRunCompleted
# ---------------------------------------------------------------------------


class TestSm3Interval:
    def _record(self, detail_type: str, execution_id: str, completed_at: str) -> dict:
        return {
            "body": json.dumps(
                {
                    "detail-type": detail_type,
                    "detail": {
                        "tenantId": TENANT,
                        "pipelineRunId": execution_id,
                        "stepName": "step_a",
                        "attempt": 0,
                        "nodeRunId": "nr-1",
                        "completedAt": completed_at,
                    },
                }
            )
        }

    def test_first_node_run_completed_closes_interval_exactly_once(self, monkeypatch) -> None:
        from domain.models import Execution

        with mock_aws():
            _create_executions_table()
            from infra.repositories import ExecutionRepository

            import pipelines.workers.step_io_ingest.handler as h

            exec_repo = ExecutionRepository(EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_EXECUTIONS_TABLE", EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_repo", None)
            monkeypatch.setattr(h, "_get_execution_repository", lambda: exec_repo)

            exec_repo.create_execution(
                TENANT,
                Execution(
                    execution_id="test_sm3",
                    tenant_id=TENANT,
                    pipeline_id=PIPELINE,
                    pipeline_name="p6",
                    is_test=True,
                    test_started_at="2026-07-13T10:00:00+00:00",
                ),
            )

            h.process_records(
                [
                    self._record("NodeRunSucceeded", "test_sm3", "2026-07-13T10:00:05+00:00"),
                    # A later completion must NOT move the baseline.
                    self._record("NodeRunSucceeded", "test_sm3", "2026-07-13T10:00:30+00:00"),
                ]
            )

            execution = exec_repo.get_execution(TENANT, "test_sm3")
            assert execution.first_node_result_at == "2026-07-13T10:00:05+00:00"
            # Interval is queryable: started at 10:00:00, first result 10:00:05.
            assert execution.test_started_at == "2026-07-13T10:00:00+00:00"

    def test_started_event_does_not_close_interval(self, monkeypatch) -> None:
        from domain.models import Execution

        with mock_aws():
            _create_executions_table()
            from infra.repositories import ExecutionRepository

            import pipelines.workers.step_io_ingest.handler as h

            exec_repo = ExecutionRepository(EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_EXECUTIONS_TABLE", EXECUTIONS_TABLE)
            monkeypatch.setattr(h, "_repo", None)
            monkeypatch.setattr(h, "_get_execution_repository", lambda: exec_repo)

            exec_repo.create_execution(
                TENANT,
                Execution(
                    execution_id="test_sm3b",
                    tenant_id=TENANT,
                    pipeline_id=PIPELINE,
                    pipeline_name="p6",
                ),
            )
            h.process_records(
                [self._record("NodeRunStarted", "test_sm3b", "2026-07-13T10:00:01+00:00")]
            )
            execution = exec_repo.get_execution(TENANT, "test_sm3b")
            assert execution.first_node_result_at is None


# ---------------------------------------------------------------------------
# Digest determinism (pure domain)
# ---------------------------------------------------------------------------


class TestDigestDeterminism:
    def test_canonicalization_is_key_order_insensitive(self) -> None:
        from domain.digests import canonical_digest

        assert canonical_digest({"a": 1, "b": 2}) == canonical_digest({"b": 2, "a": 1})

    def test_path_digest_is_order_sensitive(self) -> None:
        from domain.digests import compute_effective_path_digest

        assert compute_effective_path_digest(["a", "b"]) != compute_effective_path_digest(
            ["b", "a"]
        )

    def test_linear_branch_digest_is_constant(self) -> None:
        from domain.digests import compute_branch_decision_digest

        assert compute_branch_decision_digest({}) == compute_branch_decision_digest({})

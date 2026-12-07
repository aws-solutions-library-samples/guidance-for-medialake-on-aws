"""Per-step document-list route + the shared media classifier.

Covers:
* ``domain.media_kinds.classify`` — content-type-first classification with an
  extension fallback, and ``other`` (never a wrong viewer) for the unknown case.
* the generic documents route
  (``GET /pipelines/{id}/executions/{id}/steps/{id}/artifacts``): manifest-first
  enumeration, absence-means-omitted, inline vs presigned delivery, the
  execution-prefix scope guard, retention and reuse states, and opt-in
  discovery.
"""

from __future__ import annotations

import json

import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

import boto3
from domain.media_kinds import classify, is_media
from domain.models import NodeStatus, StepExecution

from pipelines.api.routes.step_artifacts import (
    build_upstream,
    document_label,
    in_execution_scope,
    parse_s3_uri,
    role_sort_key,
    step_alias,
)

PIPELINES_TABLE = "test-pipelines"
EXECUTIONS_TABLE = "test-executions"
DATA_BUCKET = "test-pipeline-data"
TENANT_ID = "tenant-test"
USER_ID = "user-test"
PIPELINE_ID = "pipe-1"
EXECUTION_ID = "exec-1"
INSTANCE_ID = "n_abc12345"
STEP_NAME = "StepA"
SCOPE = f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"
NODE_PREFIX = f"{SCOPE}nodes/{INSTANCE_ID}/"


# ===========================================================================
# Media classifier (pure)
# ===========================================================================


class TestClassify:
    @pytest.mark.parametrize(
        ("content_type", "expected"),
        [
            ("image/png", "image"),
            ("image/webp", "image"),
            ("video/mp4", "video"),
            ("video/quicktime", "video"),
            ("audio/mpeg", "audio"),
            ("audio/flac", "audio"),
            ("application/json", "structured"),
            ("application/ld+json", "structured"),
            ("text/plain", "text"),
            ("text/vtt", "text"),
            ("application/pdf", "other"),
            ("application/zip", "other"),
        ],
    )
    def test_content_type_wins(self, content_type, expected):
        assert classify(content_type, "whatever.bin") == expected

    def test_content_type_parameters_are_ignored(self):
        assert classify("text/plain; charset=utf-8", None) == "text"

    def test_octet_stream_defers_to_the_filename(self):
        """The middleware's honest "unknown binary" default must not win over a
        filename that actually identifies the artifact."""
        assert classify("application/octet-stream", "clip.mp4") == "video"
        assert classify("application/octet-stream", "voice.wav") == "audio"

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("a/b/thumb.PNG", "image"),
            ("a/b/frame.exr", "image"),
            ("a/b/proxy.mkv", "video"),
            ("a/b/stem.opus", "audio"),
            ("a/b/out.json", "structured"),
            ("a/b/out.jsonl", "structured"),
            ("a/b/transcript.txt", "text"),
            ("a/b/subs.srt", "text"),
            ("a/b/archive.tar.gz", "other"),
            ("a/b/no-extension", "other"),
        ],
    )
    def test_extension_fallback(self, key, expected):
        assert classify(None, key) == expected

    def test_nothing_known_is_other_not_a_guess(self):
        assert classify(None, None) == "other"

    def test_audio_is_recognised_at_all(self):
        """Audio previously had no extension list, no preview type and no
        handle mapping anywhere — an audio node showed nothing."""
        assert classify("audio/wav", None) == "audio"
        assert is_media("audio") is True

    def test_is_media_excludes_documents(self):
        assert is_media("structured") is False
        assert is_media("text") is False
        assert is_media("other") is False


# ===========================================================================
# Scope guard + presentation helpers (pure)
# ===========================================================================


class TestParseS3Uri:
    def test_splits_bucket_and_key(self):
        assert parse_s3_uri("s3://b/a/c.json") == ("b", "a/c.json")

    @pytest.mark.parametrize("uri", ["", "b/a/c.json", "https://b/a", "s3://b", "s3://b/"])
    def test_rejects_malformed(self, uri):
        assert parse_s3_uri(uri) is None


class TestInExecutionScope:
    """Recorded URIs are still validated — the route must never become a way to
    read an arbitrary key by writing one into an event (property)."""

    def test_in_scope_uri_passes(self):
        assert in_execution_scope(
            f"s3://{DATA_BUCKET}/{NODE_PREFIX}output.json", DATA_BUCKET, SCOPE
        )

    def test_other_execution_is_rejected(self):
        other = f"executions/{TENANT_ID}/{PIPELINE_ID}/exec-OTHER/nodes/x/output.json"
        assert not in_execution_scope(f"s3://{DATA_BUCKET}/{other}", DATA_BUCKET, SCOPE)

    def test_other_tenant_is_rejected(self):
        other = f"executions/tenant-EVIL/{PIPELINE_ID}/{EXECUTION_ID}/nodes/x/output.json"
        assert not in_execution_scope(f"s3://{DATA_BUCKET}/{other}", DATA_BUCKET, SCOPE)

    def test_other_bucket_is_rejected(self):
        assert not in_execution_scope(
            f"s3://some-other-bucket/{NODE_PREFIX}output.json", DATA_BUCKET, SCOPE
        )

    def test_traversal_is_rejected(self):
        assert not in_execution_scope(
            f"s3://{DATA_BUCKET}/{SCOPE}../../secrets.json", DATA_BUCKET, SCOPE
        )

    def test_malformed_uri_is_rejected(self):
        assert not in_execution_scope("not-a-uri", DATA_BUCKET, SCOPE)


class TestRoleOrdering:
    def test_known_roles_sort_in_presentation_order(self):
        roles = ["artifact", "error", "calls", "output", "input", "config"]
        assert sorted(roles, key=role_sort_key) == [
            "input",
            "output",
            "config",
            "calls",
            "error",
            "artifact",
        ]

    def test_unknown_role_sorts_last_but_is_kept(self):
        """A role added by a future middleware version must still appear."""
        roles = ["future_role", "output"]
        assert sorted(roles, key=role_sort_key) == ["output", "future_role"]


class TestDocumentLabel:
    def test_known_role_label(self):
        assert document_label("step_manifest") == "Step manifest"

    def test_artifact_uses_its_own_name(self):
        assert document_label("artifact", "proxy_video") == "proxy_video"

    def test_unknown_role_is_humanised(self):
        assert document_label("some_new_role") == "Some new role"


class TestBuildUpstream:
    """A downstream node has no input document — its input IS the upstream
    outputs, so linking to them is the honest representation."""

    CONFIG = {
        "nodes": [
            {"instanceId": "n_a", "alias": "ingest"},
            {"instanceId": "n_b", "alias": "analyze"},
            {"instanceId": "n_c", "alias": "publish"},
        ],
        "edges": [
            {"source": "n_a", "target": "n_c"},
            {"source": "n_b", "target": "n_c"},
            {"source": "n_a", "target": "n_b"},
        ],
    }

    def _step(self, instance_id: str | None) -> StepExecution:
        return StepExecution(
            execution_id=EXECUTION_ID,
            tenant_id=TENANT_ID,
            step_name="s",
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            node_instance_id=instance_id,
        )

    def test_fan_in_lists_every_contributing_step(self):
        upstream = build_upstream(self._step("n_c"), self.CONFIG)
        assert [u["alias"] for u in upstream] == ["ingest", "analyze"]

    def test_entry_node_has_no_upstream(self):
        assert build_upstream(self._step("n_a"), self.CONFIG) == []

    def test_no_configuration_is_empty(self):
        assert build_upstream(self._step("n_c"), None) == []

    def test_no_instance_id_is_empty(self):
        assert build_upstream(self._step(None), self.CONFIG) == []

    def test_own_alias_is_the_one_references_use(self):
        assert step_alias(self._step("n_c"), self.CONFIG) == "publish"

    def _named(self, step_name: str) -> StepExecution:
        return StepExecution(
            execution_id=EXECUTION_ID,
            tenant_id=TENANT_ID,
            step_name=step_name,
            attempt=0,
            status=NodeStatus.SUCCEEDED,
            node_instance_id=None,
        )

    def test_own_alias_unknown_without_definition_or_match(self):
        assert step_alias(self._step("n_c"), None) is None
        assert step_alias(self._step(None), self.CONFIG) is None  # step name "s" matches no node
        assert step_alias(self._step("n_missing"), self.CONFIG) is None

    def test_row_without_instance_id_is_matched_by_state_name(self):
        # The compiler names a state by alias, or by instance id on a collision.
        assert step_alias(self._named("publish"), self.CONFIG) == "publish"
        assert step_alias(self._named("n_b"), self.CONFIG) == "analyze"
        assert [u["alias"] for u in build_upstream(self._named("publish"), self.CONFIG)] == [
            "ingest",
            "analyze",
        ]


# ===========================================================================
# Route (moto S3 + DynamoDB)
# ===========================================================================


def _create_tables():
    dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
    for table in (PIPELINES_TABLE, EXECUTIONS_TABLE):
        kwargs = {
            "TableName": table,
            "KeySchema": [
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        }
        if table == PIPELINES_TABLE:
            kwargs["AttributeDefinitions"] += [
                {"AttributeName": "GSI2PK", "AttributeType": "S"},
                {"AttributeName": "GSI2SK", "AttributeType": "S"},
            ]
            kwargs["GlobalSecondaryIndexes"] = [
                {
                    "IndexName": "GSI2",
                    "KeySchema": [
                        {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ]
        dynamodb.create_table(**kwargs)
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=DATA_BUCKET)


def _set_context():
    from shared_utilities.request_context import RequestContext, set_request_context

    ctx = RequestContext(tenant_id=TENANT_ID, user_id=USER_ID)
    ctx.role = "admin"
    set_request_context(ctx)


def _clear_context():
    from shared_utilities.request_context import clear_request_context

    clear_request_context()


def _seed_pipeline(pipeline_id: str = PIPELINE_ID):
    from domain.models import (
        DeploymentStatus,
        EdgeConfig,
        ExecutionPattern,
        NodeCategory,
        NodeConfig,
        Pipeline,
        PipelineConfiguration,
        PipelineSettings,
    )
    from infra.repositories import PipelineRepository

    nodes = [
        NodeConfig(
            instance_id="n_upstream",
            node_type="ingest",
            alias="ingest",
            category=NodeCategory.MEDIA_PROCESSING,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        ),
        NodeConfig(
            instance_id=INSTANCE_ID,
            node_type="analyze-text",
            alias=STEP_NAME,
            category=NodeCategory.CONTENT_ANALYSIS,
            execution_pattern=ExecutionPattern.LAMBDA,
            configuration={},
        ),
    ]
    edges = [
        EdgeConfig(
            id="e1",
            source="n_upstream",
            source_handle="out",
            target=INSTANCE_ID,
            target_handle="in",
            data_type="any",
        )
    ]
    repo = PipelineRepository(PIPELINES_TABLE)
    repo.create(
        TENANT_ID,
        Pipeline(
            pipeline_id=pipeline_id,
            tenant_id=TENANT_ID,
            name=f"pipeline-{pipeline_id}",
            description="Test pipeline",
            active=True,
            status=DeploymentStatus.DEPLOYED,
            configuration=PipelineConfiguration(
                nodes=nodes, edges=edges, settings=PipelineSettings()
            ),
            created_by=USER_ID,
        ),
    )


def _seed_execution(execution_id: str = EXECUTION_ID, pipeline_id: str = PIPELINE_ID):
    from domain.models import Execution, ExecutionStatus
    from infra.repositories import ExecutionRepository

    ExecutionRepository(EXECUTIONS_TABLE).create_execution(
        TENANT_ID,
        Execution(
            execution_id=execution_id,
            tenant_id=TENANT_ID,
            pipeline_id=pipeline_id,
            pipeline_name="p",
            status=ExecutionStatus.SUCCEEDED,
            start_time="2026-07-28T00:00:00Z",
        ),
    )


def _put(key: str, body: bytes, content_type: str = "application/octet-stream") -> str:
    boto3.client("s3", region_name="us-east-1").put_object(
        Bucket=DATA_BUCKET, Key=key, Body=body, ContentType=content_type
    )
    return f"s3://{DATA_BUCKET}/{key}"


def _seed_step(
    *,
    document_uris: dict[str, str] | None = None,
    artifacts: list[dict] | None = None,
    attempt: int = 0,
    reused: bool = False,
    reused_from_execution_id: str | None = None,
):
    from infra.repositories import ExecutionRepository

    ExecutionRepository(EXECUTIONS_TABLE).put_step_execution(
        TENANT_ID,
        StepExecution(
            execution_id=EXECUTION_ID,
            tenant_id=TENANT_ID,
            step_name=STEP_NAME,
            attempt=attempt,
            status=NodeStatus.SUCCEEDED,
            node_instance_id=INSTANCE_ID,
            document_uris=document_uris,
            artifacts=artifacts,
            reused=reused,
            reused_from_execution_id=reused_from_execution_id,
        ),
    )


def _make_event(step_id: str = STEP_NAME, query: dict | None = None) -> dict:
    path = f"/pipelines/{PIPELINE_ID}/executions/{EXECUTION_ID}/steps/{step_id}/artifacts"
    return {
        "httpMethod": "GET",
        "path": path,
        "resource": path,
        "pathParameters": {
            "pipelineId": PIPELINE_ID,
            "executionId": EXECUTION_ID,
            "stepId": step_id,
        },
        "queryStringParameters": query,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {},
            "resourcePath": path,
            "httpMethod": "GET",
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


@pytest.fixture
def artifacts_app(monkeypatch):
    if not HAS_MOTO:
        pytest.skip("moto not installed")
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("EXECUTIONS_TABLE_NAME", EXECUTIONS_TABLE)
    monkeypatch.setenv("PIPELINE_DATA_BUCKET", DATA_BUCKET)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_tables()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.step_artifacts as sa
        from pipelines.api.routes.step_artifacts import register_step_artifacts_route
        from shared_utilities import register_exception_handlers

        sa._exec_repository = None
        sa._pipe_repository = None
        sa._s3_client = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_step_artifacts_route(resolver)

        yield resolver, sa

        sa._exec_repository = None
        sa._pipe_repository = None
        sa._s3_client = None
        _clear_context()


def _resolve(resolver, event):
    _set_context()
    response = resolver.resolve(event, {})
    body = response.get("body") or "{}"
    return {
        "statusCode": response.get("statusCode", 200),
        "body": json.loads(body) if isinstance(body, str) else body,
    }


def _docs_by_role(data: dict) -> dict[str, dict]:
    return {doc["role"]: doc for doc in data["documents"]}


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestStepArtifactsRoute:
    def test_returns_recorded_documents_with_kinds(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        output_uri = _put(
            f"{NODE_PREFIX}output.json",
            json.dumps({"data": {"transcript_text": "hello"}}).encode(),
            "application/json",
        )
        config_uri = _put(
            f"{NODE_PREFIX}resolved-config.json",
            json.dumps({"token": "secret://api/key"}).encode(),
            "application/json",
        )
        _seed_step(document_uris={"output": output_uri, "config": config_uri})

        result = _resolve(resolver, _make_event())
        assert result["statusCode"] == 200
        data = result["body"]["data"]
        assert data["stepName"] == STEP_NAME
        assert data["retained"] is True

        docs = _docs_by_role(data)
        assert docs["output"]["kind"] == "structured"
        assert docs["config"]["kind"] == "structured"
        # Presentation order: output before config.
        assert [d["role"] for d in data["documents"]] == ["output", "config"]

    def test_inline_json_keys_round_trip_verbatim(self, artifacts_app):
        """The node's own document keys are user data, not API fields — the
        response boundary must not camelCase them."""
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        uri = _put(
            f"{NODE_PREFIX}output.json",
            json.dumps({"data": {"transcript_text": "hi", "word_count": 2}}).encode(),
            "application/json",
        )
        _seed_step(document_uris={"output": uri})

        data = _resolve(resolver, _make_event())["body"]["data"]
        inline = _docs_by_role(data)["output"]["inline"]
        assert inline == {"data": {"transcript_text": "hi", "word_count": 2}}

    def test_absent_document_is_omitted_not_null(self, artifacts_app):
        """Absence is the signal the reader uses to omit a whole view."""
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        output_uri = _put(f"{NODE_PREFIX}output.json", b"{}", "application/json")
        _seed_step(
            document_uris={
                "output": output_uri,
                # Recorded but never written (or already reaped).
                "input": f"s3://{DATA_BUCKET}/{NODE_PREFIX}input.json",
            }
        )

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert set(_docs_by_role(data)) == {"output"}

    def test_media_artifact_is_presigned_with_its_real_kind(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        uri = _put(f"{NODE_PREFIX}artifacts/proxy.mp4", b"fake-mp4", "video/mp4")
        _seed_step(
            artifacts=[
                {
                    "name": "proxy_video",
                    "role": "artifact",
                    "s3_uri": uri,
                    "content_type": "video/mp4",
                    "size_bytes": 8,
                }
            ]
        )

        data = _resolve(resolver, _make_event())["body"]["data"]
        artifact = _docs_by_role(data)["artifact"]
        assert artifact["kind"] == "video"
        assert artifact["label"] == "proxy_video"
        assert artifact["contentType"] == "video/mp4"
        assert "url" in artifact and artifact["expiresIn"] > 0
        # Media is delivered by reference, never inlined.
        assert "inline" not in artifact

    def test_text_artifact_is_inlined(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        uri = _put(f"{NODE_PREFIX}artifacts/transcript.txt", b"line one\nline two", "text/plain")
        _seed_step(artifacts=[{"name": "transcript.txt", "s3_uri": uri}])

        data = _resolve(resolver, _make_event())["body"]["data"]
        artifact = _docs_by_role(data)["artifact"]
        assert artifact["kind"] == "text"
        assert artifact["inline"] == "line one\nline two"

    def test_oversize_document_is_presigned_not_inlined(self, artifacts_app, monkeypatch):
        resolver, _ = artifacts_app
        monkeypatch.setenv("PREVIEW_INLINE_MAX_BYTES", "10")
        _seed_pipeline()
        _seed_execution()
        uri = _put(
            f"{NODE_PREFIX}output.json",
            json.dumps({"padding": "x" * 100}).encode(),
            "application/json",
        )
        _seed_step(document_uris={"output": uri})

        doc = _docs_by_role(_resolve(resolver, _make_event())["body"]["data"])["output"]
        assert "inline" not in doc
        assert "url" in doc

    def test_calls_document_is_inlined_past_the_preview_cap(self, artifacts_app, monkeypatch):
        """The Calls tab reads calls.json as a list; it must not become a download."""
        resolver, _ = artifacts_app
        monkeypatch.setenv("PREVIEW_INLINE_MAX_BYTES", "10")
        _seed_pipeline()
        _seed_execution()
        body = {"schema": "medialake.calls/1", "calls": [{"kind": "models", "response": "x" * 100}]}
        uri = _put(f"{NODE_PREFIX}calls.json", json.dumps(body).encode(), "application/json")
        _seed_step(document_uris={"calls": uri})

        doc = _docs_by_role(_resolve(resolver, _make_event())["body"]["data"])["calls"]
        assert doc["label"] == "Calls"
        assert doc["inline"]["calls"][0]["kind"] == "models"

    def test_json_typed_but_unparseable_falls_back_to_text(self, artifacts_app):
        """Claiming a structured view the client cannot build would be a lie."""
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        uri = _put(f"{NODE_PREFIX}output.json", b"not json at all", "application/json")
        _seed_step(document_uris={"output": uri})

        doc = _docs_by_role(_resolve(resolver, _make_event())["body"]["data"])["output"]
        assert doc["kind"] == "text"
        assert doc["inline"] == "not json at all"

    def test_out_of_scope_recorded_uri_is_never_served(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        # A real object, but under a DIFFERENT execution's prefix.
        foreign = _put(
            f"executions/{TENANT_ID}/{PIPELINE_ID}/exec-OTHER/nodes/x/output.json",
            b"{}",
            "application/json",
        )
        _seed_step(document_uris={"output": foreign})

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert data["documents"] == []

    def test_retention_state_when_nothing_resolves(self, artifacts_app):
        """Recorded documents that no longer exist → retained: false, so an
        empty list is not misread as "this step produced nothing"."""
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        _seed_step(document_uris={"output": f"s3://{DATA_BUCKET}/{NODE_PREFIX}output.json"})

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert data["documents"] == []
        assert data["retained"] is False

    def test_step_that_recorded_nothing_is_still_retained(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        _seed_step()

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert data["documents"] == []
        assert data["retained"] is True

    def test_reuse_provenance_is_reported(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        _seed_step(reused=True, reused_from_execution_id="exec-original")

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert data["reused"] is True
        assert data["reusedFromExecutionId"] == "exec-original"

    def test_upstream_links_are_returned(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        _seed_step()

        data = _resolve(resolver, _make_event())["body"]["data"]
        assert data["upstream"] == [{"alias": "ingest", "stepName": "ingest"}]
        # Its own alias, so the inspector can offer `{{nodes.<alias>.output.…}}`.
        assert data["alias"] == STEP_NAME

    def test_discovery_finds_unrecorded_objects(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        recorded = _put(f"{NODE_PREFIX}output.json", b"{}", "application/json")
        _put(f"{NODE_PREFIX}artifacts/stray.png", b"img", "image/png")
        _seed_step(document_uris={"output": recorded})

        without = _resolve(resolver, _make_event())["body"]["data"]
        assert len(without["documents"]) == 1

        with_discovery = _resolve(resolver, _make_event(query={"discover": "true"}))["body"]["data"]
        kinds = {doc["kind"] for doc in with_discovery["documents"]}
        assert "image" in kinds

    def test_a_discovered_calls_json_is_the_calls_document(self, artifacts_app):
        """agent-task writes calls.json without reporting it; it must open as Calls."""
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        recorded = _put(f"{NODE_PREFIX}output.json", b"{}", "application/json")
        _put(f"{NODE_PREFIX}calls.json", json.dumps({"calls": []}).encode(), "application/json")
        _seed_step(document_uris={"output": recorded})

        data = _resolve(resolver, _make_event(query={"discover": "true"}))["body"]["data"]
        assert "calls" in _docs_by_role(data)

    def test_specific_attempt_is_served(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        first = _put(f"{NODE_PREFIX}output.json", b'{"attempt":0}', "application/json")
        _seed_step(document_uris={"output": first}, attempt=0)
        _seed_step(attempt=1)

        latest = _resolve(resolver, _make_event())["body"]["data"]
        assert latest["attempt"] == 1
        assert latest["documents"] == []

        older = _resolve(resolver, _make_event(query={"attempt": "0"}))["body"]["data"]
        assert older["attempt"] == 0
        assert len(older["documents"]) == 1

    def test_unknown_step_404(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        _seed_step()
        assert _resolve(resolver, _make_event(step_id="NoSuchStep"))["statusCode"] == 404

    def test_traversal_step_id_is_rejected(self, artifacts_app):
        """A single-segment id that is not a state name is rejected before any
        key is built; a multi-segment one never matches the route at all."""
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution()
        _seed_step()
        assert _resolve(resolver, _make_event(step_id=".."))["statusCode"] in (400, 422)
        assert _resolve(resolver, _make_event(step_id="../../etc"))["statusCode"] == 404

    def test_cross_pipeline_execution_404(self, artifacts_app):
        """Authorization is per-pipeline, so a foreign execution id must 404."""
        resolver, _ = artifacts_app
        _seed_pipeline()
        _seed_execution(pipeline_id="pipe-OTHER")
        _seed_step()
        assert _resolve(resolver, _make_event())["statusCode"] == 404

    def test_unknown_pipeline_404(self, artifacts_app):
        resolver, _ = artifacts_app
        _seed_execution()
        assert _resolve(resolver, _make_event())["statusCode"] == 404


# ---------------------------------------------------------------------------
# An unreadable document must not take down the whole list
# ---------------------------------------------------------------------------
# Found in a deployed environment: the pipeline-data bucket is SSE-KMS encrypted
# and the API Lambda had s3:GetObject but NOT kms:Decrypt, so inlining raised
# AccessDenied. That escaped the route as HTTP 500 — one unreadable document hid
# EVERY document on the step, and the operator saw an internal error instead of
# the evidence that was sitting in S3 all along. The IAM grant is the real fix;
# this is the honesty guard so the failure mode degrades instead of erasing.


class TestInlineReadFailureDegrades:
    def _entry(self, monkeypatch, error_code: str):
        from botocore.exceptions import ClientError

        import pipelines.api.routes.step_artifacts as sa

        class _S3:
            def head_object(self, Bucket, Key):  # noqa: N803
                return {"ContentLength": 42, "ContentType": "application/json"}

            def get_object(self, Bucket, Key):  # noqa: N803
                raise ClientError({"Error": {"Code": error_code, "Message": "denied"}}, "GetObject")

            def generate_presigned_url(self, op, Params, ExpiresIn):  # noqa: N803
                return f"https://signed.example/{Params['Key']}?e={ExpiresIn}"

        monkeypatch.setattr(sa, "_get_s3_client", lambda: _S3())
        scope = "executions/default/pipe-1/exec-1/"
        return sa._build_entry(
            role="output",
            uri=f"s3://{DATA_BUCKET}/{scope}nodes/n_proxy/output.json",
            bucket=DATA_BUCKET,
            scope_prefix=scope,
        )

    @pytest.mark.parametrize("code", ["AccessDenied", "KMS.AccessDeniedException", "InternalError"])
    def test_unreadable_document_falls_back_to_a_signed_url(self, monkeypatch, code: str) -> None:
        entry = self._entry(monkeypatch, code)
        assert entry is not None, "the document must still be listed"
        assert "inline" not in entry, "a failed read must not fabricate an inline body"
        assert entry["url"].startswith("https://signed.example/")
        assert entry["expires_in"] > 0

    def test_role_and_kind_survive_the_failure(self, monkeypatch) -> None:
        """The client still needs to know what the document IS to offer it."""
        entry = self._entry(monkeypatch, "AccessDenied")
        assert entry["role"] == "output"
        assert entry["kind"] == "structured"

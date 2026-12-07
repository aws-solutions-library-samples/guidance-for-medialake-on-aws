"""Run-group state machine + start-path tests.

Covers the contract end-to-end against moto DynamoDB + SQS:

- creation writes the ``RUNGROUP#{id}`` item exactly once — every asset
  ``pending``, immutable run parameters frozen at create;
- the trigger worker is the sole transition writer: conditional
  ``pending→started`` / ``pending→failed_start``;
- duplicate-injection: re-delivering a message whose asset already
  transitioned starts nothing twice;
- retry-failed-starts transitions exactly ``failed_start→pending`` and
  re-enqueues from the record's FROZEN parameters — moving the alias between
  start and retry does NOT change what the retried assets run on;
- authorization gates creation (``authorize('trigger', pipeline)``).
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")

REGION = "us-east-1"
PIPELINES_TABLE = "test-pipelines-rg"
TENANT_ID = "tenant-rg"
USER_ID = "user-rg"
PIPELINE_ID = "abcdef01-aaaa-bbbb-cccc-abcdefabcdef"
FROZEN_VERSION_ARN = "arn:aws:states:us-east-1:123456789012:stateMachine:mlake-dev-pipeline-x:7"
QUEUE_NAME = "mlake-dev-pipe-abcdef01-trigger"


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


class _MockCtx:
    tenant_id = TENANT_ID
    user_id = USER_ID
    permissions = ["pipelines:trigger", "assets:download", "assets:read", "assets:read"]


def _create_table() -> None:
    dynamodb = boto3.resource("dynamodb", region_name=REGION)
    dynamodb.create_table(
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
        # As deployed (``infra/constructs/data/pipeline_table.py``): GSI2 is shared by
        # pipeline-name uniqueness and the user's run-group list.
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


def _create_queue() -> tuple[str, str]:
    sqs = boto3.client("sqs", region_name=REGION)
    queue_url = sqs.create_queue(QueueName=QUEUE_NAME)["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]
    return queue_url, arn


def _seed_pipeline(*, queue_arn: str, sfn_version_arn: str = FROZEN_VERSION_ARN) -> None:
    table = boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"PIPELINE#{PIPELINE_ID}",
            "type": "PIPELINE",
            "pipeline_id": PIPELINE_ID,
            "tenant_id": TENANT_ID,
            "name": "product-shot-enrichment",
            "description": "test",
            "active": True,
            "status": "deployed",
            "current_version": 1,
            "state_machine_arn": FROZEN_VERSION_ARN.rsplit(":", 1)[0],
            "sqs_queue_arns": {QUEUE_NAME: queue_arn},
            "resource_manifest": json.dumps({"sfn_version_arn": sfn_version_arn}),
            "configuration": json.dumps(
                {
                    "nodes": [
                        {
                            "instance_id": "n_trigger01",
                            "node_type": "manual-trigger",
                            "alias": "manual_trigger",
                            "category": "trigger",
                            "execution_pattern": "lambda",
                            "position": {"x": 0, "y": 0},
                            "configuration": {
                                "trigger_form": [
                                    {
                                        "name": "quality",
                                        "type": "select",
                                        "label": "Quality",
                                        "required": True,
                                        "options": [
                                            {"value": "high", "label": "High"},
                                            {"value": "low", "label": "Low"},
                                        ],
                                    },
                                    {
                                        "name": "note",
                                        "type": "text",
                                        "label": "Note",
                                        "required": False,
                                    },
                                    {
                                        "name": "crop_plan",
                                        "type": "json",
                                        "label": "Crop plan",
                                        "required": False,
                                    },
                                    {
                                        "name": "ratios",
                                        "type": "multiselect",
                                        "label": "Ratios",
                                        "required": False,
                                        "default": ["9x16"],
                                        "options": [
                                            {"value": "9x16", "label": "9:16"},
                                            {"value": "1x1", "label": "1:1"},
                                        ],
                                    },
                                ]
                            },
                        }
                    ],
                    "edges": [],
                    "settings": {},
                }
            ),
        }
    )


def _make_event(
    method: str,
    path: str,
    body: dict | None = None,
    path_params: dict | None = None,
    query: dict | None = None,
) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": path_params,
        "queryStringParameters": query,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "req",
            "identity": {},
            "resourcePath": path,
            "httpMethod": method,
            "accountId": "123456789012",
            "apiId": "test-api",
        },
        "stageVariables": None,
    }


def _drain_queue(queue_url: str) -> list[dict]:
    sqs = boto3.client("sqs", region_name=REGION)
    out: list[dict] = []
    while True:
        resp = sqs.receive_message(QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=0)
        batch = resp.get("Messages", [])
        if not batch:
            return out
        for m in batch:
            out.append(json.loads(m["Body"]))
            sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=m["ReceiptHandle"])


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "TestNS")

    with mock_aws():
        _create_table()
        queue_url, queue_arn = _create_queue()
        _seed_pipeline(queue_arn=queue_arn)

        import infra.run_group_repository as rgr
        import infra.trigger_enqueue as te
        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.run_groups as rg_mod
        from pipelines.api.routes.run_groups import register_run_group_routes
        from shared_utilities import register_exception_handlers

        # Reset singletons so moto clients are used.
        rg_mod._pipe_repository = None
        rg_mod._run_group_repository = None
        te._sqs_client = None
        # No Assets service here: a gateway that confirms every asset-bearing subject
        # exists, as the Bin's would. The launch-time existence check has its own
        # tests (``TestSubjectVerification``) that swap in other answers.
        rg_mod._assets_gateway = ConfirmingAssetsGateway()
        # The repository module holds a module-level boto3 resource created at
        # import time — rebind it inside the moto context.
        rgr._dynamodb = boto3.resource("dynamodb", region_name=REGION)
        import infra.repositories as repos

        repos._dynamodb = boto3.resource("dynamodb", region_name=REGION)

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_run_group_routes(resolver)

        yield {"resolver": resolver, "queue_url": queue_url}

        rg_mod._pipe_repository = None
        rg_mod._run_group_repository = None
        rg_mod._assets_gateway = None
        te._sqs_client = None


class ConfirmingAssetsGateway:
    """An Assets service that knows every asset, as the default type the test gives."""

    def __init__(self, answers: dict[str, object] | None = None, asset_type: str = "image"):
        self.answers = answers or {}
        self.asset_type = asset_type
        self.calls: list[list[dict]] = []

    def resolve_refs(self, tenant_id, refs):
        from infra.assets_gateway import ResolvedSubject

        self.calls.append(list(refs))
        out = []
        for ref in refs:
            answer = self.answers.get(ref.get("assetId"))
            if isinstance(answer, ResolvedSubject):
                out.append(answer)
            else:
                out.append(ResolvedSubject(decision="resolved", asset_type=self.asset_type))
        return out


def _resolve(resolver, event: dict, ctx: object | None = None) -> dict:
    ctx = ctx if ctx is not None else _MockCtx()
    with (
        patch("shared_utilities.get_current_context", return_value=ctx),
        patch(
            "pipelines.api.routes.run_groups.get_current_context",
            return_value=ctx,
        ),
    ):
        response = resolver.resolve(event, {})
    body_str = response.get("body", "")
    parsed = json.loads(body_str) if body_str else {}
    return {"statusCode": response.get("statusCode", 200), "body": parsed}


def _create_group(resolver, asset_ids: list[str], form: dict | None = None) -> dict:
    event = _make_event(
        "POST",
        "/pipelines/run-groups",
        body={
            "pipeline_id": PIPELINE_ID,
            "environment_id": "production",
            "subjects": [
                {"kind": "asset", "asset_id": a, "asset_type": "image"} for a in asset_ids
            ],
            "trigger_form_values": form if form is not None else {"quality": "high"},
        },
    )
    return _resolve(resolver, event)


# ---------------------------------------------------------------------------
# Creation (sole creator, frozen parameters)
# ---------------------------------------------------------------------------


class TestRunGroupCreation:
    def test_creates_record_with_all_assets_pending(self, env):
        result = _create_group(env["resolver"], ["a-1", "a-2", "a-3"])
        assert result["statusCode"] == 201
        data = result["body"]["data"]
        assert data["totalSubjects"] == 3
        assert all(a["status"] == "pending" for a in data["subjects"])
        assert data["pipelineVersionId"] == FROZEN_VERSION_ARN
        assert data["createdBy"] == USER_ID

    def test_creation_snapshots_the_creators_permissions(self, env):
        """A downstream node acting on the creator's behalf asserts exactly these."""
        result = _create_group(env["resolver"], ["a-1"])
        rg_id = result["body"]["data"]["runGroupId"]
        from infra.run_group_repository import RunGroupRepository

        stored = RunGroupRepository(PIPELINES_TABLE).get(TENANT_ID, rg_id)
        assert stored.permissions_snapshot == sorted(set(_MockCtx.permissions))

    def test_trigger_values_with_floats_are_stored_and_read_back(self, env):
        """A crop plan rendered unsaved carries span confidences (floats): DynamoDB
        refuses float, so a run group with one used to answer 502."""
        crop_plan = {
            "aspect_ratio": "9x16",
            "spans": [
                {"startMs": 0, "endMs": 2000, "payload": {"cropX": 420, "confidence": 0.999}}
            ],
        }
        result = _create_group(
            env["resolver"], ["a-1"], form={"quality": "high", "crop_plan": crop_plan}
        )
        assert result["statusCode"] == 201, result
        rg_id = result["body"]["data"]["runGroupId"]
        from infra.run_group_repository import RunGroupRepository

        stored = RunGroupRepository(PIPELINES_TABLE).get(TENANT_ID, rg_id)
        assert stored.trigger_form_values["crop_plan"] == crop_plan
        assert isinstance(
            stored.trigger_form_values["crop_plan"]["spans"][0]["payload"]["cropX"], int
        )

    def test_enqueues_one_pinned_envelope_per_asset(self, env):
        result = _create_group(env["resolver"], ["a-1", "a-2"])
        rg_id = result["body"]["data"]["runGroupId"]

        messages = _drain_queue(env["queue_url"])
        assert len(messages) == 2
        for msg in messages:
            detail = msg["detail"]
            assert msg["detail-type"] == "PipelineTriggerRequested"
            assert detail["run_group_id"] == rg_id
            assert detail["pipeline_id"] == PIPELINE_ID
            assert detail["pipeline_version_id"] == FROZEN_VERSION_ARN
            assert detail["state_machine_arn_override"] == FROZEN_VERSION_ARN
            assert detail["environment_id"] == "production"
            assert detail["trigger_form_values"] == {"quality": "high", "ratios": ["9x16"]}
        assert {m["detail"]["subject_key"] for m in messages} == {"ASSET#a-1", "ASSET#a-2"}
        assert {m["detail"]["asset_id"] for m in messages} == {"a-1", "a-2"}

    def test_missing_required_form_field_is_rejected(self, env):
        result = _create_group(env["resolver"], ["a-1"], form={})
        assert result["statusCode"] == 400

    def test_unknown_form_field_is_rejected(self, env):
        result = _create_group(env["resolver"], ["a-1"], form={"quality": "high", "nope": 1})
        assert result["statusCode"] == 400

    def test_select_value_outside_the_options_is_rejected(self, env):
        """The declaration's options are the whole vocabulary, not a suggestion."""
        result = _create_group(env["resolver"], ["a-1"], form={"quality": "ultra"})
        assert result["statusCode"] == 400
        assert "quality" in str(result["body"])

    def test_declared_defaults_are_frozen_onto_the_record(self, env):
        """A field the caller omits carries its declared default into the run."""
        result = _create_group(env["resolver"], ["a-1"], form={"quality": "low"})
        assert result["statusCode"] == 201
        rg_id = result["body"]["data"]["runGroupId"]
        from infra.run_group_repository import RunGroupRepository

        stored = RunGroupRepository(PIPELINES_TABLE).get(TENANT_ID, rg_id)
        assert stored.trigger_form_values == {"quality": "low", "ratios": ["9x16"]}
        messages = _drain_queue(env["queue_url"])
        assert messages[0]["detail"]["trigger_form_values"] == {
            "quality": "low",
            "ratios": ["9x16"],
        }

    def test_multiselect_values_are_checked_against_the_options(self, env):
        bad = _create_group(env["resolver"], ["a-1"], form={"quality": "high", "ratios": ["4x3"]})
        assert bad.get("statusCode") == 400
        ok = _create_group(
            env["resolver"], ["a-1"], form={"quality": "high", "ratios": ["1x1", "9x16"]}
        )
        assert ok["statusCode"] == 201

    def test_secretlike_form_values_are_masked(self, env):
        # 'note' is declared; a secret-looking name inside a declared field's
        # value dict is masked before the immutable parameters persist.
        result = _create_group(
            env["resolver"],
            ["a-1"],
            form={"quality": "high", "note": {"api_key": "SUPERSECRET"}},
        )
        assert result["statusCode"] == 201
        rg_id = result["body"]["data"]["runGroupId"]

        from infra.run_group_repository import RunGroupRepository

        stored = RunGroupRepository(PIPELINES_TABLE).get(TENANT_ID, rg_id)
        assert stored is not None
        assert stored.trigger_form_values["note"]["api_key"] == "***"

    def test_requires_at_least_one_asset(self, env):
        result = _create_group(env["resolver"], [])
        assert result["statusCode"] == 400

    def test_denied_without_trigger_grant(self, env, monkeypatch):
        """authorize('trigger', pipeline) gates creation."""
        import pipelines.api.routes.run_groups as rg_mod
        from shared_utilities.exceptions import ForbiddenError

        def _deny(action, pipeline):
            raise ForbiddenError("no grant")

        monkeypatch.setattr(rg_mod, "authorize", _deny)
        result = _create_group(env["resolver"], ["a-1"])
        assert result["statusCode"] == 403


# ---------------------------------------------------------------------------
# Worker transitions (sole transition writer + duplicate injection)
# ---------------------------------------------------------------------------


class TestSubjectVerification:
    """The launch confirms every asset exists in the tenant before anything is created.

    Found live: a direct call naming an id that did not exist was accepted (201) and failed
    a minute later at the first node. A reference the Assets service cannot resolve is
    refused up front, with the same words for "not found" and "not yours".
    """

    def test_a_missing_asset_refuses_the_launch_before_anything_is_recorded(self, env):
        from infra.assets_gateway import ResolvedSubject
        from infra.run_group_repository import RunGroupRepository

        import pipelines.api.routes.run_groups as rg_mod

        rg_mod._assets_gateway = ConfirmingAssetsGateway(
            {"ghost": ResolvedSubject(decision="no_match", reason="asset ghost not found")}
        )
        result = _create_group(env["resolver"], ["a-1", "ghost"])
        assert result["statusCode"] == 400, result
        message = result["body"]["error"]["message"]
        assert "1 of the requested resources do not exist in this tenant" in message
        assert "asset ghost" in message and "a-1" not in message
        assert RunGroupRepository(PIPELINES_TABLE).list_open() == []

    def test_denied_reads_the_same_as_missing(self, env):
        """The message must not say whether an id the caller may not read exists."""
        from infra.assets_gateway import ResolvedSubject

        import pipelines.api.routes.run_groups as rg_mod

        rg_mod._assets_gateway = ConfirmingAssetsGateway(
            {"theirs": ResolvedSubject(decision="denied", reason="not yours")}
        )
        result = _create_group(env["resolver"], ["theirs"])
        assert result["statusCode"] == 400
        assert "do not exist in this tenant" in result["body"]["error"]["message"]
        assert "not yours" not in result["body"]["error"]["message"]

    def test_the_services_type_replaces_the_clients(self, env):
        """The client said image; the asset is a video. The eligibility check runs on
        the truth, and the recorded subject carries it."""
        import pipelines.api.routes.run_groups as rg_mod

        rg_mod._assets_gateway = ConfirmingAssetsGateway(asset_type="video")
        result = _create_group(env["resolver"], ["a-1"])
        assert result["statusCode"] == 201, result
        assert result["body"]["data"]["subjects"][0]["assetType"] == "video"

    def test_an_assets_outage_fails_closed(self, env):
        import pipelines.api.routes.run_groups as rg_mod
        from shared_utilities.exceptions import CircuitBreakerOpenError

        class Down:
            def resolve_refs(self, tenant_id, refs):
                raise CircuitBreakerOpenError("assets")

        rg_mod._assets_gateway = Down()
        result = _create_group(env["resolver"], ["a-1"])
        assert result["statusCode"] == 503, result

    def test_a_search_moment_is_checked_by_its_bare_ref(self, env):
        """A bin item from search carries `provenance` (the transcript row). It is not
        part of the reference: sending it made the resolver answer `invalid`, and every
        search moment launched from the bin failed with "does not exist". Found live."""
        import pipelines.api.routes.run_groups as rg_mod

        gateway = ConfirmingAssetsGateway(asset_type="video")
        rg_mod._assets_gateway = gateway
        extent = {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 6679, "rate": 1000},
                "duration": {"value": 2940, "rate": 1000},
            },
        }
        event = _make_event(
            "POST",
            "/pipelines/run-groups",
            body={
                "pipeline_id": PIPELINE_ID,
                "subjects": [
                    {
                        "kind": "asset_segment",
                        "assetId": "a-1",
                        "assetType": "video",
                        "extent": extent,
                        "provenance": [
                            {"namespace": "audio.transcript", "version": 1, "rowId": "unit-1"}
                        ],
                    }
                ],
                "trigger_form_values": {"quality": "high"},
            },
        )
        result = _resolve(env["resolver"], event)
        assert gateway.calls == [[{"kind": "asset_segment", "assetId": "a-1", "extent": extent}]]
        # (This fixture pipeline takes whole images only, so the launch then stops at the
        # eligibility check; what matters is that existence was not the reason.)
        assert "do not exist" not in json.dumps(result["body"])

    def test_a_resolver_that_cannot_read_the_ref_is_an_outage_not_a_missing_asset(self, env):
        from infra.assets_gateway import ResolvedSubject

        import pipelines.api.routes.run_groups as rg_mod

        rg_mod._assets_gateway = ConfirmingAssetsGateway(
            {"a-1": ResolvedSubject(decision="invalid", reason="Extra inputs are not permitted")}
        )
        result = _create_group(env["resolver"], ["a-1"])
        assert result["statusCode"] == 503, result
        assert "do not exist" not in json.dumps(result["body"])

    def test_only_asset_bearing_subjects_are_asked_about(self, env):
        import pipelines.api.routes.run_groups as rg_mod

        gateway = ConfirmingAssetsGateway()
        rg_mod._assets_gateway = gateway
        event = _make_event(
            "POST",
            "/pipelines/run-groups",
            body={
                "pipeline_id": PIPELINE_ID,
                "subjects": [
                    {"kind": "asset", "asset_id": "a-1", "asset_type": "image"},
                    {"kind": "entity", "entity_id": "e-1", "entity_type": "person"},
                ],
                "trigger_form_values": {"quality": "high"},
            },
        )
        _resolve(env["resolver"], event)
        assert gateway.calls == [[{"kind": "asset", "assetId": "a-1"}]]


class TestWorkerTransitions:
    def _repo(self):
        from infra.run_group_repository import RunGroupRepository

        return RunGroupRepository(PIPELINES_TABLE)

    def test_pending_to_started_records_execution_id(self, env):
        from domain.run_group import RunGroupAssetStatus

        rg_id = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        repo = self._repo()
        applied = repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ASSET#a-1",
            to_status=RunGroupAssetStatus.STARTED,
            execution_id="exec-1",
        )
        assert applied is True
        stored = repo.get(TENANT_ID, rg_id)
        entry = stored.subject("ASSET#a-1")
        assert entry.status is RunGroupAssetStatus.STARTED
        assert entry.execution_id == "exec-1"

    def test_duplicate_injection_starts_nothing_twice(self, env):
        """Duplicate delivery: the second identical transition is dropped."""
        from domain.run_group import RunGroupAssetStatus

        rg_id = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        repo = self._repo()
        first = repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ASSET#a-1",
            to_status=RunGroupAssetStatus.STARTED,
            execution_id="exec-1",
        )
        second = repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ASSET#a-1",
            to_status=RunGroupAssetStatus.STARTED,
            execution_id="exec-DUP",
        )
        assert first is True
        assert second is False  # dropped — asset no longer pending
        stored = repo.get(TENANT_ID, rg_id)
        assert stored.subject("ASSET#a-1").execution_id == "exec-1"

    def test_pending_to_failed_start_records_error_class(self, env):
        from domain.run_group import RunGroupAssetStatus

        rg_id = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        repo = self._repo()
        applied = repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ASSET#a-1",
            to_status=RunGroupAssetStatus.FAILED_START,
            error_class="ThrottlingError",
        )
        assert applied is True
        entry = repo.get(TENANT_ID, rg_id).subject("ASSET#a-1")
        assert entry.status is RunGroupAssetStatus.FAILED_START
        assert entry.error_class == "ThrottlingError"

    def test_worker_process_record_transitions_and_drops_duplicates(self, env, monkeypatch):
        """The trigger worker itself performs the conditional transition and
        drops a redelivered message before any start."""
        from domain.run_group import RunGroupAssetStatus

        rg_id = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        messages = _drain_queue(env["queue_url"])
        record = {"body": json.dumps(messages[0]), "messageId": "m-1"}

        import workers.trigger.handler as worker

        monkeypatch.setattr(worker, "RUN_GROUPS_TABLE", PIPELINES_TABLE)
        monkeypatch.setattr(worker, "EXECUTIONS_TABLE", "")
        monkeypatch.setattr(worker, "PIPELINE_ID", PIPELINE_ID)
        monkeypatch.setattr(worker, "TENANT_ID", TENANT_ID)
        monkeypatch.setattr(worker, "DATA_BUCKET", "test-bucket")
        monkeypatch.setattr(worker, "ENTRY_INSTANCE_IDS", ["n_first01"])
        monkeypatch.setattr(
            worker, "STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123456789012:stateMachine:sm"
        )
        monkeypatch.setattr(worker, "_check_concurrent_executions", lambda *a, **k: True)
        monkeypatch.setattr(worker, "_write_trigger_payload", lambda *a, **k: "s3://x/t.json")
        monkeypatch.setattr(worker, "_write_first_node_input", lambda *a, **k: "s3://x/i.json")

        started: list[str] = []

        def _fake_start(sfn, arn, name, payload, source):
            started.append(name)
            return f"arn:exec:{name}"

        monkeypatch.setattr(worker, "_start_execution", _fake_start)
        monkeypatch.setattr(worker, "_get_sfn_client", lambda: MagicMock())

        # First delivery — starts and transitions pending→started.
        worker._process_record(record)
        assert len(started) == 1

        from infra.run_group_repository import RunGroupRepository

        stored = RunGroupRepository(PIPELINES_TABLE).get(TENANT_ID, rg_id)
        assert stored.subject("ASSET#a-1").status is RunGroupAssetStatus.STARTED

        # Duplicate delivery — dropped before any start.
        worker._process_record(record)
        assert len(started) == 1  # nothing started twice

    def test_worker_failed_start_transitions_to_failed_start(self, env, monkeypatch):
        from domain.run_group import RunGroupAssetStatus

        rg_id = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        messages = _drain_queue(env["queue_url"])
        record = {"body": json.dumps(messages[0]), "messageId": "m-1"}

        import workers.trigger.handler as worker

        monkeypatch.setattr(worker, "RUN_GROUPS_TABLE", PIPELINES_TABLE)
        monkeypatch.setattr(worker, "EXECUTIONS_TABLE", "")
        monkeypatch.setattr(worker, "PIPELINE_ID", PIPELINE_ID)
        monkeypatch.setattr(worker, "TENANT_ID", TENANT_ID)
        monkeypatch.setattr(worker, "DATA_BUCKET", "test-bucket")
        monkeypatch.setattr(worker, "ENTRY_INSTANCE_IDS", ["n_first01"])
        monkeypatch.setattr(
            worker, "STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123456789012:stateMachine:sm"
        )
        monkeypatch.setattr(worker, "_check_concurrent_executions", lambda *a, **k: True)
        monkeypatch.setattr(worker, "_write_trigger_payload", lambda *a, **k: "s3://x/t.json")
        monkeypatch.setattr(worker, "_write_first_node_input", lambda *a, **k: "s3://x/i.json")
        monkeypatch.setattr(worker, "_get_sfn_client", lambda: MagicMock())

        def _boom(*_a, **_k):
            raise TimeoutError("sfn unavailable")

        monkeypatch.setattr(worker, "_start_execution", _boom)

        with pytest.raises(TimeoutError):
            worker._process_record(record)

        from infra.run_group_repository import RunGroupRepository

        entry = RunGroupRepository(PIPELINES_TABLE).get(TENANT_ID, rg_id).subject("ASSET#a-1")
        assert entry.status is RunGroupAssetStatus.FAILED_START
        assert entry.error_class == "TimeoutError"


# ---------------------------------------------------------------------------
# Retry failed starts (frozen params, alias-move immunity)
# ---------------------------------------------------------------------------


class TestRetryFailedStarts:
    def test_retry_uses_frozen_params_even_after_alias_move(self, env):
        """Move the alias between start and retry: retried assets still carry
        the ORIGINAL pinned version — the record's frozen parameters, never a
        re-resolution."""
        from domain.run_group import RunGroupAssetStatus
        from infra.run_group_repository import RunGroupRepository

        resolver = env["resolver"]
        rg_id = _create_group(resolver, ["a-1", "a-2"])["body"]["data"]["runGroupId"]
        _drain_queue(env["queue_url"])  # discard the initial envelopes

        repo = RunGroupRepository(PIPELINES_TABLE)
        # a-1 started; a-2 failed to start.
        repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ASSET#a-1",
            to_status=RunGroupAssetStatus.STARTED,
            execution_id="exec-1",
        )
        repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ASSET#a-2",
            to_status=RunGroupAssetStatus.FAILED_START,
            error_class="ThrottlingError",
        )

        # ALIAS MOVE: redeploy points the alias/manifest at version :8.
        moved_arn = FROZEN_VERSION_ARN.rsplit(":", 1)[0] + ":8"
        table = boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)
        table.update_item(
            Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"PIPELINE#{PIPELINE_ID}"},
            UpdateExpression="SET resource_manifest = :m",
            ExpressionAttributeValues={":m": json.dumps({"sfn_version_arn": moved_arn})},
        )

        # Retry failed starts.
        event = _make_event(
            "POST",
            f"/pipelines/run-groups/{rg_id}/retry-failed",
            body={},
            path_params={"runGroupId": rg_id},
        )
        result = _resolve(resolver, event)
        assert result["statusCode"] == 200
        assert result["body"]["data"]["retriedSubjectKeys"] == ["ASSET#a-2"]

        # Exactly ONE re-enqueued message, pinned to the ORIGINAL version.
        messages = _drain_queue(env["queue_url"])
        assert len(messages) == 1
        detail = messages[0]["detail"]
        assert detail["subject_key"] == "ASSET#a-2"
        assert detail["asset_id"] == "a-2"
        assert detail["pipeline_version_id"] == FROZEN_VERSION_ARN
        assert detail["state_machine_arn_override"] == FROZEN_VERSION_ARN
        assert detail["state_machine_arn_override"] != moved_arn

        # And a-2 is pending again; a-1 untouched.
        stored = repo.get(TENANT_ID, rg_id)
        assert stored.subject("ASSET#a-2").status is RunGroupAssetStatus.PENDING
        assert stored.subject("ASSET#a-1").status is RunGroupAssetStatus.STARTED

    def test_retry_with_no_failed_assets_is_a_noop(self, env):
        resolver = env["resolver"]
        rg_id = _create_group(resolver, ["a-1"])["body"]["data"]["runGroupId"]
        _drain_queue(env["queue_url"])

        event = _make_event(
            "POST",
            f"/pipelines/run-groups/{rg_id}/retry-failed",
            body={},
            path_params={"runGroupId": rg_id},
        )
        result = _resolve(resolver, event)
        assert result["statusCode"] == 200
        assert result["body"]["data"]["retriedSubjectKeys"] == []
        assert _drain_queue(env["queue_url"]) == []


# ---------------------------------------------------------------------------
# Read (counts are views)
# ---------------------------------------------------------------------------


class _OtherUserCtx(_MockCtx):
    user_id = "user-other"


class _OtherTenantCtx(_MockCtx):
    tenant_id = "tenant-other"


def _list(resolver, ctx: object | None = None, **query) -> dict:
    q = {k: str(v) for k, v in query.items()} or None
    return _resolve(resolver, _make_event("GET", "/pipelines/run-groups", query=q), ctx)


def _dismiss(resolver, rg_id: str, ctx: object | None = None) -> dict:
    return _resolve(
        resolver,
        _make_event(
            "POST",
            f"/pipelines/run-groups/{rg_id}/dismiss",
            path_params={"runGroupId": rg_id},
        ),
        ctx,
    )


class TestMyRunGroupList:
    """GET /pipelines/run-groups and dismiss: the Bin's Activity list, from the server."""

    def test_lists_the_callers_groups_newest_first(self, env):
        ids = [
            _create_group(env["resolver"], [f"a-{i}"])["body"]["data"]["runGroupId"]
            for i in range(3)
        ]
        got = _list(env["resolver"])
        assert got["statusCode"] == 200, got
        items = got["body"]["data"]["items"]
        assert [i["runGroupId"] for i in items] == list(reversed(ids))
        assert items[0]["pipelineName"] == "product-shot-enrichment"
        assert items[0]["totalSubjects"] == 1
        assert items[0]["batchState"] == "open"
        assert items[0]["createdAt"]
        assert got["body"]["data"]["nextCursor"] is None

    def test_pages_with_an_opaque_cursor(self, env):
        ids = [
            _create_group(env["resolver"], [f"a-{i}"])["body"]["data"]["runGroupId"]
            for i in range(5)
        ]
        first = _list(env["resolver"], limit=2)["body"]["data"]
        assert len(first["items"]) == 2 and first["nextCursor"]
        seen = [i["runGroupId"] for i in first["items"]]
        cursor = first["nextCursor"]
        while cursor:
            page = _list(env["resolver"], limit=2, cursor=cursor)["body"]["data"]
            seen += [i["runGroupId"] for i in page["items"]]
            cursor = page["nextCursor"]
        assert seen == list(reversed(ids))

    def test_another_users_and_another_tenants_groups_are_not_listed(self, env):
        _create_group(env["resolver"], ["a-1"])
        assert _list(env["resolver"], _OtherUserCtx())["body"]["data"]["items"] == []
        assert _list(env["resolver"], _OtherTenantCtx())["body"]["data"]["items"] == []

    def test_a_cursor_cannot_page_into_someone_elses_list(self, env):
        """The cursor carries only a sort key; the partition is always the caller's."""
        for i in range(3):
            _create_group(env["resolver"], [f"a-{i}"])
        cursor = _list(env["resolver"], limit=1)["body"]["data"]["nextCursor"]
        got = _list(env["resolver"], _OtherUserCtx(), limit=5, cursor=cursor)
        assert got["statusCode"] == 200
        assert got["body"]["data"]["items"] == []

    def test_a_bad_cursor_or_limit_is_400(self, env):
        assert _list(env["resolver"], cursor="!!not-a-cursor")["statusCode"] == 400
        assert _list(env["resolver"], limit=0)["statusCode"] == 400
        assert _list(env["resolver"], limit=51)["statusCode"] == 400
        assert _list(env["resolver"], limit="ten")["statusCode"] == 400

    def test_a_group_whose_pipeline_the_caller_cannot_view_is_left_out(self, env):
        _create_group(env["resolver"], ["a-1"])
        with patch("pipelines.api.routes.run_groups.is_authorized", return_value=False):
            got = _list(env["resolver"])
        assert got["body"]["data"]["items"] == []

    def test_pipeline_names_never_appear_in_the_run_list(self, env):
        """GSI2 is shared with pipeline-name uniqueness: neither sees the other's rows."""
        rg_id = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        table = boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)
        table.put_item(
            Item={
                "PK": f"TENANT#{TENANT_ID}",
                "SK": f"PIPELINE#{PIPELINE_ID}#NAMEPROBE",
                "type": "PIPELINE",
                "GSI2PK": f"TENANT#{TENANT_ID}#NAME",
                "GSI2SK": "product-shot-enrichment",
            }
        )
        items = _list(env["resolver"])["body"]["data"]["items"]
        assert [i["runGroupId"] for i in items] == [rg_id]
        names = table.query(
            IndexName="GSI2",
            KeyConditionExpression="GSI2PK = :pk",
            ExpressionAttributeValues={":pk": f"TENANT#{TENANT_ID}#NAME"},
        )["Items"]
        assert all(n.get("type") != "RUN_GROUP" for n in names)

    def test_the_sort_key_orders_whole_seconds_correctly(self):
        from infra.run_group_repository import user_run_groups_gsi2sk

        whole = user_run_groups_gsi2sk("2026-11-10T03:00:05Z", "b")
        later = user_run_groups_gsi2sk("2026-11-10T03:00:05.100000Z", "a")
        assert whole < later

    def test_an_unpublished_group_is_not_listed(self, env):
        rg_id = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        table = boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)
        table.update_item(
            Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"RUNGROUP#{rg_id}"},
            UpdateExpression="SET manifest_state = :w",
            ExpressionAttributeValues={":w": "writing"},
        )
        assert _list(env["resolver"])["body"]["data"]["items"] == []

    def test_dismiss_takes_it_off_the_list_but_keeps_the_group(self, env):
        keep = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        gone = _create_group(env["resolver"], ["a-2"])["body"]["data"]["runGroupId"]
        assert _dismiss(env["resolver"], gone)["statusCode"] == 200
        items = _list(env["resolver"])["body"]["data"]["items"]
        assert [i["runGroupId"] for i in items] == [keep]
        got = _resolve(
            env["resolver"],
            _make_event("GET", f"/pipelines/run-groups/{gone}", path_params={"runGroupId": gone}),
        )
        assert got["statusCode"] == 200
        # Idempotent.
        assert _dismiss(env["resolver"], gone)["statusCode"] == 200

    def test_dismissing_someone_elses_or_no_group_is_404(self, env):
        rg_id = _create_group(env["resolver"], ["a-1"])["body"]["data"]["runGroupId"]
        assert _dismiss(env["resolver"], rg_id, _OtherUserCtx())["statusCode"] == 404
        assert _dismiss(env["resolver"], rg_id, _OtherTenantCtx())["statusCode"] == 404
        assert _dismiss(env["resolver"], "no-such-group")["statusCode"] == 404
        # Still on the owner's list.
        assert len(_list(env["resolver"])["body"]["data"]["items"]) == 1


class TestGetRunGroup:
    def test_get_reports_settlement(self, env):
        result = _create_group(env["resolver"], ["a-1", "a-2"])
        rg_id = result["body"]["data"]["runGroupId"]
        got = _resolve(
            env["resolver"],
            _make_event("GET", f"/pipelines/run-groups/{rg_id}", path_params={"runGroupId": rg_id}),
        )
        assert got["statusCode"] == 200
        assert got["body"]["data"]["settlement"] == {
            "terminalCount": 0,
            "total": 2,
            "state": "open",
            "settledAt": None,
            "outcomes": {},
        }

    def test_counts_reflect_manifest(self, env):
        from domain.run_group import RunGroupAssetStatus
        from infra.run_group_repository import RunGroupRepository

        resolver = env["resolver"]
        rg_id = _create_group(resolver, ["a-1", "a-2", "a-3"])["body"]["data"]["runGroupId"]
        repo = RunGroupRepository(PIPELINES_TABLE)
        repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ASSET#a-1",
            to_status=RunGroupAssetStatus.STARTED,
            execution_id="e-1",
        )
        repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ASSET#a-2",
            to_status=RunGroupAssetStatus.FAILED_START,
            error_class="X",
        )

        event = _make_event(
            "GET",
            f"/pipelines/run-groups/{rg_id}",
            path_params={"runGroupId": rg_id},
        )
        result = _resolve(resolver, event)
        assert result["statusCode"] == 200
        counts = result["body"]["data"]["counts"]
        assert counts == {"pending": 1, "started": 1, "failedStart": 1}

    def test_unknown_group_404(self, env):
        event = _make_event(
            "GET",
            "/pipelines/run-groups/nope",
            path_params={"runGroupId": "nope"},
        )
        result = _resolve(env["resolver"], event)
        assert result["statusCode"] == 404


# ---------------------------------------------------------------------------
# Storage layout: a header plus one row per subject
# ---------------------------------------------------------------------------


def _segment_subject(index: int):
    """A realistic asset-segment subject — the shape that outgrew a single item."""
    from domain.run_group import RunGroupSubject

    from shared_utilities.refs import parse_ref, ref_key

    ref = {
        "kind": "asset_segment",
        "assetId": f"ast_{index % 7:028d}",
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": index * 1000, "rate": 1000},
                "duration": {"value": 800, "rate": 1000},
            },
        },
        "provenance": [{"namespace": "audio.speaker-turns", "version": 3, "rowId": f"row-{index}"}],
    }
    key = ref_key(parse_ref({k: v for k, v in ref.items() if k != "provenance"}))
    return RunGroupSubject(ref=ref, ref_key=key, asset_type="video")


def _group(run_group_id: str, subjects):
    from domain.run_group import RunGroup

    return RunGroup(
        run_group_id=run_group_id,
        tenant_id=TENANT_ID,
        pipeline_id=PIPELINE_ID,
        pipeline_version_id=FROZEN_VERSION_ARN,
        environment_id="dev",
        trigger_form_values={"note": "x" * 200},
        subjects=subjects,
        created_by=USER_ID,
        created_at="2026-10-21T00:00:00Z",
    )


class TestStorageLayout:
    def _repo(self):
        from infra.run_group_repository import RunGroupRepository

        return RunGroupRepository(PIPELINES_TABLE)

    def _table(self):
        return boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)

    def test_the_header_holds_no_manifest_and_each_subject_is_its_own_row(self, env):
        rg_id = _create_group(env["resolver"], ["a-1", "a-2"])["body"]["data"]["runGroupId"]
        header = self._table().get_item(
            Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"RUNGROUP#{rg_id}"}
        )["Item"]
        assert "subjects" not in header
        assert header["total_subjects"] == 2
        row = self._table().get_item(
            Key={"PK": f"TENANT#{TENANT_ID}", "SK": f"RUNGROUP#{rg_id}#SUBJECT#ASSET#a-2"}
        )["Item"]
        assert row["status"] == "pending" and row["type"] == "RUN_GROUP_SUBJECT"
        # No GSI keys: subject rows never surface in the pipeline listing indexes.
        assert not [k for k in row if k.startswith("GSI")]

    def test_a_group_far_past_one_items_400kb_round_trips_in_request_order(self, env):
        """1,500 segment subjects (~850 KB of manifest) — over twice the item limit that
        a single-item manifest could hold — are written, paginated back and ordered."""
        subjects = [_segment_subject(i) for i in reversed(range(1500))]
        manifest_bytes = sum(len(json.dumps(s.model_dump())) for s in subjects)
        assert manifest_bytes > 400 * 1024
        repo = self._repo()
        repo.create(_group("rg-big", subjects))
        stored = repo.get(TENANT_ID, "rg-big")
        assert [s.ref_key for s in stored.subjects] == [s.ref_key for s in subjects]
        assert stored.counts()["pending"] == 1500
        assert stored.trigger_form_values == {"note": "x" * 200}

    def test_a_transition_touches_only_its_subjects_row(self, env):
        from domain.run_group import RunGroupAssetStatus

        subjects = [_segment_subject(i) for i in range(3)]
        repo = self._repo()
        repo.create(_group("rg-3", subjects))
        assert repo.transition_subject(
            TENANT_ID,
            "rg-3",
            subjects[1].ref_key,
            to_status=RunGroupAssetStatus.FAILED_START,
            error_class="Throttled",
        )
        stored = repo.get(TENANT_ID, "rg-3")
        assert [s.status.value for s in stored.subjects] == ["pending", "failed_start", "pending"]
        assert stored.subjects[1].error_class == "Throttled"
        # A subject this group never had is a dropped message, not a new row.
        assert not repo.transition_subject(
            TENANT_ID, "rg-3", "ASSET#ghost", to_status=RunGroupAssetStatus.STARTED
        )
        assert repo.get(TENANT_ID, "rg-3").subject("ASSET#ghost") is None

    def test_a_reused_id_is_refused_and_leaves_the_original_intact(self, env):
        repo = self._repo()
        repo.create(_group("rg-dup", [_segment_subject(1)]))
        with pytest.raises(ValueError, match="already exists"):
            repo.create(_group("rg-dup", [_segment_subject(2), _segment_subject(3)]))
        assert [s.ref_key for s in repo.get(TENANT_ID, "rg-dup").subjects] == [
            _segment_subject(1).ref_key
        ]

    def test_the_worker_reads_and_transitions_the_subject_row(self, env, monkeypatch):
        import workers.trigger.handler as worker

        subjects = [_segment_subject(i) for i in range(2)]
        self._repo().create(_group("rg-w", subjects))
        monkeypatch.setattr(worker, "RUN_GROUPS_TABLE", PIPELINES_TABLE)
        monkeypatch.setattr(
            worker, "_get_dynamodb_resource", lambda: boto3.resource("dynamodb", region_name=REGION)
        )
        key = subjects[0].ref_key
        assert worker._get_run_group_subject_status(TENANT_ID, "rg-w", key) == "pending"
        assert worker._transition_run_group_subject(
            TENANT_ID, "rg-w", key, to_status="started", execution_id="exec-9"
        )
        assert worker._get_run_group_subject_status(TENANT_ID, "rg-w", key) == "started"
        # Duplicate delivery: no longer pending, dropped.
        assert not worker._transition_run_group_subject(TENANT_ID, "rg-w", key, to_status="started")
        stored = self._repo().get(TENANT_ID, "rg-w")
        assert stored.subjects[0].execution_id == "exec-9"
        assert stored.subjects[1].status.value == "pending"


def test_a_region_subject_round_trips(env):
    """A region subject's box is fractional; DynamoDB has no float type."""
    from domain.run_group import RunGroupSubject
    from infra.run_group_repository import RunGroupRepository

    from shared_utilities.refs import parse_ref, ref_key

    ref = {
        "kind": "asset_segment",
        "assetId": "a-1",
        "extent": {"kind": "region", "box": {"x": 0.125, "y": 0.25, "width": 0.5, "height": 0.5}},
    }
    key = ref_key(parse_ref(ref))
    repo = RunGroupRepository(PIPELINES_TABLE)
    repo.create(_group("rg-region", [RunGroupSubject(ref=ref, ref_key=key, asset_type="image")]))
    stored = repo.get(TENANT_ID, "rg-region")
    assert stored.subjects[0].ref == ref
    assert ref_key(parse_ref(stored.subjects[0].ref)) == key


def test_a_segment_subject_rides_the_canonical_wire_shape(env):
    """The run-group view returns each subject's ref as a canonical platform ref: OTIO
    ``start_time`` is not camel-cased (found deployed on collections, same edge)."""
    from infra.run_group_repository import RunGroupRepository

    subject = _segment_subject(3)
    RunGroupRepository(PIPELINES_TABLE).create(_group("rg-wire", [subject]))
    resp = _resolve(env["resolver"], _make_event("GET", "/pipelines/run-groups/rg-wire"))
    wire = resp["body"]["data"]["subjects"][0]["ref"]
    assert set(wire["extent"]["timeRange"]) == {"start_time", "duration"}
    assert wire["assetId"] == subject.ref["assetId"]


def test_a_duplicate_id_cannot_write_subject_rows_after_a_stale_read(env, monkeypatch):
    """The old get-then-batch-then-conditional-header sequence was TOCTOU: if both
    creates missed the header, the loser wrote rows before its header put failed."""
    from infra.run_group_repository import RunGroupRepository

    repo = RunGroupRepository(PIPELINES_TABLE)
    original = [_segment_subject(1)]
    repo.create(_group("rg-race", original))
    real_get = repo._table.get_item
    monkeypatch.setattr(repo._table, "get_item", lambda **_kw: {})
    with pytest.raises(ValueError, match="already exists"):
        repo.create(_group("rg-race", [_segment_subject(2), _segment_subject(3)]))
    monkeypatch.setattr(repo._table, "get_item", real_get)
    stored = repo.get(TENANT_ID, "rg-race")
    assert [s.ref_key for s in stored.subjects] == [original[0].ref_key]


# ---------------------------------------------------------------------------
# Typed subjects — a run group launched on entities (and on assets AND entities)
# ---------------------------------------------------------------------------

ENTITY_PIPELINE_ID = "abcdef02-aaaa-bbbb-cccc-abcdefabcdef"
ENTITY_QUEUE_NAME = "mlake-dev-pipe-abcdef02-trigger"


def _seed_entity_pipeline(*, accepts_subjects: list[dict]) -> str:
    """A deployed pipeline whose trigger declares its subjects explicitly.

    A service-event trigger (as the shipped entity pipelines have), so the test
    also proves a non-manual trigger with a declaration is launchable.
    """
    sqs = boto3.client("sqs", region_name=REGION)
    queue_url = sqs.create_queue(QueueName=ENTITY_QUEUE_NAME)["QueueUrl"]
    queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])[
        "Attributes"
    ]["QueueArn"]
    table = boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": f"PIPELINE#{ENTITY_PIPELINE_ID}",
            "type": "PIPELINE",
            "pipeline_id": ENTITY_PIPELINE_ID,
            "tenant_id": TENANT_ID,
            "name": "entity-location-resolve-pipeline",
            "description": "test",
            "active": True,
            "status": "deployed",
            "current_version": 1,
            "state_machine_arn": FROZEN_VERSION_ARN.rsplit(":", 1)[0],
            "sqs_queue_arns": {ENTITY_QUEUE_NAME: queue_arn},
            "resource_manifest": json.dumps({"sfn_version_arn": FROZEN_VERSION_ARN}),
            "configuration": json.dumps(
                {
                    "nodes": [
                        {
                            "instance_id": "n_trigger01",
                            "node_type": "service-event-trigger",
                            "alias": "location_entity_created",
                            "category": "trigger",
                            "execution_pattern": "lambda",
                            "position": {"x": 0, "y": 0},
                            "configuration": {
                                "service": "media-lake.entities",
                                "event_types": ["EntityCreated"],
                                "accepts_subjects": accepts_subjects,
                            },
                        }
                    ],
                    "edges": [],
                    "settings": {},
                }
            ),
        }
    )
    return queue_url


def _create_typed_group(resolver, pipeline_id: str, resources: list[dict], form=None) -> dict:
    event = _make_event(
        "POST",
        "/pipelines/run-groups",
        body={
            "pipelineId": pipeline_id,
            "environmentId": "production",
            "resources": resources,
            "triggerFormValues": form or {},
        },
    )
    return _resolve(resolver, event)


LOCATION = {"resourceKind": "entity", "id": "ent-loc-1", "resourceType": "location"}
PERSON = {"resourceKind": "entity", "id": "ent-per-1", "resourceType": "person"}
IMAGE = {"resourceKind": "asset", "id": "img-1", "resourceType": "image"}


class TestTypedRunGroups:
    def test_entity_launch_records_typed_manifest_and_entity_envelope(self, env):
        queue_url = _seed_entity_pipeline(
            accepts_subjects=[{"kind": "entity", "types": ["location"]}]
        )
        result = _create_typed_group(env["resolver"], ENTITY_PIPELINE_ID, [LOCATION])
        assert result["statusCode"] == 201, result["body"]
        data = result["body"]["data"]
        assert data["resources"] == [
            {
                "resourceKind": "entity",
                "id": "ent-loc-1",
                "resourceType": "location",
                "status": "pending",
            }
        ]
        assert data["totalResources"] == 1
        # The asset-only reading of an entity-only group is honestly empty.
        assert data["assets"] == []
        assert data["totalAssets"] == 0

        # The manifest row is keyed by the entity's canonical ref key, never a bare id.
        row = (
            boto3.resource("dynamodb", region_name=REGION)
            .Table(PIPELINES_TABLE)
            .get_item(
                Key={
                    "PK": f"TENANT#{TENANT_ID}",
                    "SK": f"RUNGROUP#{data['runGroupId']}#SUBJECT#ENTITY#ent-loc-1",
                }
            )
        )["Item"]
        assert row["ref"] == {"kind": "entity", "entityId": "ent-loc-1"}
        assert row["entity_type"] == "location"
        assert "asset_type" not in row

        # One message: an entity subject, no asset anywhere.
        messages = _drain_queue(queue_url)
        assert len(messages) == 1
        detail = messages[0]["detail"]
        assert detail["subject_key"] == "ENTITY#ent-loc-1"
        assert "asset_id" not in detail
        assert detail["input_subjects"] == [{"kind": "entity", "entityId": "ent-loc-1"}]
        assert detail["envelope"]["subjects"] == [{"kind": "entity", "entityId": "ent-loc-1"}]

    def test_entity_on_an_asset_only_pipeline_is_refused_before_anything_is_written(self, env):
        """The asset-only pipeline (the fixture's manual trigger declares nothing)."""
        result = _create_typed_group(
            env["resolver"], PIPELINE_ID, [IMAGE, LOCATION], form={"quality": "high"}
        )
        assert result["statusCode"] == 400
        assert "does not accept 1 of the requested resources" in json.dumps(result["body"])
        assert "entity ent-loc-1" in json.dumps(result["body"])
        assert _drain_queue(env["queue_url"]) == []

    def test_wrong_entity_type_is_refused(self, env):
        _seed_entity_pipeline(accepts_subjects=[{"kind": "entity", "types": ["location"]}])
        result = _create_typed_group(env["resolver"], ENTITY_PIPELINE_ID, [PERSON])
        assert result["statusCode"] == 400

    def test_same_id_asset_and_entity_are_two_starts(self, env):
        queue_url = _seed_entity_pipeline(accepts_subjects=[{"kind": "asset"}, {"kind": "entity"}])
        twins = [
            {"resourceKind": "asset", "id": "shared-id", "resourceType": "image"},
            {"resourceKind": "entity", "id": "shared-id", "resourceType": "person"},
        ]
        result = _create_typed_group(env["resolver"], ENTITY_PIPELINE_ID, twins)
        assert result["statusCode"] == 201, result["body"]
        data = result["body"]["data"]
        assert [(r["resourceKind"], r["id"]) for r in data["resources"]] == [
            ("asset", "shared-id"),
            ("entity", "shared-id"),
        ]
        messages = _drain_queue(queue_url)
        names = {m["detail"]["execution_name"] for m in messages}
        assert len(names) == 2  # distinct idempotency keys
        subjects = [m["detail"]["envelope"]["subjects"][0] for m in messages]
        assert {"kind": "asset", "assetId": "shared-id"} in subjects
        assert {"kind": "entity", "entityId": "shared-id"} in subjects

    def test_worker_transitions_the_entity_slot_and_threads_the_entity_subject(
        self, env, monkeypatch
    ):
        from domain.run_group import RunGroupAssetStatus
        from infra.run_group_repository import RunGroupRepository

        queue_url = _seed_entity_pipeline(
            accepts_subjects=[{"kind": "entity", "types": ["location"]}]
        )
        rg_id = _create_typed_group(env["resolver"], ENTITY_PIPELINE_ID, [LOCATION])["body"][
            "data"
        ]["runGroupId"]
        messages = _drain_queue(queue_url)
        record = {"body": json.dumps(messages[0]), "messageId": "m-1"}

        import workers.trigger.handler as worker

        monkeypatch.setattr(worker, "RUN_GROUPS_TABLE", PIPELINES_TABLE)
        monkeypatch.setattr(worker, "EXECUTIONS_TABLE", "")
        monkeypatch.setattr(worker, "PIPELINE_ID", ENTITY_PIPELINE_ID)
        monkeypatch.setattr(worker, "TENANT_ID", TENANT_ID)
        monkeypatch.setattr(worker, "DATA_BUCKET", "test-bucket")
        monkeypatch.setattr(worker, "ENTRY_INSTANCE_IDS", ["n_first01"])
        monkeypatch.setattr(
            worker, "STATE_MACHINE_ARN", "arn:aws:states:us-east-1:123456789012:stateMachine:sm"
        )
        monkeypatch.setattr(worker, "_check_concurrent_executions", lambda *a, **k: True)
        monkeypatch.setattr(worker, "_write_trigger_payload", lambda *a, **k: "s3://x/t.json")
        monkeypatch.setattr(worker, "_write_first_node_input", lambda *a, **k: "s3://x/i.json")
        monkeypatch.setattr(worker, "_get_sfn_client", lambda: MagicMock())

        started: list[tuple[str, dict]] = []

        def _fake_start(sfn, arn, name, payload, source):
            started.append((name, payload))
            return f"arn:exec:{name}"

        monkeypatch.setattr(worker, "_start_execution", _fake_start)

        worker._process_record(record)
        assert len(started) == 1
        name, payload = started[0]
        context = payload["context"]
        # The run's subject is the entity ref; no asset is involved.
        assert context["input_subjects"] == [{"kind": "entity", "entityId": "ent-loc-1"}]
        assert not any(s.get("assetId") for s in context["input_subjects"])

        stored = RunGroupRepository(PIPELINES_TABLE).get(TENANT_ID, rg_id)
        entry = stored.subject("ENTITY#ent-loc-1")
        assert entry is not None
        assert entry.status is RunGroupAssetStatus.STARTED
        assert entry.execution_id == name
        assert entry.asset_id is None  # not an asset, never was

        # Duplicate delivery — dropped before any start.
        worker._process_record(record)
        assert len(started) == 1

    def test_retry_reports_typed_resources(self, env):
        from domain.run_group import RunGroupAssetStatus
        from infra.run_group_repository import RunGroupRepository

        queue_url = _seed_entity_pipeline(
            accepts_subjects=[{"kind": "entity", "types": ["location"]}]
        )
        rg_id = _create_typed_group(env["resolver"], ENTITY_PIPELINE_ID, [LOCATION])["body"][
            "data"
        ]["runGroupId"]
        _drain_queue(queue_url)
        repo = RunGroupRepository(PIPELINES_TABLE)
        assert repo.transition_subject(
            TENANT_ID,
            rg_id,
            "ENTITY#ent-loc-1",
            to_status=RunGroupAssetStatus.FAILED_START,
            error_class="TimeoutError",
        )
        result = _resolve(
            env["resolver"],
            _make_event(
                "POST",
                f"/pipelines/run-groups/{rg_id}/retry-failed",
                path_params={"runGroupId": rg_id},
            ),
        )
        assert result["statusCode"] == 200
        assert result["body"]["data"]["retriedResources"] == [
            {"resourceKind": "entity", "id": "ent-loc-1"}
        ]
        assert result["body"]["data"]["retriedAssetIds"] == []
        messages = _drain_queue(queue_url)
        assert len(messages) == 1
        assert messages[0]["detail"]["envelope"]["subjects"] == [
            {"kind": "entity", "entityId": "ent-loc-1"}
        ]

    def test_get_reports_typed_resources_and_counts(self, env):
        _seed_entity_pipeline(accepts_subjects=[{"kind": "asset"}, {"kind": "entity"}])
        rg_id = _create_typed_group(env["resolver"], ENTITY_PIPELINE_ID, [IMAGE, LOCATION])["body"][
            "data"
        ]["runGroupId"]
        result = _resolve(
            env["resolver"],
            _make_event("GET", f"/pipelines/run-groups/{rg_id}", path_params={"runGroupId": rg_id}),
        )
        data = result["body"]["data"]
        assert [(r["resourceKind"], r["id"]) for r in data["resources"]] == [
            ("asset", "img-1"),
            ("entity", "ent-loc-1"),
        ]
        assert data["totalResources"] == 2
        assert data["assets"] == [{"assetId": "img-1", "status": "pending"}]
        assert data["totalAssets"] == 1
        assert data["counts"]["pending"] == 2


def _seed_downstream(*, source_pipelines: list[str], node_type: str = "request-download") -> None:
    """A deployed pipeline whose batch-settled-trigger reacts to PIPELINE_ID's batches."""
    table = boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT_ID}",
            "SK": "PIPELINE#pipe-batch-download",
            "type": "PIPELINE",
            "pipeline_id": "pipe-batch-download",
            "tenant_id": TENANT_ID,
            "name": "Batch Download",
            "description": "zips a settled batch",
            "active": True,
            "status": "deployed",
            "current_version": 1,
            "state_machine_arn": "arn:aws:states:us-east-1:123456789012:stateMachine:dl",
            "sqs_queue_arns": {},
            "resource_manifest": json.dumps({}),
            "configuration": json.dumps(
                {
                    "nodes": [
                        {
                            "instance_id": "n_batch",
                            "node_type": "batch-settled-trigger",
                            "alias": "batch_trigger",
                            "category": "trigger",
                            "execution_pattern": "eventbridge",
                            "position": {"x": 0, "y": 0},
                            "configuration": {
                                "batch_kinds": ["run_group"],
                                "source_pipelines": source_pipelines,
                            },
                        },
                        {
                            "instance_id": "n_dl",
                            "node_type": node_type,
                            "alias": "download",
                            "category": "asset_operations",
                            "execution_pattern": "lambda",
                            "position": {"x": 200, "y": 0},
                            "configuration": {},
                        },
                    ],
                    "edges": [],
                    "settings": {},
                }
            ),
        }
    )


class TestDownstreamPermissionCheck:
    """A batch whose downstream downloads on the creator's behalf needs the creator's scope."""

    def test_creator_with_the_scope_starts(self, env):
        _seed_downstream(source_pipelines=[PIPELINE_ID])
        assert _create_group(env["resolver"], ["a-1"])["statusCode"] == 201

    def test_creator_without_the_scope_is_refused_before_anything_is_created(
        self, env, monkeypatch
    ):
        _seed_downstream(source_pipelines=[PIPELINE_ID])
        monkeypatch.setattr(_MockCtx, "permissions", ["pipelines:trigger", "assets:read"])
        result = _create_group(env["resolver"], ["a-1"])
        assert result["statusCode"] == 403
        assert "assets:download" in str(result["body"]) and "Batch Download" in str(result["body"])
        assert _drain_queue(env["queue_url"]) == []

    def test_wildcard_grants_satisfy_the_scope(self, env, monkeypatch):
        _seed_downstream(source_pipelines=[PIPELINE_ID])
        monkeypatch.setattr(_MockCtx, "permissions", ["pipelines:trigger", "assets:*"])
        assert _create_group(env["resolver"], ["a-1"])["statusCode"] == 201

    def test_a_downstream_for_another_pipeline_does_not_apply(self, env, monkeypatch):
        _seed_downstream(source_pipelines=["pipe-other"])
        monkeypatch.setattr(_MockCtx, "permissions", ["pipelines:trigger"])
        assert _create_group(env["resolver"], ["a-1"])["statusCode"] == 201

    def test_an_unfiltered_downstream_applies_to_every_pipeline(self, env, monkeypatch):
        _seed_downstream(source_pipelines=[])
        monkeypatch.setattr(_MockCtx, "permissions", ["pipelines:trigger"])
        assert _create_group(env["resolver"], ["a-1"])["statusCode"] == 403

    def test_a_downstream_without_actor_nodes_needs_nothing(self, env, monkeypatch):
        _seed_downstream(source_pipelines=[PIPELINE_ID], node_type="send-email")
        monkeypatch.setattr(_MockCtx, "permissions", ["pipelines:trigger"])
        assert _create_group(env["resolver"], ["a-1"])["statusCode"] == 201

"""Read-only pipeline state routes (spec pipeline-state-live-entities).

``GET /pipelines/{id}/state`` lists groups or document summaries and
``GET /pipelines/{id}/state/document`` returns one value; sensitive values are
withheld from a caller who cannot edit the pipeline, large ones are not
returned, and cursors are confined to the addressed pipeline and scope.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import boto3
import pytest
from domain import state_keys as k
from domain.models import PipelineStateSettings, StateScopeSettings
from infra.pipeline_state_repository import PipelineStateRepository
from moto import mock_aws

import pipelines.api.routes.pipeline_state as ps
from shared_utilities.pagination import encode_cursor

REGION = "us-east-1"
TABLE = "ml-dev-pipeline-trigger-state"
BUCKET = "ml-dev-pipeline-data"
TENANT, PIPELINE = "tenant-test", "pipe-1"
GROUP = "01a1d51f5cab_9b7c045a44bd"


def _pipeline(*, deployed=(1, 4), defined_epoch=1, defined_partitions=4, state=True):
    settings = SimpleNamespace(
        state=PipelineStateSettings(
            epoch=defined_epoch,
            partitions=defined_partitions,
            group_key="{{trigger.subject.assetId}}",
            scopes={"pipeline": StateScopeSettings(ttl_days=30, max_document_bytes=4194304)},
        )
        if state
        else None
    )
    manifest = {"state_epoch": deployed[0], "state_partitions": deployed[1]} if deployed else None
    return SimpleNamespace(
        pipeline_id=PIPELINE,
        tenant_id=TENANT,
        configuration=SimpleNamespace(settings=settings),
        resource_manifest=manifest,
    )


def _put(table, *, name, ns="e1", partitions=4, group=GROUP, sensitive=False, doc=None, **extra):
    gk = k.encode_group(group)
    key = k.state_key(
        tenant_id=TENANT,
        pipeline_id=PIPELINE,
        partitions=partitions,
        scope="pipeline",
        ns=ns,
        gk=gk,
        name=name,
    )
    body = json.dumps(doc if doc is not None else {"open": [1, 2]})
    table.put_item(
        Item={
            **key,
            "type": "PIPELINE_STATE",
            "scope": "pipeline",
            "kind": "doc",
            "tenant_id": TENANT,
            "pipeline_id": PIPELINE,
            "gk": gk,
            "group": group,
            "name": name,
            "revision": 3,
            "doc": body,
            "doc_bytes": len(body),
            "sensitive": sensitive,
            "writer": {"node_id": "live-hour-advance-prepare", "execution_id": "x-1"},
            "updated_at": "2026-11-19T10:00:00Z",
            "ttl": int(time.time()) + 3600,
            **extra,
        }
    )


@pytest.fixture
def app(monkeypatch):
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=REGION)
        ddb.create_table(
            TableName=TABLE,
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
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET)
        monkeypatch.setenv("PIPELINE_DATA_BUCKET", BUCKET)
        repo = PipelineStateRepository(TABLE, bucket=BUCKET, dynamodb_resource=ddb, s3_client=s3)
        holder = SimpleNamespace(pipeline=_pipeline())
        monkeypatch.setattr(ps, "_state_repository", repo)
        monkeypatch.setattr(
            ps,
            "_pipe_repository",
            SimpleNamespace(get=lambda t, p: holder.pipeline if t == TENANT else None),
        )

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        from shared_utilities import register_exception_handlers
        from shared_utilities.request_context import (
            RequestContext,
            clear_request_context,
            set_request_context,
        )

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        ps.register_pipeline_state_routes(resolver)
        set_request_context(RequestContext(tenant_id=TENANT, user_id="u-1"))
        try:
            yield SimpleNamespace(resolver=resolver, table=ddb.Table(TABLE), s3=s3, holder=holder)
        finally:
            clear_request_context()


def _get(app, path, query):
    full = f"/pipelines/{PIPELINE}/{path}"
    event = {
        "httpMethod": "GET",
        "path": full,
        "resource": full,
        "pathParameters": {"pipelineId": PIPELINE},
        "queryStringParameters": query,
        "headers": {"Content-Type": "application/json"},
        "body": None,
        "isBase64Encoded": False,
        "requestContext": {"stage": "test", "requestId": "r-1", "identity": {}},
        "stageVariables": None,
    }
    response = app.resolver.resolve(event, {})
    return response["statusCode"], json.loads(response.get("body") or "{}")


def test_lists_groups_without_a_group_and_documents_with_one(app):
    _put(app.table, name="hour")
    _put(app.table, name="names")
    status, body = _get(app, "state", {"scope": "pipeline"})
    assert status == 200
    data = body["data"]
    assert data["stateEnabled"] is True and data["ns"] == "e1" and data["partitions"] == 4
    assert [g["group"] for g in data["groups"]] == [GROUP]
    assert data["groups"][0]["documents"] == 2

    status, body = _get(app, "state", {"scope": "pipeline", "group": GROUP})
    assert status == 200
    items = body["data"]["items"]
    assert [i["name"] for i in items] == ["hour", "names"]
    assert items[0]["revision"] == 3
    assert items[0]["writer"]["nodeId"] == "live-hour-advance-prepare"
    assert "value" not in items[0] and "doc" not in items[0]


def test_document_returns_the_value_with_its_keys_untouched(app):
    _put(app.table, name="hour", doc={"open_segments": [{"start_ms": 1}]})
    status, body = _get(
        app, "state/document", {"scope": "pipeline", "group": GROUP, "name": "hour"}
    )
    assert status == 200
    data = body["data"]
    assert data["value"] == {"open_segments": [{"start_ms": 1}]}
    assert data["redacted"] is False and data["truncated"] is False


def test_sensitive_value_is_withheld_without_edit_rights(app, monkeypatch):
    _put(app.table, name="voice", sensitive=True)
    monkeypatch.setattr(ps, "is_authorized", lambda action, pipeline: action != "edit")
    status, body = _get(
        app, "state/document", {"scope": "pipeline", "group": GROUP, "name": "voice"}
    )
    assert status == 200
    assert body["data"]["redacted"] is True and body["data"]["value"] is None
    # Listed, though: sensitive documents are visible, only their bodies are not.
    _, listing = _get(app, "state", {"scope": "pipeline", "group": GROUP})
    assert listing["data"]["items"][0]["sensitive"] is True


def test_value_over_one_mebibyte_is_not_returned(app):
    _put(app.table, name="hour", doc_bytes=2 * 1024 * 1024)
    _, body = _get(app, "state/document", {"scope": "pipeline", "group": GROUP, "name": "hour"})
    assert body["data"]["truncated"] is True and body["data"]["value"] is None


def test_overflow_outside_the_pipeline_prefix_is_never_read(app):
    other = f"s3://{BUCKET}/pipeline-state/other-tenant/{PIPELINE}/x.json"
    app.s3.put_object(Bucket=BUCKET, Key=other.split("/", 3)[3], Body=b'{"leak": true}')
    _put(app.table, name="hour", overflow_uri=other, doc=None)
    status, body = _get(
        app, "state/document", {"scope": "pipeline", "group": GROUP, "name": "hour"}
    )
    assert status == 503
    assert "leak" not in json.dumps(body)


def test_test_namespace_reads_the_definition(app):
    _put(app.table, name="hour", ns="t2", partitions=2)
    app.holder.pipeline = _pipeline(deployed=(1, 4), defined_epoch=2, defined_partitions=2)
    _, body = _get(app, "state", {"scope": "pipeline", "ns": "test", "group": GROUP})
    assert body["data"]["ns"] == "t2"
    assert [i["name"] for i in body["data"]["items"]] == ["hour"]


def test_pipeline_without_state_reports_it(app):
    app.holder.pipeline = _pipeline(deployed=None, state=False)
    status, body = _get(app, "state", {"scope": "pipeline"})
    assert status == 200 and body["data"]["stateEnabled"] is False


@pytest.mark.parametrize(
    ("query", "code"),
    [
        ({"scope": "everything"}, "PIPE_STATE_SCOPE_INVALID"),
        ({"scope": "step"}, "PIPE_STATE_ADDRESS_INVALID"),
        ({"scope": "execution"}, "PIPE_STATE_ADDRESS_INVALID"),
        ({"scope": "pipeline", "limit": "0"}, "PIPE_STATE_LIMIT_INVALID"),
        ({"scope": "pipeline", "limit": "101"}, "PIPE_STATE_LIMIT_INVALID"),
        ({"scope": "pipeline", "cursor": "%%%not-base64"}, "PIPE_STATE_CURSOR_INVALID"),
        ({"scope": "pipeline", "ns": "e7"}, "PIPE_STATE_ADDRESS_INVALID"),
    ],
)
def test_invalid_requests_are_400_with_their_code(app, query, code):
    status, body = _get(app, "state", query)
    assert status == 400
    assert code in json.dumps(body)


def test_a_cursor_for_another_pipeline_is_refused(app):
    foreign = encode_cursor({"PK": k.state_pk("other-tenant", PIPELINE, 0), "SK": "PS#e1#G#g#N#a"})
    status, body = _get(app, "state", {"scope": "pipeline", "group": GROUP, "cursor": foreign})
    assert status == 400 and "PIPE_STATE_CURSOR_INVALID" in json.dumps(body)
    shard_out = encode_cursor({"shard": 9, "after_gk": ""})
    status, _ = _get(app, "state", {"scope": "pipeline", "cursor": shard_out})
    assert status == 400


def test_missing_document_is_404(app):
    status, body = _get(
        app, "state/document", {"scope": "pipeline", "group": GROUP, "name": "nothing"}
    )
    assert status == 404 and "PIPE_STATE_DOCUMENT_NOT_FOUND" in json.dumps(body)


def test_routes_offer_no_write():
    import inspect

    source = inspect.getsource(ps)
    for verb in ("@app.post", "@app.put", "@app.patch", "@app.delete"):
        assert verb not in source


def test_an_ungrouped_pipeline_is_addressed_by_its_sentinel_gk(app):
    # An ungrouped pipeline's raw group is empty; its rows live under gk "_".
    _put(app.table, name="totals", group="")
    _, groups = _get(app, "state", {"scope": "pipeline"})
    (only,) = groups["data"]["groups"]
    assert only["gk"] == "_"
    _, docs = _get(app, "state", {"scope": "pipeline", "gk": only["gk"]})
    assert [i["name"] for i in docs["data"]["items"]] == ["totals"]
    status, doc = _get(app, "state/document", {"scope": "pipeline", "name": "totals"})
    assert status == 200 and doc["data"]["value"] == {"open": [1, 2]}
    status, body = _get(app, "state", {"scope": "pipeline", "gk": "has#hash"})
    assert status == 400 and "PIPE_STATE_ADDRESS_INVALID" in json.dumps(body)

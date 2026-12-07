"""Compound-trigger reconciler — the repair path (story A1-6).

Exercises the two repairs against moto DynamoDB/SQS with the assets API stubbed:
re-drive of a stuck start, backfill of a single lost condition, and the grace
period that keeps the reconciler out of the live path's way. Rows are found through
the sparse ``OPEN`` index, whose sort key starts with the row's last write time, so
a pass "an hour from now" sees every row written by the test as past the grace.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import boto3
from domain.trigger_conditions import (
    Observation,
    TriggerSpec,
    TriggerState,
    TriggerStatus,
    apply_observation,
    mark_started,
)
from infra.trigger_state_repository import TriggerStateRepository
from moto import mock_aws

from shared_utilities import service_urls as _service_urls

REGION = "us-east-1"
STATE_TABLE = "mlake-test-trigger-state"
PIPELINES_TABLE = "mlake-test-pipelines"
QUEUE_NAME = "mlake-test-pipe-x-trigger"
TENANT = "t-1"
PIPELINE = "pipe-x"
TRIGGER = "n_join"
ASSET = "asset-1"

CONDITIONS = {
    "conditions": [
        {
            "id": "proxy",
            "kind": "representation",
            "purposes": ["proxy/viewing"],
            "componentKinds": ["video"],
        },
        {"id": "diarization", "kind": "metadata", "namespace": "speech.diarization"},
    ],
    "pairing": {"requireSharedSource": False},
}


def _table(ddb, name: str, *, open_index: bool = False):
    extra: dict = {}
    attributes = [
        {"AttributeName": "PK", "AttributeType": "S"},
        {"AttributeName": "SK", "AttributeType": "S"},
    ]
    if open_index:
        attributes += [
            {"AttributeName": "open_pk", "AttributeType": "S"},
            {"AttributeName": "open_sk", "AttributeType": "S"},
        ]
        extra["GlobalSecondaryIndexes"] = [
            {
                "IndexName": "OPEN",
                "KeySchema": [
                    {"AttributeName": "open_pk", "KeyType": "HASH"},
                    {"AttributeName": "open_sk", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ]
    return ddb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=attributes,
        BillingMode="PAY_PER_REQUEST",
        **extra,
    )


def _later() -> datetime:
    """A pass run long after the test wrote its rows (past the grace period)."""
    return datetime.now(UTC) + timedelta(hours=1)


def _seed_pipeline(ddb, queue_arn: str) -> None:
    ddb.Table(PIPELINES_TABLE).put_item(
        Item={
            "PK": f"TENANT#{TENANT}",
            "SK": f"PIPELINE#{PIPELINE}",
            "pipeline_id": PIPELINE,
            "tenant_id": TENANT,
            "status": "deployed",
            "resource_manifest": json.dumps({"sqs_queue_arn": queue_arn}),
            "configuration": json.dumps(
                {
                    "nodes": [
                        {
                            "instanceId": TRIGGER,
                            "nodeType": "asset-conditions-trigger",
                            "configuration": CONDITIONS,
                        }
                    ],
                    "edges": [],
                }
            ),
        }
    )


def _spec() -> TriggerSpec:
    return TriggerSpec.from_config(TRIGGER, CONDITIONS)


def _fresh(spec: TriggerSpec) -> TriggerState:
    return TriggerState(
        tenant_id=TENANT,
        pipeline_id=PIPELINE,
        trigger_instance_id=TRIGGER,
        asset_id=ASSET,
        fingerprint=spec.fingerprint(),
    )


def _old(minutes: int = 60) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


class _Env:
    def __init__(self):
        import pipelines.workers.trigger_reconciler.handler as r

        self.r = r
        self.ddb = boto3.resource("dynamodb", region_name=REGION)
        _table(self.ddb, STATE_TABLE, open_index=True)
        _table(self.ddb, PIPELINES_TABLE)
        self.sqs = boto3.client("sqs", region_name=REGION)
        self.queue_url = self.sqs.create_queue(QueueName=QUEUE_NAME)["QueueUrl"]
        queue_arn = self.sqs.get_queue_attributes(
            QueueUrl=self.queue_url, AttributeNames=["QueueArn"]
        )["Attributes"]["QueueArn"]
        _seed_pipeline(self.ddb, queue_arn)
        self.repo = TriggerStateRepository(STATE_TABLE, dynamodb_resource=self.ddb)
        self._patches = [
            patch.object(r, "TRIGGER_STATE_TABLE", STATE_TABLE),
            patch.object(r, "PIPELINES_TABLE", PIPELINES_TABLE),
            # The shared endpoint, read lazily (and cached) by service_urls.
            patch.dict("os.environ", {"PLATFORM_API_BASE_URL": "https://api.example/v1"}),
            patch.object(_service_urls, "_resolved_base_url", ""),
            patch.object(r, "_repo", None),
            patch.object(r, "_ddb", self.ddb),
            patch.object(r, "_sqs", self.sqs),
        ]

    def __enter__(self):
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in reversed(self._patches):
            p.stop()
        return False

    def messages(self) -> list[dict]:
        out = self.sqs.receive_message(QueueUrl=self.queue_url, MaxNumberOfMessages=10).get(
            "Messages", []
        )
        return [json.loads(m["Body"]) for m in out]


@mock_aws
def test_redrives_an_eligible_row_that_never_started():
    with _Env() as env:
        spec = _spec()
        s = _fresh(spec)
        s = apply_observation(spec, s, "proxy", Observation("rep-p", 1, seen_at=_old())).state
        s = apply_observation(
            spec, s, "diarization", Observation("speech.diarization", 2, seen_at=_old())
        ).state
        assert s.status is TriggerStatus.ELIGIBLE
        env.repo.put(s, now_epoch=1)

        report = env.r.reconcile(now=_later())
        assert report.redriven == 1
        (msg,) = env.messages()
        assert msg["detail-type"] == "TriggerReconcileRequested"
        assert msg["detail"]["asset_id"] == ASSET
        assert msg["detail"]["execution_name"] == s.execution_name
        assert msg["detail"]["envelope"]["subject"]["assetId"] == ASSET


@mock_aws
def test_redrives_an_expired_lease_but_not_a_live_one():
    with _Env() as env:
        spec = _spec()
        s = _fresh(spec)
        s = apply_observation(spec, s, "proxy", Observation("rep-p", 1, seen_at=_old())).state
        s = apply_observation(
            spec, s, "diarization", Observation("speech.diarization", 2, seen_at=_old())
        ).state
        from dataclasses import replace

        live = replace(
            s,
            status=TriggerStatus.PENDING_START,
            lease_owner="w",
            lease_expires_at=(datetime.now(UTC) + timedelta(minutes=5))
            .isoformat()
            .replace("+00:00", "Z"),
        )
        env.repo.put(live, now_epoch=1)
        assert env.r.reconcile(now=_later()).redriven == 0
        assert env.messages() == []

        expired = replace(live, lease_expires_at=_old(), revision=1)
        env.repo.put(expired, now_epoch=2)
        assert env.r.reconcile(now=_later()).redriven == 1


@mock_aws
def test_recent_rows_are_left_to_the_live_path():
    """Grace period: a row observed seconds ago is not the reconciler's business."""
    with _Env() as env:
        spec = _spec()
        s = _fresh(spec)
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        s = apply_observation(spec, s, "proxy", Observation("rep-p", 1, seen_at=now)).state
        s = apply_observation(
            spec, s, "diarization", Observation("speech.diarization", 2, seen_at=now)
        ).state
        env.repo.put(s, now_epoch=1)
        report = env.r.reconcile()
        assert report.redriven == 0
        assert report.scanned == 0  # the index query's age condition leaves it out


@mock_aws
def test_backfills_a_single_lost_condition_and_redrives():
    """The lost-publish window: the proxy event never arrived but the proxy exists."""
    with _Env() as env:
        spec = _spec()
        s = _fresh(spec)
        s = apply_observation(
            spec, s, "diarization", Observation("speech.diarization", 3, seen_at=_old())
        ).state
        assert s.status is TriggerStatus.PENDING
        env.repo.put(s, now_epoch=1)

        asset_tree = {
            "representations": [
                {
                    "representationId": "rep-thumb",
                    "purposes": ["still/thumbnail"],
                    "versionId": "ver-t1",
                    "components": [],
                },
                {
                    "representationId": "rep-proxy",
                    "purposes": ["proxy/viewing"],
                    "versionId": "ver-p2",
                    "derivedFrom": {"representationId": "rep-src"},
                    "components": [{"kind": "video"}],
                },
            ]
        }
        with patch.object(env.r, "_asset_get", return_value=asset_tree) as get:
            report = env.r.reconcile(now=_later())
        get.assert_called_once()
        assert "include=representations" in get.call_args.args[1]
        assert report.backfilled == 1
        assert report.redriven == 1

        row = env.repo.get(TENANT, PIPELINE, TRIGGER, ASSET, fingerprint=spec.fingerprint())
        assert row.status is TriggerStatus.ELIGIBLE
        assert row.observed["proxy"].id == "rep-proxy"
        assert row.observed["proxy"].version_id == "ver-p2"
        assert row.observed["proxy"].derived_from == "rep-src"
        (msg,) = env.messages()
        assert msg["detail"]["execution_name"] == row.execution_name


@mock_aws
def test_backfill_miss_when_the_fact_does_not_hold_yet():
    with _Env() as env:
        spec = _spec()
        s = _fresh(spec)
        s = apply_observation(spec, s, "proxy", Observation("rep-p", 1, seen_at=_old())).state
        env.repo.put(s, now_epoch=1)
        # Namespace exists but nothing is at production.
        with patch.object(
            env.r,
            "_asset_get",
            return_value={
                "namespaces": [{"namespace": "speech.diarization", "activeVersion": None}]
            },
        ):
            report = env.r.reconcile(now=_later())
        assert report.backfill_misses == 1
        assert report.backfilled == 0
        assert env.messages() == []


@mock_aws
def test_rows_missing_every_condition_are_not_polled():
    with _Env() as env:
        spec = _spec()
        env.repo.put(_fresh(spec), now_epoch=1)  # nothing observed
        with patch.object(env.r, "_asset_get") as get:
            report = env.r.reconcile(now=_later())
        get.assert_not_called()
        assert report.scanned == 1 and report.backfilled == 0


@mock_aws
def test_started_rows_are_ignored_and_missing_pipeline_is_skipped():
    with _Env() as env:
        spec = _spec()
        s = _fresh(spec)
        s = apply_observation(spec, s, "proxy", Observation("rep-p", 1, seen_at=_old())).state
        s = apply_observation(
            spec, s, "diarization", Observation("speech.diarization", 2, seen_at=_old())
        ).state
        env.repo.put(mark_started(s), now_epoch=1)
        # A row for a pipeline that no longer exists.
        from dataclasses import replace

        orphan = replace(
            _fresh(spec), pipeline_id="pipe-gone", status=TriggerStatus.ELIGIBLE, execution_name="x"
        )
        env.repo.put(orphan, now_epoch=1)
        report = env.r.reconcile(now=_later())
        assert report.scanned == 1  # a started row is not in the OPEN index
        assert report.skipped_no_pipeline == 1
        assert report.redriven == 0


@mock_aws
def test_the_admission_ledger_row_is_not_read_as_a_trigger_state():
    """The trigger's CONC# ledger shares the table and has no status attribute."""
    with _Env() as env:
        spec = _spec()
        s = _fresh(spec)
        s = apply_observation(spec, s, "proxy", Observation("rep-p", 1, seen_at=_old())).state
        s = apply_observation(
            spec, s, "diarization", Observation("speech.diarization", 2, seen_at=_old())
        ).state
        env.repo.put(s, now_epoch=1)
        env.ddb.Table(STATE_TABLE).put_item(
            Item={
                "PK": f"TENANT#{TENANT}",
                "SK": f"CONC#{PIPELINE}",
                "reservations": {"run-0": 1},
                "revision": 1,
                "ttl": 3600,
            }
        )

        # Past the grace period, so the trigger row is due a redrive.
        report = env.r.reconcile(now=_later())

        assert report.scanned == 1
        assert report.redriven == 1
        assert report.errors == []


def test_observation_from_asset_state_metadata_reads_active_version():
    import pipelines.workers.trigger_reconciler.handler as r

    cond = _spec().conditions[1]
    with patch.object(
        r,
        "_asset_get",
        return_value={"namespaces": [{"namespace": "speech.diarization", "activeVersion": 9}]},
    ):
        obs = r.observation_from_asset_state(cond, TENANT, ASSET)
    assert obs is not None and obs.version == 9 and obs.id == "speech.diarization"


def test_observation_from_asset_state_representation_reads_through_the_shared_mapping():
    """One mapping (``observation_from_asset_read``) serves the backfill and the
    trigger worker's explicit starts, so the two cannot disagree about a read."""
    import pipelines.workers.trigger_reconciler.handler as r

    cond = _spec().conditions[0]
    asset = {
        "representations": [
            {
                "representationId": "rep-proxy",
                "versionId": "ver-p2",
                "purposes": ["proxy/viewing"],
                "components": [{"kind": "video"}],
                "derivedFrom": {"representationId": "rep-src"},
            }
        ]
    }
    with patch.object(r, "_asset_get", return_value=asset) as get:
        obs = r.observation_from_asset_state(cond, TENANT, ASSET)
    get.assert_called_once_with(TENANT, f"assets/{ASSET}?include=representations")
    assert (obs.id, obs.version_id, obs.derived_from, obs.event_id) == (
        "rep-proxy",
        "ver-p2",
        "rep-src",
        "reconciler",
    )


def test_handler_refuses_without_config():
    from unittest.mock import MagicMock

    import pipelines.workers.trigger_reconciler.handler as r

    with patch.object(r, "TRIGGER_STATE_TABLE", ""):
        assert r.handler({}, MagicMock())["ok"] is False

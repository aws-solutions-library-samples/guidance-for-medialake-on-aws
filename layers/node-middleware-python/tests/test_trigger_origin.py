"""Tests for ``trigger_origin``: which connector, if any, started this run.

The trigger worker writes ``{execution_prefix}trigger/payload.json``: the normalized
trigger output plus the untouched event under ``_raw``. The reader must use the
normalized part only (``origin.kind``, ``params.connectorId``), never ``_raw``.
S3 is moto-backed; nothing leaves the process.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from medialake_node_core.s3_helpers import S3Helpers
from medialake_node_core.trigger_origin import TriggerOrigin, trigger_origin

from .conftest import DATA_BUCKET, EXECUTION_ID, PIPELINE_ID, TENANT_ID

_PREFIX = f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/"


def _ctx(s3_client: Any) -> Any:
    s3 = S3Helpers(
        bucket=DATA_BUCKET,
        tenant_id=TENANT_ID,
        pipeline_id=PIPELINE_ID,
        execution_id=EXECUTION_ID,
        correlation_id="c-1",
        s3_client=s3_client,
        execution_prefix=_PREFIX,
    )
    return SimpleNamespace(s3=s3)


def _seed(s3_client: Any, body: Any) -> None:
    s3_client.put_object(
        Bucket=DATA_BUCKET,
        Key=f"{_PREFIX}trigger/payload.json",
        Body=json.dumps(body).encode("utf-8"),
    )


def _connector_raw(connector_id: str) -> dict[str, Any]:
    return {
        "source": "media-lake.connectors",
        "detail": {
            "envelope": {
                "origin": {"kind": "connector"},
                "params": {"connectorId": connector_id},
            }
        },
    }


def test_connector_run_names_its_connector(s3_client: Any) -> None:
    _seed(
        s3_client,
        {
            "subject": {"assetId": "a-1"},
            "subjects": [],
            "params": {"connectorId": "conn-1"},
            "origin": {"kind": "connector"},
            "_raw": _connector_raw("conn-1"),
        },
    )

    assert trigger_origin(_ctx(s3_client)) == TriggerOrigin(kind="connector", connector_id="conn-1")


def test_reads_the_normalized_part_never_raw(s3_client: Any) -> None:
    """A conflicting ``_raw`` must not change the answer either way."""
    _seed(
        s3_client,
        {
            "params": {"connectorId": "conn-normalized"},
            "origin": {"kind": "connector"},
            "_raw": _connector_raw("conn-raw"),
        },
    )
    assert trigger_origin(_ctx(s3_client)).connector_id == "conn-normalized"

    # A manual run whose _raw claims a connector is still empty.
    _seed(
        s3_client,
        {"params": {}, "origin": {"kind": "manual"}, "_raw": _connector_raw("conn-raw")},
    )
    assert trigger_origin(_ctx(s3_client)) == TriggerOrigin()


@pytest.mark.parametrize("kind", ["manual", "schedule", "service-event"])
def test_runs_without_a_connector_are_empty(s3_client: Any, kind: str) -> None:
    _seed(s3_client, {"params": {"connectorId": "conn-1"}, "origin": {"kind": kind}})

    origin = trigger_origin(_ctx(s3_client))

    assert origin == TriggerOrigin()
    assert not origin


def test_missing_payload_is_empty(s3_client: Any) -> None:
    assert trigger_origin(_ctx(s3_client)) == TriggerOrigin()


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"origin": "connector", "params": {"connectorId": "c"}},
        {"origin": {"kind": "connector"}, "params": "c"},
        {"origin": {"kind": "connector"}, "params": {"connectorId": 7}},
        {"origin": {"kind": "connector"}, "params": {}},
    ],
    ids=["list", "origin-not-dict", "params-not-dict", "id-not-str", "no-id"],
)
def test_malformed_payload_is_empty(s3_client: Any, body: Any) -> None:
    _seed(s3_client, body)

    assert trigger_origin(_ctx(s3_client)) == TriggerOrigin()


def test_other_read_errors_raise(s3_client: Any) -> None:
    """Only a missing object reads as empty; access denied must not look like 'no connector'."""

    class _DeniedError(Exception):
        def __init__(self, message: str) -> None:
            super().__init__(message)
            self.response = {"Error": {"Code": "AccessDenied"}}

    class _S3:
        bucket = DATA_BUCKET
        execution_prefix = _PREFIX

        def get_json(self, uri: str) -> Any:
            raise _DeniedError("denied")

    with pytest.raises(_DeniedError):
        trigger_origin(SimpleNamespace(s3=_S3()))


def test_reads_the_execution_prefix_key(s3_client: Any) -> None:
    seen: list[str] = []

    class _S3:
        bucket = DATA_BUCKET
        execution_prefix = _PREFIX

        def get_json(self, uri: str) -> Any:
            seen.append(uri)
            return {}

    trigger_origin(SimpleNamespace(s3=_S3()))

    assert seen == [f"s3://{DATA_BUCKET}/{_PREFIX}trigger/payload.json"]


def test_context_without_s3_is_a_bug() -> None:
    with pytest.raises(RuntimeError):
        trigger_origin(SimpleNamespace(s3=None))

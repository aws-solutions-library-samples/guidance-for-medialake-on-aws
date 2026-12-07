"""The audit service's S3 Tables cold tier and 3).

Every platform event reaches DynamoDB and OpenSearch through the ingest queue,
and the long-term copy through a second queue on the same rule: the archiver
MERGEs each batch into the audit namespace's ``events`` table. Access is IAM
and Lake Formation rules only; there is no Object Lock bucket.
"""

from __future__ import annotations

import json

import pytest

D = "audit"


@pytest.fixture(scope="module")
def template():
    import importlib

    mod = importlib.import_module(f"tests.stacks.test_{D}_service_stack")
    return mod._create_stack()


def _functions(template):
    return template.find_resources("AWS::Lambda::Function")


def _archiver(template):
    (fn,) = [
        f
        for f in _functions(template).values()
        if f"archive_{D}_events" in json.dumps(f["Properties"].get("Handler", ""))
        or "archiver" in json.dumps(f["Properties"].get("FunctionName", ""))
    ]
    return fn


def test_the_cold_table_is_the_published_schema(template) -> None:
    from constants import ColdTier

    assert ColdTier.AUDIT_EVENTS_TABLE == "events"
    assert ColdTier.AUDIT_EVENTS_KEY_COLUMNS == ("tenant_id", "event_id")
    namespaces = template.find_resources("AWS::S3Tables::Namespace")
    assert len(namespaces) == 1
    (ns,) = namespaces.values()
    assert D in json.dumps(ns["Properties"]["Namespace"])
    tables = [
        r
        for r in template.find_resources("Custom::ColdTierIcebergTable").values()
        if r["Properties"].get("TableName") == "events"
    ]
    assert len(tables) == 1


def test_the_rule_feeds_both_queues(template) -> None:
    rules = [
        r
        for r in template.find_resources("AWS::Events::Rule").values()
        if r["Properties"].get("EventPattern", {}).get("source") == [{"prefix": "media-lake."}]
        and set(r["Properties"]["EventPattern"]).issubset({"source", "detail-type"})
        and len(r["Properties"]["Targets"]) == 2
    ]
    (rule,) = rules
    assert len(rule["Properties"]["Targets"]) == 2


def test_the_archiver_is_single_flight_and_batched(template) -> None:
    fn = _archiver(template)
    assert fn["Properties"]["ReservedConcurrentExecutions"] == 1
    env = fn["Properties"]["Environment"]["Variables"]
    assert {"COLD_CATALOG", "COLD_NAMESPACE", "COLD_TABLE", "COLD_WORKGROUP"} <= set(env)
    mappings = [
        m["Properties"]
        for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
        if m["Properties"].get("BatchSize") == 100
    ]
    assert len(mappings) == 1
    assert mappings[0]["MaximumBatchingWindowInSeconds"] == 60
    assert mappings[0]["FunctionResponseTypes"] == ["ReportBatchItemFailures"]


def test_the_erasure_worker_can_delete_cold_rows(template) -> None:
    (deprov,) = [
        f
        for f in _functions(template).values()
        if f["Properties"].get("Environment", {}).get("Variables", {}).get("AUDIT_ERASURE_MODE")
    ]
    assert "COLD_WORKGROUP" in deprov["Properties"]["Environment"]["Variables"]


def test_there_is_no_object_lock_bucket(template) -> None:
    for bucket in template.find_resources("AWS::S3::Bucket").values():
        assert "ObjectLockConfiguration" not in bucket["Properties"]
        assert not bucket["Properties"].get("ObjectLockEnabled")

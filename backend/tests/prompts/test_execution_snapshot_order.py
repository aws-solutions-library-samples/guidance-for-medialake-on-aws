"""The stored "prompt as sent" keeps the order it was sent in.

A DynamoDB map keeps no key order, and a Pegasus segment definition's fields are sent -
and written by the model - in sequence, so the snapshot is stored as a JSON string.
"""

from __future__ import annotations

from infra.executions_repository import ExecutionsRepository

FIELDS = ["headline", "summary", "storyType", "sentiment", "people", "keyQuote", "confidence"]


def _record(**over):
    record = {
        "tenant_id": "t-test",
        "prompt_id": "p-1",
        "execution_id": "inv-1",
        "executed_at": "2026-09-27T22:00:00Z",
        "latency_ms": 70000,
        "compiled_prompt": {
            "messages": [{"role": "none", "parts": [{"type": "text", "text": "Task."}]}],
            "segmentDefinitions": [
                {
                    "name": "news_story",
                    "prompt": "Split.",
                    "fields": {name: {"type": "string", "maxLength": 500} for name in FIELDS},
                }
            ],
            "estimatedTokens": 12,
            "truncated": False,
            "hash": "h",
        },
    }
    record.update(over)
    return record


def test_field_order_and_numbers_survive_the_round_trip(ddb_resource):
    repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
    assert repo.put_execution(_record())
    stored = repo.get_execution("t-test", "p-1", "inv-1")
    fields = stored["compiled_prompt"]["segmentDefinitions"][0]["fields"]
    assert list(fields) == FIELDS
    assert fields["headline"]["maxLength"] == 500
    assert "compiled_prompt_json" not in stored
    listed = repo.list_executions("t-test", "p-1")
    items = listed[0] if isinstance(listed, tuple) else listed.get("items", listed)
    assert list(items[0]["compiled_prompt"]["segmentDefinitions"][0]["fields"]) == FIELDS


def test_a_record_without_a_snapshot_is_unchanged(ddb_resource):
    repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
    assert repo.put_execution(_record(compiled_prompt=None, execution_id="inv-2"))
    stored = repo.get_execution("t-test", "p-1", "inv-2")
    assert stored.get("compiled_prompt") is None

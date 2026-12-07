"""``get_execution`` must find an execution older than the newest 200.

The sort key is ``EXEC#{ts}#{execId}`` so the lookup is a newest-first query
filtered on ``execution_id``. DynamoDB applies ``Limit`` to the items it
EVALUATES, before the filter, so the old single ``Limit=200`` page could only
find executions with fewer than 200 newer siblings — the provenance panel
404'd for nearly everything on a busy prompt.
"""

from __future__ import annotations

from infra.executions_repository import ExecutionsRepository


def _record(i: int, **over):
    record = {
        "tenant_id": "t-test",
        "prompt_id": "p-busy",
        "execution_id": f"inv-{i:04d}",
        # Later i => later timestamp => sorts FIRST in the newest-first query.
        "executed_at": f"2026-09-27T{i // 3600:02d}:{(i // 60) % 60:02d}:{i % 60:02d}Z",
        "latency_ms": 10,
        "compiled_prompt": None,
    }
    record.update(over)
    return record


def test_execution_older_than_the_newest_200_is_still_found(ddb_resource):
    repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
    for i in range(260):
        assert repo.put_execution(_record(i))

    # inv-0000 has 259 newer siblings; the old code returned None here.
    stored = repo.get_execution("t-test", "p-busy", "inv-0000")
    assert stored is not None
    assert stored["execution_id"] == "inv-0000"

    # The newest one still resolves on the first page.
    assert repo.get_execution("t-test", "p-busy", "inv-0259")["execution_id"] == "inv-0259"


def test_missing_execution_returns_none_after_paging(ddb_resource):
    repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
    for i in range(5):
        assert repo.put_execution(_record(i))
    assert repo.get_execution("t-test", "p-busy", "inv-nope") is None

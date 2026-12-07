"""The cost-fact archiver writes one Iceberg table, so it runs one batch at a time.

Iceberg commits are optimistically concurrent: two MERGEs into one table at the same
moment conflict, and one fails with ICEBERG_COMMIT_ERROR. The branch feeds this
archiver from an SQS queue (the stream dispatcher's ``cost-fact-archiver-in``), which
runs batches in parallel; on dev that dead-lettered 14 cost facts, and replaying them
failed 5 of 14 the same way. Reserved concurrency of 1 serialises the writer, as it
does for the invocations archiver.
"""

from __future__ import annotations

from aws_cdk.assertions import Template


def test_the_cost_fact_archiver_reserves_one_execution(
    agents_template_with_nested: Template,
) -> None:
    functions = [
        resource["Properties"]
        for resource in agents_template_with_nested.find_resources("AWS::Lambda::Function").values()
        if str(resource["Properties"].get("FunctionName", "")).endswith(
            "-agents-cost-fact-archiver"
        )
    ]
    assert len(functions) == 1, "cost-fact archiver not found"
    assert functions[0].get("ReservedConcurrentExecutions") == 1

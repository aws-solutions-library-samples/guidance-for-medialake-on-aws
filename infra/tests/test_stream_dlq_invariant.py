"""Every DynamoDB-stream consumer must have an ``on_failure`` destination.

A stream event-source mapping with ``retry_attempts=N`` and no ``on_failure``
**drops the batch silently** once the retries are exhausted. There is no queue
holding it, no alarm, and — unlike an SQS consumer — no message left behind to
inspect. The records then age out of the 24-hour stream and the failure is
undiscoverable after the fact.

This was not a hypothetical. An audit of a dev environment found 8 of 12 stream mappings
with no destination, including five search indexers (executions, models,
pipelines, agents, templates) and the assets-table trash purge. Each declaration
had independently decided that ``retry_attempts`` plus
``report_batch_item_failures`` was enough; neither preserves a poison record.

Same shape as :mod:`test_managed_queue_invariant`, and for the same reason: the
fix is not "remember to add a DLQ", it is "the suite fails if you do not".

"""

from __future__ import annotations

import json
import pathlib
import re
from pathlib import Path

import pytest

INFRA_ROOT = Path(__file__).resolve().parent.parent

STREAM_SOURCE = re.compile(r"lambda_events\.DynamoEventSource\s*\(")
ON_FAILURE = re.compile(r"\bon_failure\s*=")


def _infra_sources() -> list[Path]:
    """Every first-party infra Python file, excluding tests and the virtualenv."""
    return [
        path
        for path in INFRA_ROOT.rglob("*.py")
        if ".venv" not in path.parts
        and "cdk.out" not in path.parts
        and "tests" not in path.parts
        and "__pycache__" not in path.parts
    ]


def _stream_sources_without_dlq() -> list[str]:
    """``file:line`` for every stream source whose call has no ``on_failure``.

    Scans the balanced parenthesis span of each ``DynamoEventSource(...)`` call
    rather than a fixed line window, so a long argument list (filters are verbose)
    cannot hide a missing destination or produce a false positive by bleeding into
    the next call.
    """
    offenders: list[str] = []
    for path in _infra_sources():
        text = path.read_text(encoding="utf-8")
        for match in STREAM_SOURCE.finditer(text):
            depth = 0
            end = len(text)
            for index in range(match.end() - 1, len(text)):
                char = text[index]
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    if depth == 0:
                        end = index
                        break
            call = text[match.end() : end]
            if not ON_FAILURE.search(call):
                line = text.count("\n", 0, match.start()) + 1
                offenders.append(f"{path.relative_to(INFRA_ROOT)}:{line}")
    return sorted(offenders)


def test_every_dynamodb_stream_source_has_an_on_failure_destination():
    offenders = _stream_sources_without_dlq()
    assert not offenders, (
        "DynamoDB stream sources without an `on_failure` destination silently DROP "
        "a batch once retries are exhausted, and the records then age out of the "
        "24h stream unrecoverably:\n  " + "\n  ".join(offenders) + "\n\n"
        "Add a ManagedQueue's `.dlq` and pass "
        "`on_failure=lambda_events.SqsDlq(dlq)` — see review_service_stack.py."
    )


def test_the_scanner_finds_the_stream_sources_it_is_meant_to_guard():
    """Guard against the invariant passing vacuously.

    A regex that silently stops matching (an import alias change, a wrapper
    helper) would make this file green forever while protecting nothing.
    """
    found = 0
    for path in _infra_sources():
        found += len(STREAM_SOURCE.findall(path.read_text(encoding="utf-8")))
    assert found >= 7, (
        f"expected the platform's DynamoDB stream sources to be discoverable, found {found} — "
        "the scanner pattern is probably stale"
    )


class TestEveryStreamConsumerHasAStreamToConsume:
    """A DynamoDB event source needs the table to HAVE a stream.

    Sounds tautological; it is not enforced anywhere. CDK renders
    ``Fn::GetAtt: [Table, StreamArn]`` whether or not the table declares a stream, synth
    succeeds, and the deploy fails with

        Attribute 'StreamArn' does not exist

    which names neither the table nor the consumer attached to it. That is how the models
    invocations table shipped with a projector and an indexer attached to a stream it did
    not have — caught only by a real deploy, on a dev account.

    Asserted across every synthesised template: any table referenced for ``StreamArn`` must
    also declare a ``StreamSpecification``.
    """

    @staticmethod
    def _templates() -> list[tuple[str, dict]]:
        out = pathlib.Path(__file__).resolve().parent.parent.parent / "cdk.out"
        templates: list[tuple[str, dict]] = []
        for path in sorted(out.glob("*.template.json")):
            try:
                templates.append((path.name, json.loads(path.read_text())))
            except (OSError, json.JSONDecodeError):  # pragma: no cover - defensive
                continue
        return templates

    def test_every_stream_arn_reference_resolves_to_a_streamed_table(self) -> None:
        templates = self._templates()
        if not templates:
            pytest.skip("no synthesised templates; run `cdk synth` first")

        problems: list[str] = []
        for name, template in templates:
            resources = template.get("Resources", {})
            wanted: set[str] = set()

            def _walk(node: object, wanted: set[str] = wanted) -> None:
                if isinstance(node, dict):
                    att = node.get("Fn::GetAtt")
                    if (
                        isinstance(att, list)
                        and len(att) == 2
                        and att[1] == "StreamArn"
                        and isinstance(att[0], str)
                    ):
                        wanted.add(att[0])
                    for value in node.values():
                        _walk(value, wanted)
                elif isinstance(node, list):
                    for value in node:
                        _walk(value, wanted)

            _walk(resources, wanted)
            for logical_id in wanted:
                resource = resources.get(logical_id)
                if resource is None:
                    # A cross-stack reference; the owning stack is checked on its own.
                    continue
                if resource.get("Type") not in (
                    "AWS::DynamoDB::Table",
                    "AWS::DynamoDB::GlobalTable",
                ):
                    continue
                props = resource.get("Properties", {})
                has_stream = "StreamSpecification" in props or any(
                    "StreamSpecification" in r
                    for r in props.get("Replicas", [])
                    if isinstance(r, dict)
                )
                if not has_stream:
                    problems.append(
                        f"{name}: {logical_id} is read for StreamArn but declares no stream"
                    )

        assert not problems, "\n".join(problems)

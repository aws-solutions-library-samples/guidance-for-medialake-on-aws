"""Every multi-record SQS event source must report partial-batch failures.

The platform standard is ``report_batch_item_failures=True`` on ``SqsEventSource``
(forty-odd sites). Without it, Lambda ignores the ``batchItemFailures`` a handler
returns and ONE poison message re-drives the WHOLE batch — on the realtime fanout
queue (then ``batch_size=25``) that was 24 good frames re-delivered per bad one, and
under sustained bad input entire batches loop into the DLQ.

Two shapes are exempt and listed explicitly below rather than inferred:

* ``batch_size=1`` sources — a failure there only re-drives itself.
* Debounced *trigger* sources whose handler dedupes the batch and never raises
  per record (the connector queue-stats sampler reads live depths; the records
  are nudges, not units of work).
"""

from __future__ import annotations

import re
from pathlib import Path

INFRA_ROOT = Path(__file__).resolve().parent.parent

SQS_SOURCE = re.compile(r"\bSqsEventSource\s*\(")
REPORT_FLAG = re.compile(r"\breport_batch_item_failures\s*=\s*True\b")
#: An EXPLICIT ``=False`` is a decision the author made and wrote down (the two
#: pipelines journal consumers process a batch as one atomic unit); the hazard
#: this test guards is the flag being ABSENT — the default nobody chose.
EXPLICIT_OPT_OUT = re.compile(r"\breport_batch_item_failures\s*=\s*False\b")
BATCH_SIZE_ONE = re.compile(r"\bbatch_size\s*=\s*1\b")

#: ``relative/path.py`` → reason. A source here is a documented decision, not an
#: oversight; add to it only with a handler that provably tolerates re-delivery.
EXEMPT_TRIGGER_SOURCES: dict[str, str] = {
    "stacks/connector_service_stack.py::_queue_stats_queue": (
        "debounced sampler: the batch is deduped into connector ids and each is "
        "sampled from live queue depths; malformed bodies are skipped, nothing "
        "raises per record, so re-delivery is a no-op nudge"
    ),
}


def _infra_sources() -> list[Path]:
    return [
        path
        for path in INFRA_ROOT.rglob("*.py")
        if ".venv" not in path.parts
        and "cdk.out" not in path.parts
        and "tests" not in path.parts
        and "__pycache__" not in path.parts
    ]


def _balanced_call(text: str, start: int) -> str:
    depth = 0
    for index in range(start, len(text)):
        char = text[index]
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start + 1 : index]
    return text[start + 1 :]


def _sqs_sources_without_partial_batch() -> list[str]:
    offenders: list[str] = []
    for path in _infra_sources():
        text = path.read_text(encoding="utf-8")
        rel = str(path.relative_to(INFRA_ROOT))
        for match in SQS_SOURCE.finditer(text):
            call = _balanced_call(text, match.end() - 1)
            if REPORT_FLAG.search(call) or EXPLICIT_OPT_OUT.search(call):
                continue
            if BATCH_SIZE_ONE.search(call):
                continue
            if call.strip().startswith("..."):
                continue  # a docstring's illustrative ``SqsEventSource(...)``
            queue_arg = call.strip().split(",", 1)[0].strip()
            key = f"{rel}::{queue_arg.split('.')[-1]}"
            if key in EXEMPT_TRIGGER_SOURCES:
                continue
            line = text.count("\n", 0, match.start()) + 1
            offenders.append(f"{rel}:{line} ({queue_arg})")
    return sorted(offenders)


def test_every_multi_record_sqs_source_reports_partial_batch_failures():
    offenders = _sqs_sources_without_partial_batch()
    assert offenders == [], (
        "SqsEventSource without report_batch_item_failures=True (and batch_size > 1). "
        "Add the flag AND make the handler return batchItemFailures, or document the "
        "source in EXEMPT_TRIGGER_SOURCES with why re-delivery is harmless:\n  "
        + "\n  ".join(offenders)
    )


def test_the_scanner_sees_the_sources_it_guards():
    """The invariant is only worth anything if the regex actually finds sites."""
    total = sum(
        len(SQS_SOURCE.findall(path.read_text(encoding="utf-8"))) for path in _infra_sources()
    )
    assert total >= 40, f"expected the platform's ~40+ SQS sources, found {total}"

"""The platform-wide managed-queue invariant.

A platform-wide change converted every CDK-declared queue in the platform to
:class:`~constructs.core.ManagedQueue` or
:class:`~constructs.core.ManagedDeadLetterQueue`. Converting them was the easy
part; the hard part is that the *next* queue somebody adds is also managed.

The original failure was not that 22 dead-letter queues lacked alarms because
anybody decided they should. It was that each declaration decided independently,
and "also add an alarm, also add tags, also give it a name" is four steps that a
reviewer has to notice are missing. This test removes the need to notice: a raw
``sqs.Queue`` anywhere outside the construct fails the suite with a message that
says what to use instead.

A pre-commit lint (``scripts/pre-commit/check-managed-queues.py``) enforces the
same rule earlier. This test exists as well because pre-commit can be skipped and
CI cannot.

"""

from __future__ import annotations

import ast
import re
from pathlib import Path

INFRA_ROOT = Path(__file__).resolve().parent.parent

# The construct module is the one place a raw queue may be built — it *is* the
# implementation. Tests declare their own fixtures freely.
ALLOWED = {
    INFRA_ROOT / "constructs" / "core" / "managed_queue.py",
}

RAW_QUEUE = re.compile(r"\bsqs\.Queue\s*\(")
RAW_REDRIVE = re.compile(r"\bsqs\.DeadLetterQueue\s*\(")

# The same rule for SNS: EncryptedTopic is the one place a raw topic is built, so
# every topic is KMS-encrypted and TLS-only. ``sns.Topic.from_topic_arn(`` and
# the ``class EncryptedTopic(sns.Topic):`` base do not match.
TOPIC_ALLOWED = {
    INFRA_ROOT / "constructs" / "core" / "encrypted_topic.py",
}
RAW_TOPIC = re.compile(r"\bsns\.Topic\s*\(")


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


def _offenders(pattern: re.Pattern[str], allowed: set[Path] = ALLOWED) -> list[str]:
    offenders = []
    for path in _infra_sources():
        if path in allowed:
            continue
        for lineno, line in enumerate(path.read_text().splitlines(), start=1):
            if pattern.search(line):
                offenders.append(f"{path.relative_to(INFRA_ROOT)}:{lineno}: {line.strip()}")
    return offenders


def test_no_raw_sqs_queue_outside_the_construct():
    offenders = _offenders(RAW_QUEUE)
    assert not offenders, (
        "Raw sqs.Queue found. Use ManagedQueue (main queue + DLQ) or "
        "ManagedDeadLetterQueue (standalone Lambda/EventBridge failure destination) "
        "from constructs.core so the queue gets a deterministic name, discovery "
        "tags and a dead-letter alarm:\n  " + "\n  ".join(offenders)
    )


def test_no_raw_redrive_policy_outside_the_construct():
    offenders = _offenders(RAW_REDRIVE)
    assert not offenders, (
        "Raw sqs.DeadLetterQueue redrive policy found. ManagedQueue builds the "
        "redrive policy and the alarm together, which is what stops a DLQ from "
        "being created without a watcher:\n  " + "\n  ".join(offenders)
    )


def test_no_raw_sns_topic_outside_the_construct():
    offenders = _offenders(RAW_TOPIC, TOPIC_ALLOWED)
    assert not offenders, (
        "Raw sns.Topic found. Use EncryptedTopic from constructs.core so the topic "
        "is KMS-encrypted and refuses non-TLS publishes:\n  " + "\n  ".join(offenders)
    )


QUEUE_PROPS = {"ManagedQueueProps", "ManagedDeadLetterQueueProps"}


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def test_every_managed_queue_names_an_alarm_topic():
    """A managed queue's depth alarm notifies only when ``alarm_topic`` is passed.

    ``alarm_topic`` is optional on the props, so a queue built without it gets an
    alarm nobody hears. Parsed with ``ast`` so a multi-line call is read whole.
    """
    offenders = []
    for path in _infra_sources():
        if path in ALLOWED:
            continue
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _call_name(node) not in QUEUE_PROPS:
                continue
            if not any(kw.arg == "alarm_topic" for kw in node.keywords):
                offenders.append(f"{path.relative_to(INFRA_ROOT)}:{node.lineno}")
    assert not offenders, (
        "Managed queue props without alarm_topic: the dead-letter alarm would notify "
        "no one. Pass alarm_topic=import_alarm_topic(...) (or the stack's "
        "observability.alarm_topic):\n  " + "\n  ".join(offenders)
    )


def test_the_allowlist_stays_a_single_file():
    """If this grows, the invariant is being eroded rather than enforced."""
    assert len(ALLOWED) == 1
    assert len(TOPIC_ALLOWED) == 1
    for path in ALLOWED | TOPIC_ALLOWED:
        assert path.exists(), path

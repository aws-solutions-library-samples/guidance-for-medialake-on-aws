#!/usr/bin/env python3
"""Pre-commit hook: keep SQS queues managed and SQS sends tenant-stamped.

Two invariants, both established in the platform-observability work, both of the
same shape: a correctness step that used to be optional becomes structural.

1. **Every CDK queue goes through ManagedQueue.** 27 dead-letter queues were
   declared inline across 15 files; none had a consumer and 22 had no alarm, so
   failed work expired silently after 14 days. Nothing was wrong with any single
   declaration — the problem was that adding a name, tags and an alarm was four
   steps a reviewer had to notice were missing. ManagedQueue does all four in the
   call that creates the queue, and this check is what stops the 28th queue from
   going back to doing it by hand.

2. **Every SQS send goes through shared_utilities.sqs_send.** A message that
   carries no tenant id cannot be attributed when it lands in a dead-letter
   queue, so an operator looking at the DLQ inbox cannot tell whose work was
   lost. ``sqs_send`` stamps tenant + correlation attributes on the way out.

Rule 2 has an allowlist of call sites that predate the helper. It is a debt
ledger, not an exemption: entries are removed as those workers migrate, and it may
only ever shrink. Adding to it should be a conscious, reviewable act.

Usage: check-managed-queues.py [files...]
Exits 1 with a message naming the replacement for each violation.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# ---------------------------------------------------------------------------
# Rule 1: managed queues
# ---------------------------------------------------------------------------

MANAGED_QUEUE_MODULE = "infra/constructs/core/managed_queue.py"

RAW_QUEUE = re.compile(r"\bsqs\.Queue\s*\(")
RAW_REDRIVE = re.compile(r"\bsqs\.DeadLetterQueue\s*\(")

QUEUE_GUIDANCE = (
    "use ManagedQueue (main queue + DLQ) or ManagedDeadLetterQueue (standalone "
    "Lambda/EventBridge failure destination) from constructs.core — they produce the "
    "deterministic name, discovery tags and dead-letter alarm together"
)

# ---------------------------------------------------------------------------
# Rule 2: tenant-stamped sends
# ---------------------------------------------------------------------------

SQS_SEND_MODULE = "layers/shared-utilities/python/shared_utilities/sqs_send.py"

RAW_SEND = re.compile(r"\.send_message(_batch)?\s*\(")

SEND_GUIDANCE = (
    "use shared_utilities.sqs_send.send_message / send_message_batch so the message "
    "carries the tenant and correlation attributes the DLQ inbox needs to attribute it"
)

# Pre-existing call sites awaiting migration. MUST ONLY SHRINK.
SEND_ALLOWLIST = frozenset(
    {
        "backend/src/audit/workers/index_audit_events/logic.py",
        "backend/src/connectors/workers/queue_stats/handler.py",
        "backend/src/connectors/workers/sync/processor/handler.py",
        "backend/src/connectors/workers/sync/relay/handler.py",
        "backend/src/entities/workers/identity_resolution/resolver.py",
        "backend/src/pipelines/infra/trigger_enqueue.py",
    }
)


def _relative(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _is_test(relative_path: str) -> bool:
    return "/tests/" in f"/{relative_path}" or Path(relative_path).name.startswith("test_")


def _scan(path: Path, pattern: re.Pattern[str]) -> list[tuple[int, str]]:
    hits = []
    for lineno, line in enumerate(path.read_text().splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("#") or "noqa: managed-queue" in line:
            continue
        if pattern.search(line):
            hits.append((lineno, stripped))
    return hits


def check_file(path: Path) -> list[str]:
    relative_path = _relative(path)
    if _is_test(relative_path):
        return []

    errors = []

    if relative_path.startswith("infra/") and relative_path != MANAGED_QUEUE_MODULE:
        for label, pattern in (("raw SQS queue", RAW_QUEUE), ("raw redrive policy", RAW_REDRIVE)):
            for lineno, line in _scan(path, pattern):
                errors.append(
                    f"{relative_path}:{lineno}: {label} — {QUEUE_GUIDANCE}\n      {line}"
                )

    is_send_exempt = relative_path == SQS_SEND_MODULE or relative_path in SEND_ALLOWLIST
    if (relative_path.startswith(("backend/src/", "layers/"))) and not is_send_exempt:
        for lineno, line in _scan(path, RAW_SEND):
            errors.append(f"{relative_path}:{lineno}: raw SQS send — {SEND_GUIDANCE}\n      {line}")

    return errors


def main() -> int:
    paths = [Path(arg) for arg in sys.argv[1:]]
    if not paths:
        return 0

    errors: list[str] = []
    for path in paths:
        if path.exists() and path.suffix == ".py":
            errors.extend(check_file(path))

    if errors:
        print("\nManaged queue / SQS send violations:")
        for error in errors:
            print(f"  {error}")
        print(
            "\nIf a call site genuinely cannot use the helper, add "
            "'# noqa: managed-queue' with a comment explaining why."
        )
        return 1

    print("[ok] managed queue check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

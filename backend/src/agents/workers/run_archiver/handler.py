"""run_archiver worker Lambda entry point.

Reads the ``{prefix}-{env}-agents-run-archiver`` queue (fed by the stream
dispatcher's TTL REMOVE of a terminal run row), and runs the two idempotent
steps per record: write the tombstone and
delete ``agent-runs/{tenant}/{run}/``. SQS batch 25, max concurrency 2, partial batch
response: a record that fails is reported by its ``messageId`` so the queue
redelivers it, then dead-letters.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

try:  # pragma: no cover - the Lambda flat-module context
    from logic import archive_run, run_record_from_stream
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from .logic import archive_run, run_record_from_stream  # type: ignore[no-redef]

from infra.fabric_repositories import RunRepository
from infra.run_store import RunStore

from shared_utilities import background_middleware
from shared_utilities.time_utils import utc_iso

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: Run tombstone TTL: 365 days (``RUN_TOMBSTONE_TTL_DAYS``).
#: [assumption] constant pending ``infra/constants/_services/agents.py``.
RUN_TOMBSTONE_TTL_DAYS = 365

_run_repo: RunRepository | None = None
_run_store: RunStore | None = None


def _repo() -> RunRepository:
    global _run_repo
    if _run_repo is None:
        _run_repo = RunRepository()
    return _run_repo


def _store() -> RunStore:
    global _run_store
    if _run_store is None:
        _run_store = RunStore()
    return _run_store


def _erased(tenant_id: str) -> bool:
    """The tenant's ``ERASED#`` marker stands."""
    return _repo().erased_marker(tenant_id) is not None


class _TombstoneAdapter:
    """Adapts ``RunRepository.put_tombstone`` to the decision's port shape."""

    def put_tombstone_for(self, tenant_id: str, run_id: str, **kwargs: Any) -> None:  # noqa: ARG002
        from domain.models import RunTombstone

        now = datetime.now(UTC)
        expires = now + timedelta(days=RUN_TOMBSTONE_TTL_DAYS)
        _repo().put_tombstone(
            RunTombstone(
                tenant_id=tenant_id,
                run_id=run_id,
                created_at=utc_iso(),
                expires_at=expires.isoformat().replace("+00:00", "Z"),
            )
        )


class _StoreAdapter:
    """Adapts ``RunStore`` to the decision's prefix-delete port (``agent-runs/{t}/{r}/``)."""

    def delete_prefix(self, tenant_id: str, run_id: str) -> int:
        store = _store()
        s3 = store.s3
        bucket = store._bucket  # noqa: SLF001
        prefix = f"agent-runs/{tenant_id}/{run_id}/"
        deleted = 0
        continuation: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
            if continuation:
                kwargs["ContinuationToken"] = continuation
            resp = s3.list_objects_v2(**kwargs)
            contents = resp.get("Contents", [])
            if contents:
                s3.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": obj["Key"]} for obj in contents]},
                )
                deleted += len(contents)
            if not resp.get("IsTruncated"):
                return deleted
            continuation = resp.get("NextContinuationToken")


def _archive_one(record: dict[str, Any]) -> None:
    """Archive one extracted run record (the three archive steps)."""
    outcome = archive_run(
        record,
        erased=_erased,
        runs=_TombstoneAdapter(),
        run_store=_StoreAdapter(),
    )
    if outcome.skipped_erased:
        logger.info(
            "Run skipped — tenant erased",
            extra={"tenant_id": record.get("tenant_id"), "run_id": record.get("run_id")},
        )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Archive each queued run, returning partial-batch failures."""
    failures: list[dict[str, str]] = []
    archived = 0
    for message in event.get("Records", []):
        message_id = message.get("messageId", "")
        try:
            body = message.get("body", "{}")
            stream_record = json.loads(body) if isinstance(body, str) else body
            record = run_record_from_stream(stream_record)
            if record is None:
                continue  # not a run row — the queue carries every TTL REMOVE.
            _archive_one(record)
            archived += 1
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Run archive failed; queue will redeliver",
                extra={"message_id": message_id, "error": str(exc)},
            )
            metrics.add_metric(name="RunArchiveFailed", unit=MetricUnit.Count, value=1)
            failures.append({"itemIdentifier": message_id})
    metrics.add_metric(name="RunArchived", unit=MetricUnit.Count, value=archived)
    return {"batchItemFailures": failures}

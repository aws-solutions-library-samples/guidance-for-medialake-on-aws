"""Best-effort SQS ingestion backlog reader for connectors.

Fetches ``ApproximateNumberOfMessages`` from a connector's ingestion queue
(``sqs_queue_url`` on the DynamoDB item). Any error — missing queue, IAM,
cross-account access denied — returns ``None`` so callers never break.

"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import mypy_boto3_sqs


def buffered_event_count(
    sqs_client: "mypy_boto3_sqs.SQSClient",
    queue_url: str,
) -> int | None:
    """Return ``ApproximateNumberOfMessages`` for *queue_url*, or ``None`` on any error."""
    try:
        attrs = sqs_client.get_queue_attributes(
            QueueUrl=queue_url,
            AttributeNames=["ApproximateNumberOfMessages"],
        )["Attributes"]
        return int(attrs.get("ApproximateNumberOfMessages", 0))
    except Exception:  # noqa: BLE001 — best-effort; cross-account 403 / missing queue
        return None


def buffered_event_counts(
    sqs_client: "mypy_boto3_sqs.SQSClient",
    connector_queue_urls: list[tuple[str, str]],
    *,
    max_workers: int = 10,
) -> dict[str, int | None]:
    """Return a mapping of connector_id → buffered count for a page of connectors.

    *connector_queue_urls* is a list of ``(connector_id, queue_url)`` pairs.
    Connectors with no queue URL should not appear in this list; their counts
    remain ``None`` at the call site.

    Uses ``ThreadPoolExecutor`` with at most *max_workers* (≤ 10) threads so
    a full 100-item list page does not overwhelm the Lambda concurrency budget.
    """
    results: dict[str, int | None] = {}
    if not connector_queue_urls:
        return results

    workers = min(max_workers, 10, len(connector_queue_urls))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(buffered_event_count, sqs_client, url): cid
            for cid, url in connector_queue_urls
        }
        for future in as_completed(futures):
            cid = futures[future]
            try:
                results[cid] = future.result()
            except Exception:  # noqa: BLE001
                results[cid] = None

    return results

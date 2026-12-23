"""Fan a bulk placement's items out to the worker."""

from __future__ import annotations

import os
from typing import Any

import boto3
from domain.tier_bulk import chunks

from shared_utilities.sqs_send import send_message

_sqs: Any = None


def _client() -> Any:
    global _sqs
    if _sqs is None:
        _sqs = boto3.client("sqs")
    return _sqs


def queue_url() -> str:
    return os.environ.get("TIER_BULK_QUEUE_URL", "")


def fan_out(tenant_id: str, bulk_id: str, count: int, *, user_id: str) -> int:
    """One message per chunk of item indexes; returns the number of messages sent."""
    url = queue_url()
    if not url:
        raise RuntimeError("TIER_BULK_QUEUE_URL is not configured")
    sent = 0
    for group in chunks(count):
        send_message(
            url,
            {"tenant_id": tenant_id, "bulk_id": bulk_id, "indexes": group, "user_id": user_id},
            tenant_id=tenant_id,
            client=_client(),
        )
        sent += 1
    return sent

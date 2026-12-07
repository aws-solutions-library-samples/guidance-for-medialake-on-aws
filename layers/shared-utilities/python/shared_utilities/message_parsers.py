"""Typed message parsers for SQS and EventBridge payloads using Pydantic."""

import json
import logging
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


def parse_sqs_messages[T: BaseModel](event: dict[str, Any], model: type[T]) -> list[T]:
    """Parse SQS event records into typed Pydantic models.

    Skips records that fail validation (logs warning).

    Args:
        event: SQS event dict with optional "Records" key.
        model: Pydantic BaseModel subclass to parse into.

    Returns:
        List of successfully parsed model instances.
        Length is <= number of input records.
    """
    records = event.get("Records", [])
    results: list[T] = []

    for i, record in enumerate(records):
        try:
            body = record.get("body", "{}")
            data = json.loads(body) if isinstance(body, str) else body
            results.append(model.model_validate(data))
        except (ValidationError, json.JSONDecodeError) as e:
            logger.warning("Skipping SQS record %d: %s", i, e)

    return results


def parse_eventbridge_detail[T: BaseModel](event: dict[str, Any], model: type[T]) -> T:
    """Parse EventBridge event detail into a typed Pydantic model.

    Args:
        event: EventBridge event dict with "detail" key.
        model: Pydantic BaseModel subclass to parse into.

    Returns:
        Parsed model instance.

    Raises:
        ValidationError: If the detail fails Pydantic validation.
        KeyError: If "detail" key is missing.
    """
    detail = event["detail"]
    if isinstance(detail, str):
        detail = json.loads(detail)
    return model.model_validate(detail)

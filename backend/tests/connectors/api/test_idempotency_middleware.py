"""Connector creation idempotency must not duplicate an in-flight request."""

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from connectors.api.handler import IdempotencyMiddleware
from shared_utilities.exceptions import ConflictError


def test_in_progress_key_returns_conflict_instead_of_starting_again() -> None:
    table = MagicMock()
    table.put_item.side_effect = ClientError(
        {
            "Error": {
                "Code": "ConditionalCheckFailedException",
                "Message": "already reserved",
            }
        },
        "PutItem",
    )
    table.get_item.return_value = {
        "Item": {
            "PK": "IDEMPOTENCY#tenant-1#request-1",
            "SK": "RESULT",
            "response": "",
            "status": "IN_PROGRESS",
        }
    }
    middleware = IdempotencyMiddleware("connectors-table")
    middleware._table = table

    with pytest.raises(ConflictError, match="still in progress"):
        middleware.check_and_store("tenant-1#request-1", None)

    table.get_item.assert_called_once_with(
        Key={"PK": "IDEMPOTENCY#tenant-1#request-1", "SK": "RESULT"},
        ConsistentRead=True,
    )


def test_existing_key_read_failure_fails_closed() -> None:
    table = MagicMock()
    table.put_item.side_effect = ClientError(
        {
            "Error": {
                "Code": "ConditionalCheckFailedException",
                "Message": "already reserved",
            }
        },
        "PutItem",
    )
    table.get_item.side_effect = ClientError(
        {"Error": {"Code": "InternalServerError", "Message": "unavailable"}},
        "GetItem",
    )
    middleware = IdempotencyMiddleware("connectors-table")
    middleware._table = table

    with pytest.raises(ClientError, match="InternalServerError"):
        middleware.check_and_store("tenant-1#request-1", None)


def test_the_key_is_read_from_the_idempotency_key_header() -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    from connectors.api import handler

    for headers in (
        {"Idempotency-Key": "abc"},
        {"idempotency-key": "abc"},
        {"X-Idempotency-Key": "abc"},
    ):
        with (
            patch.object(
                handler.app, "current_event", SimpleNamespace(headers=headers), create=True
            ),
            patch("shared_utilities.get_current_context") as ctx,
        ):
            ctx.return_value.tenant_id = "t-1"
            assert handler.IdempotencyMiddleware("x").get_idempotency_key() == "t-1#abc"

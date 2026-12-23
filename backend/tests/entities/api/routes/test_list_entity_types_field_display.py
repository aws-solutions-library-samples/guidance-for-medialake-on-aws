"""``fieldDisplay`` and ``unnamedKeys`` on the entity type catalog read.

Display only: the catalog read carries them with the rest of a type's settings so the entity
page reads them from the type it already loads.
"""

import json
from unittest.mock import MagicMock, patch

from .test_list_entity_types import _make_apigw_event, _partitioned, _row

__all__ = ["_make_apigw_event", "_partitioned", "_row"]


def _read(row, mock_ctx, mock_repo, lambda_context):
    from api.handler import handler

    mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
    mock_repo.list_entity_types.side_effect = _partitioned([row], [])
    response = handler(_make_apigw_event(), lambda_context)
    return json.loads(response["body"])["data"]["items"][0]["presentation"]


@patch("routes.list_entity_types._repository")
@patch("routes.list_entity_types.get_current_context")
def test_the_list_is_exposed_in_the_authored_order(mock_ctx, mock_repo, lambda_context):
    row = _row(slug="person", display_name="Person", origin="system")
    row["field_display"] = [
        {"name": "role", "show": "card"},
        {"name": "personId", "show": "hidden"},
        {"name": "nameSource", "show": "more"},
    ]
    row["unnamed_keys"] = "hidden"
    presentation = _read(row, mock_ctx, mock_repo, lambda_context)
    assert presentation["fieldDisplay"] == [
        {"name": "role", "show": "card"},
        {"name": "personId", "show": "hidden"},
        {"name": "nameSource", "show": "more"},
    ]
    assert presentation["unnamedKeys"] == "hidden"


@patch("routes.list_entity_types._repository")
@patch("routes.list_entity_types.get_current_context")
def test_a_block_carrying_only_the_list_is_still_a_block(mock_ctx, mock_repo, lambda_context):
    row = _row(slug="person", display_name="Person", origin="system")
    row["field_display"] = [{"name": "name", "show": "card"}]
    presentation = _read(row, mock_ctx, mock_repo, lambda_context)
    assert presentation is not None
    assert presentation["fieldDisplay"] == [{"name": "name", "show": "card"}]
    assert presentation["unnamedKeys"] == "more"


@patch("routes.list_entity_types._repository")
@patch("routes.list_entity_types.get_current_context")
def test_a_block_carrying_only_hidden_unnamed_keys_is_still_a_block(
    mock_ctx, mock_repo, lambda_context
):
    row = _row(slug="person", display_name="Person", origin="system")
    row["unnamed_keys"] = "hidden"
    presentation = _read(row, mock_ctx, mock_repo, lambda_context)
    assert presentation is not None
    assert presentation["unnamedKeys"] == "hidden"


@patch("routes.list_entity_types._repository")
@patch("routes.list_entity_types.get_current_context")
def test_a_row_written_without_the_list_reads_as_empty_and_more(
    mock_ctx, mock_repo, lambda_context
):
    row = _row(slug="person", display_name="Person", origin="system", color="blue")
    presentation = _read(row, mock_ctx, mock_repo, lambda_context)
    assert presentation["fieldDisplay"] == []
    assert presentation["unnamedKeys"] == "more"


@patch("routes.list_entity_types._repository")
@patch("routes.list_entity_types.get_current_context")
def test_a_malformed_list_is_dropped_rather_than_passed_through(
    mock_ctx, mock_repo, lambda_context
):
    row = _row(slug="person", display_name="Person", origin="system")
    row["field_display"] = [
        {"name": "role", "show": "more"},
        {"name": ""},
        {"name": 7},
        "name",
        None,
        {"name": "name", "show": "weird"},
    ]
    presentation = _read(row, mock_ctx, mock_repo, lambda_context)
    assert presentation["fieldDisplay"] == [
        {"name": "role", "show": "more"},
        {"name": "name", "show": "card"},
    ]

    row["field_display"] = "not-a-list"
    row["unnamed_keys"] = "weird"
    row["color"] = "blue"
    presentation = _read(row, mock_ctx, mock_repo, lambda_context)
    assert presentation["fieldDisplay"] == []
    assert presentation["unnamedKeys"] == "more"

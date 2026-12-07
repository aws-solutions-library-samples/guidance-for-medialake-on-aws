"""A document writer's FGAC role: its content-index patterns get read and write, never create.

Only the indexes reconciler creates a per-tenant content index, so a write to a missing
one must fail ``index_not_found`` (and be parked) rather than create a dynamic index. The
grant therefore rides its own ``index_permissions`` entry, whatever the category's other
patterns allow.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from constants import ContentIndex
from constructs.data.opensearch.provisioner import roles


class _NotFound(Exception):
    status_code = 404


def _request(method: str, path: str, body: str | None = None) -> dict:
    """No role exists yet: every GET is a 404, every PUT succeeds."""
    if method == "GET":
        raise _NotFound(path)
    return {}


def _put_body(**kwargs) -> dict:
    client = MagicMock()
    client.transport.perform_request.side_effect = _request
    roles.upsert_fgac_role(
        client, "entities", ["entities-*"], ["create_index", "write", "read"], **kwargs
    )
    put = [c for c in client.transport.perform_request.call_args_list if c.args[0] == "PUT"]
    return json.loads(put[-1].kwargs["body"])


def test_the_content_index_entry_is_read_and_write_only() -> None:
    body = _put_body(
        content_index_patterns=["entities_*"],
        content_index_actions=list(ContentIndex.WRITER_ALLOWED_ACTIONS),
    )
    assert body["index_permissions"] == [
        {"index_patterns": ["entities-*"], "allowed_actions": ["create_index", "write", "read"]},
        {"index_patterns": ["entities_*"], "allowed_actions": ["read", "write"]},
    ]


def test_no_content_index_patterns_adds_no_entry() -> None:
    assert len(_put_body()["index_permissions"]) == 1


def test_the_writer_actions_never_create_an_index() -> None:
    assert "create_index" not in ContentIndex.WRITER_ALLOWED_ACTIONS
    assert "manage" not in ContentIndex.WRITER_ALLOWED_ACTIONS

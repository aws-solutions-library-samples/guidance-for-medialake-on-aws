"""``infra.connector_roots.get_copiers``: the connectors that copy into a connector."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from infra import connector_roots


def _answer(status, body):
    return patch.object(connector_roots, "_get", return_value=(status, body))


def test_the_copiers_are_read_by_id_with_their_paths():
    body = {
        "data": {
            "connectorId": "s3-1",
            "copiers": [{"connectorId": "box-1", "prefix": "in/a/"}, {"bad": 1}],
        }
    }
    with _answer(200, body) as get:
        assert connector_roots.get_copiers("t1", "s3-1") == {"box-1": "in/a/"}
    assert get.call_args.args[0] == "/connectors/s3-1/copy-targets"
    assert get.call_args.kwargs["tenant_id"] == "t1"


def test_an_unknown_connector_has_no_copiers():
    with _answer(404, {}):
        assert connector_roots.get_copiers("t1", "gone") == {}


def test_any_other_answer_is_unavailable_never_empty():
    with _answer(500, {}), pytest.raises(connector_roots.ConnectorsUnavailable):
        connector_roots.get_copiers("t1", "s3-1")

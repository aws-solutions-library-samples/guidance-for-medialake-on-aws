"""The validation envelope carries each error's field, scope and params."""

from __future__ import annotations

import json

from api.routes._validation_errors import validation_failed_response
from domain.validation import ValidationError


def _details(errors):
    body = validation_failed_response(errors).body
    return json.loads(body)["error"]["details"]


def test_field_scope_and_params_are_carried():
    [entry] = _details(
        [
            ValidationError(
                "PIPE_035",
                "'embed': setting 'text' is required",
                instance_id="n_1",
                field="text",
                field_scope="parameter",
                params={"alias": "embed", "field": "text"},
            )
        ]
    )
    assert entry["field"] == "text"
    assert entry["fieldScope"] == "parameter"
    assert entry["params"] == {"alias": "embed", "field": "text"}
    assert entry["instanceId"] == "n_1"


def test_a_graph_wide_error_carries_none_of_them():
    [entry] = _details([ValidationError("PIPE_001", "a cycle")])
    assert set(entry) == {"code", "message"}


def test_the_catalog_client_keeps_parameters_as_served():
    """An object default keeps its keys, so a condition on `model.kind` reads it."""
    from unittest.mock import patch

    from infra.catalog_client import NodesCatalogClient

    served = {
        "data": {
            "nodeId": "generate-embeddings",
            "configSchema": {"type": "object"},
            "parameters": [
                {"name": "model", "default": {"kind": "providerModel", "providerModelId": "m"}}
            ],
            "translations": {"fr": {"title": "x"}},
        }
    }
    client = NodesCatalogClient.__new__(NodesCatalogClient)
    with patch.object(NodesCatalogClient, "_get_json", return_value=served):
        record = client.get_node("generate-embeddings", "2.0.0")
    assert record["parameters"][0]["default"] == {"kind": "providerModel", "providerModelId": "m"}
    assert "translations" not in record
    assert record["node_id"] == "generate-embeddings"

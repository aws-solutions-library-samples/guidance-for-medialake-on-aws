"""Derived parameters are recomputed on every save.

Found by the P4.4 live check: a Generate Embeddings 2.0.0 Text step created through the
API stored no ``execution``, so it ran as a job instead of answering inline.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

from domain.derived_params import apply_derived

from .test_api_routes import (  # noqa: F401 — the `app` fixture
    TENANT_ID,
    _make_event,
    _resolve,
    _sample_create_body,
    app,
)

_EXECUTION = {
    "name": "execution",
    "type": "select",
    "options": [{"value": "sync", "label": "Inline"}, {"value": "async", "label": "Job"}],
    "derived": {
        "rules": [
            {
                "when": {
                    "all": [
                        {"field": "modality", "equals": "text"},
                        {"field": "model.kind", "equals": "providerModel"},
                    ]
                },
                "value": "sync",
                "reason": "Text on a pinned model answers inline",
            }
        ],
        "otherwise": {"value": "async", "reason": "Media runs as a job"},
        "shown_under": "modality",
    },
}
_DEFINITIONS = {
    "transcode-video": {
        "parameters": [{"name": "modality", "type": "select", "default": "image"}, _EXECUTION]
    }
}


def _node(configuration: dict) -> SimpleNamespace:
    return SimpleNamespace(
        instance_id="n_1", node_type="transcode-video", configuration=configuration
    )


class TestApplyDerived:
    def test_text_on_a_provider_model_is_sync(self):
        node = _node({"modality": "text", "model": {"kind": "providerModel"}})
        assert apply_derived([node], _DEFINITIONS) == []
        assert node.configuration["execution"] == "sync"

    def test_the_default_modality_counts_and_gives_async(self):
        node = _node({"model": {"kind": "providerModel"}})
        apply_derived([node], _DEFINITIONS)
        assert node.configuration["execution"] == "async"

    def test_a_client_value_that_disagrees_is_replaced_and_reported(self):
        node = _node({"modality": "text", "model": {"kind": "alias"}, "execution": "sync"})
        overridden = apply_derived([node], _DEFINITIONS)
        assert node.configuration["execution"] == "async"
        assert overridden == [
            {
                "instance_id": "n_1",
                "node_type": "transcode-video",
                "parameter": "execution",
                "client_value": "sync",
                "server_value": "async",
            }
        ]

    def test_a_node_with_no_derived_parameter_is_untouched(self):
        node = _node({"a": 1})
        apply_derived([node], {"transcode-video": {"parameters": [{"name": "a"}]}})
        assert node.configuration == {"a": 1}


def test_create_stores_the_derived_value(app, monkeypatch):  # noqa: F811
    import pipelines.api.routes._catalog as catalog
    import pipelines.api.routes.update_pipeline as up

    monkeypatch.setattr(
        catalog,
        "resolve_catalog_definitions",
        lambda types, versions=None: (_DEFINITIONS, set(types)),
    )
    body = copy.deepcopy(_sample_create_body())
    body["configuration"]["nodes"][1]["configuration"] = {
        "modality": "text",
        "model": {"kind": "providerModel"},
    }
    created = _resolve(app, _make_event("POST", "/pipelines", body=body))
    assert created["statusCode"] == 201, created["body"]
    stored = up._get_repository().get(TENANT_ID, created["body"]["data"]["pipelineId"])
    assert stored.configuration.nodes[1].configuration["execution"] == "sync"

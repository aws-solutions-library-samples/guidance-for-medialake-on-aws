"""Tests for ``{{assets.*}}`` batch resolution.

This namespace is for a REFERENCE asset named by a literal id — a watermark, a
comparison frame. The asset a run was launched on is ``{{subject.*}}``, whose
requirements are declared once in the manifest.

The load-bearing change here: an unresolvable reference RAISES. This used to substitute
``None`` for a ``pending`` result and continue, on the assumption that the pipeline had
a wait branch — an assumption nothing validated.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from medialake_node_core.asset_preflight import (
    AssetRefError,
    collect_asset_refs,
    preflight_resolve_assets,
)

_URL = "https://asset-service.internal"


def _item(asset_id, *, uri, signed=None, purpose="proxy/viewing", component="comp-1"):
    location = {"uri": uri}
    if signed is not None:
        location["signed_url"] = signed
    return {
        "assetId": asset_id,
        "decision": "resolved",
        "representationId": f"rep-{asset_id}",
        "purpose": purpose,
        "structure": "single_file",
        "primaryComponentId": component,
        "componentCount": 1,
        "components": [{"component_id": component, "role": "primary", "location": location}],
        "availability": "immediate",
    }


def _failed(asset_id, *, decision="no_match", code="REPRESENTATION_UNAVAILABLE", reason="absent"):
    return {
        "assetId": asset_id,
        "decision": decision,
        "availability": "unavailable",
        "error": {"code": code, "reason": reason},
    }


def _http(*result_batches):
    """A fake http client returning one batch response per call."""
    client = MagicMock()
    responses = []
    for results in result_batches:
        resp = MagicMock()
        resp.status_code = 207
        resp.json.return_value = {"data": {"results": list(results)}, "meta": {}}
        responses.append(resp)
    client.post.side_effect = responses
    return client


def _resolve(config, client):
    return preflight_resolve_assets(config, http_client=client, asset_service_url=_URL)


# ---------------------------------------------------------------------------
# No references
# ---------------------------------------------------------------------------


def test_a_config_without_references_needs_no_http_client():
    config = {"quality": "high"}
    assert preflight_resolve_assets(config, http_client=None, asset_service_url=None) == config


def test_the_input_config_is_not_mutated():
    config = {"u": "{{assets.a1.resolve(accepts=proxy/viewing).url}}"}
    client = _http([_item("a1", uri="s3://b/k.mp4", signed="https://signed/k")])
    out = _resolve(config, client)
    assert out["u"] == "https://signed/k"
    assert config["u"] == "{{assets.a1.resolve(accepts=proxy/viewing).url}}"


# ---------------------------------------------------------------------------
# Accessors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("accessor", "expected"),
    [
        ("url", "https://signed/k"),
        ("uri", "s3://b/k.mp4"),
        ("purpose", "proxy/viewing"),
        ("representationId", "rep-a1"),
        ("componentId", "comp-1"),
    ],
)
def test_each_accessor_reads_its_field(accessor, expected):
    config = {"v": f"{{{{assets.a1.resolve(accepts=proxy/viewing).{accessor}}}}}"}
    client = _http([_item("a1", uri="s3://b/k.mp4", signed="https://signed/k")])
    assert _resolve(config, client)["v"] == expected


def test_a_bare_reference_yields_the_whole_object():
    config = {"v": "{{assets.a1.resolve(accepts=proxy/viewing)}}"}
    client = _http([_item("a1", uri="s3://b/k.mp4", signed="https://signed/k")])
    out = _resolve(config, client)["v"]
    assert out["assetId"] == "a1"
    assert out["url"] == "https://signed/k"
    assert out["uri"] == "s3://b/k.mp4"


def test_url_falls_back_to_the_uri_when_nothing_was_signed():
    config = {"v": "{{assets.a1.resolve(accepts=proxy/viewing).url}}"}
    client = _http([_item("a1", uri="s3://b/k.mp4")])
    assert _resolve(config, client)["v"] == "s3://b/k.mp4"


def test_an_unknown_accessor_is_refused():
    config = {"v": "{{assets.a1.resolve(accepts=proxy/viewing).bucket}}"}
    client = _http([_item("a1", uri="s3://b/k.mp4")])
    with pytest.raises(AssetRefError, match="unknown asset accessor"):
        _resolve(config, client)


# ---------------------------------------------------------------------------
# accepts parsing
# ---------------------------------------------------------------------------


def test_a_pipe_separated_accepts_list_is_an_ordered_preference():
    config = {"v": "{{assets.a1.resolve(accepts=proxy/viewing|source/original).uri}}"}
    client = _http([_item("a1", uri="s3://b/k.mp4")])
    _resolve(config, client)
    assert client.post.call_args.kwargs["json"]["accepts"] == [
        "proxy/viewing",
        "source/original",
    ]


def test_a_bare_type_is_passed_through_as_a_wildcard():
    config = {"v": "{{assets.a1.resolve(accepts=proxy).uri}}"}
    client = _http([_item("a1", uri="s3://b/k.mp4")])
    _resolve(config, client)
    assert client.post.call_args.kwargs["json"]["accepts"] == ["proxy"]


def test_constraints_travel_per_item():
    config = {"v": "{{assets.a1.resolve(accepts=proxy, maxHeight=720).uri}}"}
    client = _http([_item("a1", uri="s3://b/k.mp4")])
    _resolve(config, client)
    body = client.post.call_args.kwargs["json"]
    assert body["requests"] == [{"assetId": "a1", "constraints": {"maxHeight": 720}}]


def test_a_missing_accepts_is_refused_rather_than_defaulted():
    # A default would silently pick a purpose the author never chose, and the node
    # would then process the wrong representation successfully.
    config = {"v": "{{assets.a1.resolve()}}"}
    with pytest.raises(AssetRefError, match="missing 'accepts'"):
        _resolve(config, _http([]))


# ---------------------------------------------------------------------------
# Batching
# ---------------------------------------------------------------------------


def test_references_sharing_accepts_are_one_call():
    config = {
        "a": "{{assets.a1.resolve(accepts=proxy/viewing).uri}}",
        "b": "{{assets.a2.resolve(accepts=proxy/viewing).uri}}",
    }
    client = _http([_item("a1", uri="s3://b/1.mp4"), _item("a2", uri="s3://b/2.mp4")])
    out = _resolve(config, client)
    assert client.post.call_count == 1
    assert out == {"a": "s3://b/1.mp4", "b": "s3://b/2.mp4"}


def test_identical_references_are_resolved_once():
    config = {
        "a": "{{assets.a1.resolve(accepts=proxy/viewing).uri}}",
        "b": "{{assets.a1.resolve(accepts=proxy/viewing).url}}",
    }
    client = _http([_item("a1", uri="s3://b/1.mp4", signed="https://signed/1")])
    out = _resolve(config, client)
    assert client.post.call_count == 1
    assert len(client.post.call_args.kwargs["json"]["requests"]) == 1
    assert out == {"a": "s3://b/1.mp4", "b": "https://signed/1"}


def test_different_accepts_lists_are_separate_calls():
    # accepts is a property of the batch request, so two references wanting different
    # purposes cannot share one.
    config = {
        "a": "{{assets.a1.resolve(accepts=proxy/viewing).uri}}",
        "b": "{{assets.a2.resolve(accepts=still/thumbnail).uri}}",
    }
    client = _http(
        [_item("a1", uri="s3://b/1.mp4")],
        [_item("a2", uri="s3://b/2.jpg", purpose="still/thumbnail")],
    )
    out = _resolve(config, client)
    assert client.post.call_count == 2
    assert out == {"a": "s3://b/1.mp4", "b": "s3://b/2.jpg"}


# ---------------------------------------------------------------------------
# Failure is failure
# ---------------------------------------------------------------------------


def test_an_unresolvable_reference_raises_instead_of_substituting_none():
    config = {"v": "{{assets.a1.resolve(accepts=proxy/viewing).url}}"}
    client = _http([_failed("a1")])
    with pytest.raises(AssetRefError, match="REPRESENTATION_UNAVAILABLE"):
        _resolve(config, client)


def test_an_archived_reference_says_so():
    config = {"v": "{{assets.a1.resolve(accepts=master/preservation).url}}"}
    client = _http([_failed("a1", decision="archived", code="ASSET_RESOLVE_ARCHIVED")])
    with pytest.raises(AssetRefError, match="ASSET_RESOLVE_ARCHIVED"):
        _resolve(config, client)


def test_one_bad_item_fails_the_call_even_when_a_sibling_resolved():
    config = {
        "a": "{{assets.a1.resolve(accepts=proxy/viewing).uri}}",
        "b": "{{assets.a2.resolve(accepts=proxy/viewing).uri}}",
    }
    client = _http([_item("a1", uri="s3://b/1.mp4"), _failed("a2")])
    with pytest.raises(AssetRefError, match="'a2'"):
        _resolve(config, client)


def test_a_short_result_list_is_refused_rather_than_matched_by_guesswork():
    config = {
        "a": "{{assets.a1.resolve(accepts=proxy/viewing).uri}}",
        "b": "{{assets.a2.resolve(accepts=proxy/viewing).uri}}",
    }
    client = _http([_item("a1", uri="s3://b/1.mp4")])
    with pytest.raises(AssetRefError, match="refusing to match them up"):
        _resolve(config, client)


def test_references_without_a_client_are_a_configuration_error():
    config = {"v": "{{assets.a1.resolve(accepts=proxy/viewing).url}}"}
    with pytest.raises(RuntimeError, match="http_client"):
        preflight_resolve_assets(config, http_client=None, asset_service_url=_URL)


def test_references_without_a_service_url_are_a_configuration_error():
    config = {"v": "{{assets.a1.resolve(accepts=proxy/viewing).url}}"}
    with pytest.raises(RuntimeError, match="asset_service_url"):
        preflight_resolve_assets(config, http_client=MagicMock(), asset_service_url=None)


# ---------------------------------------------------------------------------
# Lineage collection must never be what fails a run
# ---------------------------------------------------------------------------


def test_collect_reports_each_unique_reference_with_its_accepts():
    config = {
        "a": "{{assets.a1.resolve(accepts=proxy/viewing).uri}}",
        "b": "{{assets.a1.resolve(accepts=proxy/viewing).url}}",
        "c": "{{assets.a2.resolve(accepts=still/thumbnail).uri}}",
    }
    assert collect_asset_refs(config) == [
        {"kind": "asset", "id": "a1", "accepts": ["proxy/viewing"]},
        {"kind": "asset", "id": "a2", "accepts": ["still/thumbnail"]},
    ]


def test_collect_skips_a_malformed_reference_instead_of_raising():
    # Refusing a bad ref is preflight's job; lineage collection runs on the way past
    # and must not be the thing that kills the execution.
    assert collect_asset_refs({"v": "{{assets.a1.resolve()}}"}) == []


def test_nested_structures_are_walked():
    config = {"a": {"b": ["{{assets.a1.resolve(accepts=proxy/viewing).uri}}", 1, None]}}
    client = _http([_item("a1", uri="s3://b/1.mp4")])
    assert _resolve(config, client) == {"a": {"b": ["s3://b/1.mp4", 1, None]}}

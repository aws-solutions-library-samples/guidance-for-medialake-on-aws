"""``infra.assets_gateway`` — launch-time subject verification against ``POST /assets/resolve``.

Fail-closed on every answer that is not a statement about the assets: an outage, a 5xx,
a refused request, a malformed body, a short answer. A launch let through unverified is
exactly the behaviour this gateway exists to remove.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
import requests
from infra.assets_gateway import (
    AssetsGateway,
    ResolvedSubject,
    get_assets_gateway,
    reset_assets_gateway,
)

from shared_utilities.exceptions import CircuitBreakerOpenError

ENDPOINT = "https://api.example.test/v1"


def _response(status_code: int, body: dict | str) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = body if isinstance(body, str) else json.dumps(body)
    if isinstance(body, dict):
        resp.json.return_value = body
    else:
        resp.json.side_effect = ValueError("not json")
    return resp


def _ok(results: list[dict]) -> MagicMock:
    return _response(207, {"data": {"results": results}})


REF_A = {"kind": "asset", "assetId": "a-1"}
REF_B = {"kind": "asset", "assetId": "b-2"}


class TestResolveRefs:
    def test_each_ref_is_answered_in_order_with_its_type(self):
        with patch(
            "infra.assets_gateway._signed_post",
            return_value=_ok(
                [
                    {"ref": REF_A, "decision": "resolved", "asset": {"type": "Video"}},
                    {
                        "ref": REF_B,
                        "decision": "no_match",
                        "error": {"code": "NOT_FOUND", "reason": "asset b-2 not found"},
                    },
                ]
            ),
        ) as post:
            answers = AssetsGateway(ENDPOINT).resolve_refs("t1", [REF_A, REF_B])
        assert answers == [
            ResolvedSubject(decision="resolved", asset_type="video"),
            ResolvedSubject(decision="no_match", reason="asset b-2 not found"),
        ]
        assert answers[0].exists and not answers[1].exists
        url, body, headers = post.call_args.args[:3]
        assert url == f"{ENDPOINT}/assets/resolve"
        assert body == {"refs": [REF_A, REF_B], "include": ["display"]}
        assert headers == {"X-Source-Service": "pipelines-api", "X-Tenant-ID": "t1"}

    def test_no_refs_means_no_call(self):
        with patch("infra.assets_gateway._signed_post") as post:
            assert AssetsGateway(ENDPOINT).resolve_refs("t1", []) == []
        post.assert_not_called()

    def test_large_launches_are_chunked_to_the_resolvers_ceiling(self):
        refs = [{"kind": "asset", "assetId": f"a-{i}"} for i in range(250)]

        def answer(url, body, headers, timeout):
            return _ok([{"ref": r, "decision": "resolved"} for r in body["refs"]])

        with patch("infra.assets_gateway._signed_post", side_effect=answer) as post:
            answers = AssetsGateway(ENDPOINT).resolve_refs("t1", refs)
        assert len(answers) == 250 and all(a.exists for a in answers)
        assert [len(c.args[1]["refs"]) for c in post.call_args_list] == [100, 100, 50]

    def test_an_unconfigured_endpoint_fails_closed(self, monkeypatch):
        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
        with pytest.raises(CircuitBreakerOpenError):
            AssetsGateway("").resolve_refs("t1", [REF_A])

    @pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
    def test_transient_and_server_errors_fail_closed(self, status):
        with (
            patch("infra.assets_gateway._signed_post", return_value=_response(status, "")),
            pytest.raises(CircuitBreakerOpenError),
        ):
            AssetsGateway(ENDPOINT).resolve_refs("t1", [REF_A])

    def test_a_refused_request_is_not_read_as_missing_assets(self):
        """A 403 (lost capability) or 400 (our body) says nothing about the assets."""
        for status in (400, 403):
            with (
                patch("infra.assets_gateway._signed_post", return_value=_response(status, {})),
                pytest.raises(CircuitBreakerOpenError),
            ):
                AssetsGateway(ENDPOINT).resolve_refs("t1", [REF_A])

    def test_network_failure_fails_closed(self):
        with (
            patch(
                "infra.assets_gateway._signed_post",
                side_effect=requests.ConnectionError("down"),
            ),
            pytest.raises(CircuitBreakerOpenError),
        ):
            AssetsGateway(ENDPOINT).resolve_refs("t1", [REF_A])

    def test_a_short_or_unparseable_answer_fails_closed(self):
        with (
            patch("infra.assets_gateway._signed_post", return_value=_ok([])),
            pytest.raises(CircuitBreakerOpenError),
        ):
            AssetsGateway(ENDPOINT).resolve_refs("t1", [REF_A])
        with (
            patch("infra.assets_gateway._signed_post", return_value=_response(200, "<html>")),
            pytest.raises(CircuitBreakerOpenError),
        ):
            AssetsGateway(ENDPOINT).resolve_refs("t1", [REF_A])


def test_singleton_resets():
    reset_assets_gateway()
    first = get_assets_gateway()
    assert get_assets_gateway() is first
    reset_assets_gateway()
    assert get_assets_gateway() is not first

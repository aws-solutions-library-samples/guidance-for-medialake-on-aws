"""Which representation a manual-trigger run hands to the external state machine.

``_resolve_asset_source_uri`` exists because a manual trigger carries only an
``asset_id``, so a ``{{uri}}`` template has nothing to resolve against. It fetches the
asset tree and is documented to prefer the SOURCE representation — the raw ingested
bytes the external machine is meant to process.

It ranked candidates against the pre-migration FLAT purpose spellings
(``source_original`` / ``original`` / ``master``). The purpose vocabulary is now a closed
``type/subtype`` registry (``source/original``, ``master/preservation``, ...) with no
runtime mapping from the old names, so every candidate scored equal-worst, the sort
became a no-op, and this returned whichever representation the Asset Service listed
first. Nothing raised. On a video asset whose tree lists its thumbnail or viewing proxy
ahead of its source, the external machine silently received the wrong bytes.

These tests order the response with the source LAST, which is the only arrangement that
can tell a working preference apart from "first one wins".
"""

from __future__ import annotations

import json
from typing import Any

from handler import _resolve_asset_source_uri

_SOURCE_URI = "s3://bucket/ingest/interview.mov"
_PROXY_URI = "s3://bucket/derived/interview-proxy.mp4"
_THUMB_URI = "s3://bucket/derived/interview-thumb.jpg"


class _Response:
    status_code = 200

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.text = json.dumps(payload)

    def json(self) -> dict[str, Any]:
        return self._payload


class _Http:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.urls: list[str] = []

    def get(self, url: str) -> _Response:
        self.urls.append(url)
        return _Response(self._payload)


class _Logger:
    def warning(self, *args: Any, **kwargs: Any) -> None:
        pass

    def info(self, *args: Any, **kwargs: Any) -> None:
        pass


class _Ctx:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.http = _Http(payload)
        self.logger = _Logger()


def _asset_tree(representations: list[dict[str, Any]]) -> dict[str, Any]:
    return {"data": {"representations": representations}}


def _rep(purposes: list[str], uri: str) -> dict[str, Any]:
    return {
        "purposes": purposes,
        "components": [{"locations": [{"uri": uri}]}],
    }


def _env(monkeypatch) -> None:
    monkeypatch.setenv("ASSET_SERVICE_URL", "https://assets.example.test")


class TestSourcePreference:
    def test_prefers_the_source_original_over_a_proxy_listed_first(self, monkeypatch) -> None:
        """The regression: source listed LAST must still win."""
        _env(monkeypatch)
        ctx = _Ctx(
            _asset_tree(
                [
                    _rep(["still/thumbnail"], _THUMB_URI),
                    _rep(["proxy/viewing"], _PROXY_URI),
                    _rep(["source/original"], _SOURCE_URI),
                ]
            )
        )
        assert _resolve_asset_source_uri(ctx, "asset-1") == _SOURCE_URI

    def test_falls_back_to_a_master_when_there_is_no_source(self, monkeypatch) -> None:
        """``master/preservation`` outranks a proxy — it is a high-quality copy."""
        _env(monkeypatch)
        ctx = _Ctx(
            _asset_tree(
                [
                    _rep(["proxy/viewing"], _PROXY_URI),
                    _rep(["master/preservation"], _SOURCE_URI),
                ]
            )
        )
        assert _resolve_asset_source_uri(ctx, "asset-1") == _SOURCE_URI

    def test_preservation_outranks_mezzanine(self, monkeypatch) -> None:
        """Registry order is the preference order, and both are ``master/*``."""
        _env(monkeypatch)
        ctx = _Ctx(
            _asset_tree(
                [
                    _rep(["master/mezzanine"], _PROXY_URI),
                    _rep(["master/preservation"], _SOURCE_URI),
                ]
            )
        )
        assert _resolve_asset_source_uri(ctx, "asset-1") == _SOURCE_URI

    def test_a_legacy_flat_spelling_no_longer_counts_as_a_source(self, monkeypatch) -> None:
        """Guards the fix from being 'helpfully' widened back to the old names.

        A representation still carrying ``source_original`` is not a source as far as
        the closed registry is concerned. Ranking it as one would resurrect a second
        vocabulary, which is the thing the registry exists to prevent — so the proxy,
        being the only canonically-ranked candidate here, is what comes back.
        """
        _env(monkeypatch)
        ctx = _Ctx(
            _asset_tree(
                [
                    _rep(["proxy/viewing"], _PROXY_URI),
                    _rep(["source_original"], _SOURCE_URI),
                ]
            )
        )
        assert _resolve_asset_source_uri(ctx, "asset-1") == _PROXY_URI

    def test_no_asset_service_configured_returns_none(self, monkeypatch) -> None:
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        ctx = _Ctx(_asset_tree([_rep(["source/original"], _SOURCE_URI)]))
        assert _resolve_asset_source_uri(ctx, "asset-1") is None
        assert ctx.http.urls == []

"""reconcile-live-partition 1.6.1: the voice labels read stays under the API's query-string cap."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import identity_client as ic
import pytest


class _Response:
    def __init__(self, body: dict) -> None:
        self.status_code = 200
        self._body = body

    def json(self) -> dict:
        return self._body


class _Http:
    def __init__(self) -> None:
        self.urls: list[str] = []

    def get(self, url: str, **_kwargs) -> _Response:
        self.urls.append(url)
        ids = (parse_qs(urlparse(url).query).get("personIds") or [""])[0].split(",")
        persons = {pid: {"name": pid} for pid in ids if pid}
        return _Response(
            {"data": {"voiceMatching": True, "speakers": {"a/H1": {}}, "persons": persons}}
        )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(ic, "get_base_url", lambda: "https://api.example/v1")
    http = _Http()
    return ic.IdentityClient(SimpleNamespace(http=http, node_run_id="r1"), "policy"), http


def test_fifty_persons_are_read_in_requests_under_the_waf_cap(client):
    identity, http = client
    ids = [f"entity-{i:08d}-0000-5000-8000-000000000000" for i in range(50)]
    labels = identity.voice_labels("01a217836d5c_87f6878c18d5", ids)
    assert len(http.urls) == 2
    assert all(len(urlparse(u).query) < 2048 for u in http.urls)
    assert sorted(labels["persons"]) == sorted(ids)
    assert labels["voiceMatching"] is True and labels["speakers"] == {"a/H1": {}}


def test_no_persons_is_one_asset_read(client):
    identity, http = client
    identity.voice_labels("asset", [])
    assert len(http.urls) == 1 and "personIds" not in http.urls[0]

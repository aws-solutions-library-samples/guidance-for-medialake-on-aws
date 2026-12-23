"""An execution pins each prompt binding once and every step reads the pin."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from medialake_node_core import prompt_pins
from medialake_node_core.prompt_pins import (
    PromptPinError,
    binding_key,
    needs_pin,
    pin_prompt_references,
)


class _NotFoundError(Exception):
    def __init__(self) -> None:
        super().__init__("NoSuchKey")
        self.response = {"Error": {"Code": "NoSuchKey"}}


class _PreconditionError(Exception):
    def __init__(self) -> None:
        super().__init__("PreconditionFailed")
        self.response = {"Error": {"Code": "PreconditionFailed"}}


class _Client:
    def __init__(self, store: dict[str, bytes]) -> None:
        self.store = store
        self.puts: list[dict[str, Any]] = []

    def put_object(self, **kw: Any) -> None:
        self.puts.append(kw)
        key = f"{kw['Bucket']}/{kw['Key']}"
        if kw.get("IfNoneMatch") == "*" and key in self.store:
            raise _PreconditionError()
        self.store[key] = kw["Body"]


class _S3:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.client = _Client(self.store)

    def _key(self, uri: str) -> str:
        return uri[len("s3://") :]

    def get_json(self, uri: str) -> Any:
        if self._key(uri) not in self.store:
            raise _NotFoundError()
        return json.loads(self.store[self._key(uri)])

    def put_json(self, uri: str, data: dict[str, Any]) -> None:
        self.store[self._key(uri)] = json.dumps(data).encode()


class _Http:
    def __init__(self, versions: dict[str, str]) -> None:
        self.versions, self.calls = versions, []

    def get(self, url: str, **kw: Any) -> Any:
        self.calls.append(url)
        prompt = url.split("/prompts/")[1].split("/resolve")[0]
        query = url.split("?")[1] if "?" in url else ""
        version = self.versions[f"{prompt}|{query}"]
        return {"data": {"promptId": prompt, "version": version, "contentDigest": "sha256:x"}}


def _pin(config, s3, http, run="nr-1"):
    return pin_prompt_references(
        config,
        s3=s3,
        http=http,
        tenant_id="t-1",
        execution_prefix="executions/t-1/p/e/",
        data_bucket="data",
        node_run_id=run,
    )


def test_a_range_is_resolved_once_and_substituted_as_an_exact_version(monkeypatch):
    monkeypatch.setenv("MODELS_SERVICE_URL", "https://api.example/v1/models")
    prompt_pins.service_url.__globals__["reset_cache"]()
    s3, http = _S3(), _Http({"describe|range=%5E2": "2.3.1"})
    cfg = {"prompt": {"promptId": "describe", "range": "^2"}, "variables": {"a": 1}}

    out = _pin(cfg, s3, http)

    assert out["prompt"] == {"promptId": "describe", "version": "2.3.1", "pinnedFrom": "^2"}
    assert out["variables"] == {"a": 1} and cfg["prompt"]["range"] == "^2"  # input untouched
    pins = json.loads(s3.store["data/executions/t-1/p/e/prompt-pins.json"])
    assert pins["describe|^2"]["version"] == "2.3.1" and pins["describe|^2"]["pinnedBy"] == "nr-1"
    assert s3.client.puts[0]["IfNoneMatch"] == "*"

    # A later step (another iteration, a retry) reads the pin and asks the service nothing.
    http.versions["describe|range=%5E2"] = "2.4.0"  # a publish in between
    again = _pin(cfg, s3, http, run="nr-2")
    assert again["prompt"]["version"] == "2.3.1"
    assert len(http.calls) == 1


def test_a_lost_race_takes_the_winners_pin(monkeypatch):
    monkeypatch.setenv("MODELS_SERVICE_URL", "https://api.example/v1/models")
    prompt_pins.service_url.__globals__["reset_cache"]()
    s3, http = _S3(), _Http({"p|range=%5E1": "1.9.0"})
    # Another iteration wrote first, with an older resolution.
    s3.store["data/executions/t-1/p/e/prompt-pins.json"] = b""
    original_put = s3.client.put_object

    def racing_put(**kw):
        s3.store["data/executions/t-1/p/e/prompt-pins.json"] = json.dumps(
            {"p|^1": {"promptId": "p", "version": "1.8.0"}}
        ).encode()
        return original_put(**kw)

    del s3.store["data/executions/t-1/p/e/prompt-pins.json"]
    s3.client.put_object = racing_put
    out = _pin({"prompt": {"promptId": "p", "range": "^1"}}, s3, http)
    assert out["prompt"]["version"] == "1.8.0"


def test_a_second_binding_extends_the_document_and_labels_pin_too(monkeypatch):
    monkeypatch.setenv("MODELS_SERVICE_URL", "https://api.example/v1/models")
    prompt_pins.service_url.__globals__["reset_cache"]()
    s3 = _S3()
    http = _Http({"a|range=%5E1": "1.0.0", "b|label=production": "3.2.0"})
    _pin({"prompt": {"promptId": "a", "range": "^1"}}, s3, http)
    out = _pin({"prompt_reference": {"promptId": "b", "label": "production"}}, s3, http)
    assert out["prompt_reference"] == {"promptId": "b", "version": "3.2.0", "pinnedFrom": "production"}
    pins = json.loads(s3.store["data/executions/t-1/p/e/prompt-pins.json"])
    assert set(pins) == {"a|^1", "b|production"}


def test_exact_versions_inline_prompts_and_plain_configs_are_left_alone():
    assert not needs_pin({"promptId": "p", "version": "1.0.0"})
    assert not needs_pin({"promptId": "p", "inline": {"body": "x"}})
    assert not needs_pin("p")
    assert needs_pin({"promptId": "p"}) and binding_key({"promptId": "p"}) == "p|latest"
    cfg = {"model": "m", "prompt": {"promptId": "p", "version": "1.0.0"}}
    assert _pin(cfg, _S3(), _Http({})) is cfg


def test_a_service_that_names_no_version_fails_the_step(monkeypatch):
    monkeypatch.setenv("MODELS_SERVICE_URL", "https://api.example/v1/models")
    prompt_pins.service_url.__globals__["reset_cache"]()

    class _Empty:
        def get(self, url, **kw):
            return {"data": {}}

    with pytest.raises(PromptPinError):
        _pin({"prompt": {"promptId": "p", "range": "^1"}}, _S3(), _Empty())

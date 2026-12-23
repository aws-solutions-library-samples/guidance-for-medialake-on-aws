"""``use_prompt`` and ``run_prompt``.

Both are runtime-local tools over the turn's gateway client. ``use_prompt``
describes first, applies text and JSON prompts, and hands anything that needs a
model to ``run_prompt``, which is a paid call on the approval list.
"""

from __future__ import annotations

import json

import agui_runtime
import prompt_tools
import pytest
import server  # noqa: F401 — the harness stubs the runtime; the import proves wiring compiles
from prompt_tools import run_prompt_impl, use_prompt_impl


class Gateway:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, name, arguments):
        self.calls.append((name, arguments))
        return self.answers[name]


_META = {"data": {"promptId": "p-1", "slug": "describe", "name": "Describe", "latestVersion": "1.2.0", "labels": {"production": "1.1.0"}}}
_VERSION = {
    "data": {
        "version": "1.2.0",
        "produces": "json",
        "variables": [{"name": "photo", "type": "image", "purpose": "source", "required": True, "description": "The image"}],
        "output": {"schema": {"type": "object"}, "strict": False},
    }
}
_COMPILED_TEXT = {
    "data": {
        "promptId": "p-1",
        "slug": "describe",
        "version": "1.2.0",
        "produces": "json",
        "ir": {"messages": [{"role": "user", "parts": [{"type": "text", "text": "Describe"}]}]},
        "output": {"resolvedSchema": {"type": "object"}, "strict": False},
        "settings": {"temperature": 0.2},
        "needs": {"inputModalities": ["image"], "segmentation": False, "libraryKinds": []},
    }
}


def test_the_first_call_describes_the_newest_version_without_rendering():
    gw = Gateway({"get_prompt": _META, "get_prompt_version": _VERSION})
    answer = use_prompt_impl(gw, prompt="describe")
    assert answer["mode"] == "describe"
    assert answer["version"] == "1.2.0"
    assert answer["variables"] == [
        {"name": "photo", "type": "image", "purpose": "source", "required": True, "description": "The image"}
    ]
    assert answer["outputSchema"] == {"type": "object"}
    assert answer["wouldUse"] == "apply"
    assert [name for name, _ in gw.calls] == ["get_prompt", "get_prompt_version"]
    assert gw.calls[1][1] == {"prompt_ref": "describe", "version": "1.2.0"}


def test_a_label_describes_that_labels_version():
    gw = Gateway({"get_prompt": _META, "get_prompt_version": _VERSION})
    use_prompt_impl(gw, prompt="describe", label="production")
    assert gw.calls[1][1]["version"] == "1.1.0"


def test_an_unpublished_prompt_is_reported_not_compiled():
    gw = Gateway({"get_prompt": {"data": {"promptId": "p-2", "latestVersion": None, "labels": {}}}})
    assert use_prompt_impl(gw, prompt="p-2")["mode"] == "unavailable"
    assert len(gw.calls) == 1


def test_apply_returns_the_rendered_messages_and_asks_for_the_execution_record():
    gw = Gateway({"compile_prompt": _COMPILED_TEXT})
    answer = use_prompt_impl(gw, prompt="describe", variables=json.dumps({"photo": {"assetId": "a-1"}}))
    assert answer["mode"] == "apply"
    assert answer["messages"] == _COMPILED_TEXT["data"]["ir"]["messages"]
    assert answer["outputSchema"] == {"type": "object"}
    assert "record_prompt_execution" in answer["instructions"]
    assert gw.calls == [
        ("compile_prompt", {"prompt_ref": "describe", "variables": {"photo": {"assetId": "a-1"}}})
    ]


def test_the_default_reference_is_the_newest_version_and_latest_is_not_a_label():
    gw = Gateway({"compile_prompt": _COMPILED_TEXT})
    use_prompt_impl(gw, prompt="describe", variables={"photo": {"assetId": "a-1"}}, label="latest")
    assert "label" not in gw.calls[0][1]
    use_prompt_impl(gw, prompt="describe", variables={"photo": {"assetId": "a-1"}}, label="production")
    assert gw.calls[1][1]["label"] == "production"
    use_prompt_impl(gw, prompt="describe", variables={"photo": {"assetId": "a-1"}}, version="1.0.0")
    assert gw.calls[2][1]["version"] == "1.0.0"


@pytest.mark.parametrize(
    ("patch", "why"),
    [
        ({"produces": "image"}, "produces image"),
        ({"needs": {"segmentation": True}}, "segments a video"),
        ({"needs": {"libraryKinds": ["voice"]}}, "reference library"),
        ({"output": {"resolvedSchema": {"type": "object"}, "strict": True}}, "strict JSON"),
    ],
)
def test_prompts_the_assistant_cannot_follow_itself_are_sent_to_run_prompt(patch, why):
    compiled = {"data": {**_COMPILED_TEXT["data"], **patch}}
    gw = Gateway({"compile_prompt": compiled})
    answer = use_prompt_impl(gw, prompt="describe", variables={"photo": {"assetId": "a-1"}})
    assert answer["mode"] == "run_required"
    assert why in answer["why"]
    assert "run_prompt" in answer["next"]


def test_run_prompt_sends_the_prompt_reference_to_invoke_model():
    gw = Gateway({"invoke_model": {"data": {"output": {"text": "ok"}, "usage": {"inputTokens": 3}, "invocationId": "inv-1"}}})
    answer = run_prompt_impl(gw, prompt="describe", variables='{"photo": {"assetId": "a-1"}}', model="default-vision")
    assert answer == {
        "mode": "run",
        "promptId": "describe",
        "output": {"text": "ok"},
        "usage": {"inputTokens": 3},
        "invocationId": "inv-1",
        "provenance": None,
    }
    (name, body), = gw.calls
    assert name == "invoke_model"
    assert body["model"] == "default-vision"
    assert body["prompt"] == {
        "type": "prompt_service",
        "promptRef": {"promptId": "describe"},
        "variables": {"photo": {"assetId": "a-1"}},
    }
    # A compiled prompt supplies the messages; the request schema refuses both.
    assert "messages" not in body["input"]


def test_variables_must_be_a_json_object():
    with pytest.raises(ValueError):
        use_prompt_impl(Gateway({}), prompt="describe", variables="[1]")


def test_run_prompt_needs_approval_and_use_prompt_does_not(monkeypatch):
    monkeypatch.delenv(agui_runtime.HITL_OVERRIDE_ENV_VAR, raising=False)
    assert agui_runtime.requires_human_approval(prompt_tools.RUN_PROMPT_TOOL)
    assert not agui_runtime.requires_human_approval(prompt_tools.USE_PROMPT_TOOL)


def test_the_tools_are_local_and_named_for_the_adapter():
    assert {"use_prompt", "run_prompt"} == prompt_tools.PROMPT_TOOL_NAMES
    built = prompt_tools.prompt_tools()
    assert [getattr(t, "__name__", getattr(t, "tool_name", "")) for t in built] == ["use_prompt", "run_prompt"]

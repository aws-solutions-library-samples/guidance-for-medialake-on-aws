"""``{{nodes.<alias>.output.<path>}}`` list indexes and ``?? <default>`` values.

The JS resolver (``layers/node-middleware-js/.../node_variable_resolver.ts``) has the
same grammar, pinned by ``runtime_parity.test.mjs``, and the same cases in
``node_variable_resolver.test.mjs``.
"""

from __future__ import annotations

import os
import sys
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from medialake_node_core.node_variable_resolver import (
    _NODES_PATTERN,
    resolve_node_variables,
    resolve_reference_path,
)


class _S3:
    def __init__(self, outputs: dict[str, Any]) -> None:
        self.outputs = outputs

    def node_output_uri(self, instance_id: str) -> str:
        return f"s3://b/p/nodes/{instance_id}/output.json"

    def get_json(self, uri: str) -> Any:
        instance_id = uri.split("/nodes/")[1].split("/")[0]
        if instance_id not in self.outputs:
            raise KeyError(uri)
        return {"data": self.outputs[instance_id]}


DATA = {"items": [{"t": "a"}, {"t": "b"}], "n": 0, "x": {"y": None}}


def _resolve(config: dict[str, Any]) -> dict[str, Any]:
    return resolve_node_variables(
        config, aliases={"src": "n_src"}, execution_prefix="p/", s3_helpers=_S3({"n_src": DATA})
    )


class TestIndexes:
    def test_bracket_negative_and_numeric_segments(self) -> None:
        out = _resolve(
            {
                "first": "{{nodes.src.output.items[0].t}}",
                "last": "{{nodes.src.output.items[-1].t}}",
                "dotted": "{{nodes.src.output.items.1.t}}",
            }
        )
        assert out == {"first": "a", "last": "b", "dotted": "b"}

    def test_an_index_past_the_end_is_unresolved(self) -> None:
        """Without a default it fails the step, like any reference that does not resolve."""
        from medialake_node_core.node_variable_resolver import UnresolvedReferenceError

        with pytest.raises(UnresolvedReferenceError, match=r"items\[5\]"):
            _resolve({"gone": "{{nodes.src.output.items[5].t}}"})

    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("items[0].t", "a"),
            ("items[-2].t", "a"),
            ("items[2]", None),
            ("x.y.z", None),
            ("x[0]", None),
            ("n[0]", None),
            ("items", DATA["items"]),
        ],
    )
    def test_path_walk(self, path: str, expected: Any) -> None:
        assert resolve_reference_path(DATA, path) == expected


class TestDefaults:
    def test_typed_defaults(self) -> None:
        out = _resolve(
            {
                "lang": '{{nodes.src.output.lang ?? "en"}}',
                "count": "{{nodes.src.output.count??3}}",
                "off": "{{nodes.src.output.flag ?? false}}",
                "none": "{{nodes.src.output.x.y ?? null}}",
                "zero": "{{nodes.src.output.n ?? 5}}",
            }
        )
        assert out == {"lang": "en", "count": 3, "off": False, "none": None, "zero": 0}

    def test_embedded_default(self) -> None:
        out = _resolve(
            {"key": 'out/{{nodes.src.output.lang ?? "en"}}/{{nodes.src.output.x ?? null}}.json'}
        )
        # `x` exists (an object), so it embeds; only a missing value falls back.
        assert out["key"].startswith("out/en/")
        out = _resolve(
            {"key": 'out/{{nodes.src.output.lang ?? "en"}}/{{nodes.src.output.q ?? null}}.json'}
        )
        assert out["key"] == "out/en/.json"

    def test_unknown_alias_uses_the_default(self) -> None:
        assert _resolve({"v": '{{nodes.ghost.output.v ?? "d"}}'}) == {"v": "d"}


@pytest.mark.parametrize(
    "text",
    [
        "{{nodes.src.output.items[]}}",
        "{{nodes.src.output.items[x]}}",
        "{{nodes.src.output.x ?? en}}",
        '{{nodes.src.output.x ?? "a\\"b"}}',
        "{{nodes.src.output.}}",
    ],
)
def test_malformed_references_are_not_matched(text: str) -> None:
    assert _NODES_PATTERN.fullmatch(text) is None


class TestInlinePromptsAreLeftAlone:
    """An ``{inline: …}`` prompt's content is Handlebars the Prompt Service renders.

    A ``{{nodes.*}}`` lookalike inside it is the author's text; substituting it here
    would both corrupt the prompt and fail the step on an "unresolved" reference the
    author never made. Upstream values reach the prompt only through ``variables``.
    """

    def test_the_inline_body_is_not_substituted_but_the_variables_are(self) -> None:
        out = _resolve(
            {
                "prompt": {
                    "inline": {
                        "body": "Say {{greeting}} about {{nodes.src.output.items[0].t}}",
                        "variables": [{"name": "greeting", "type": "text"}],
                    }
                },
                "variables": {"greeting": "{{nodes.src.output.items[1].t}}"},
            }
        )
        assert out["prompt"]["inline"]["body"] == (
            "Say {{greeting}} about {{nodes.src.output.items[0].t}}"
        )
        assert out["variables"] == {"greeting": "b"}

    def test_a_catalog_reference_beside_inline_is_still_resolved(self) -> None:
        out = _resolve(
            {"prompt": {"inline": {"body": "x"}, "label": "{{nodes.src.output.items[0].t}}"}}
        )
        assert out["prompt"]["label"] == "a"

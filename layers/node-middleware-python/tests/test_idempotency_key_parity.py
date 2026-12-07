"""The idempotency key is derived twice — Python and TypeScript — and must agree.

Two implementations because a node is packaged either as a Python zip or a Node 24 zip and
neither can import the other. They key the SAME service, so a divergence is not cosmetic: a
node rewritten from one runtime to the other would present different keys for the same work,
and the Models Service's de-duplication — the thing that stops a Step Functions retry paying
twice for a fifteen-minute model run — would silently stop applying.

The specific thing pinned here is ``chunk_index``, because it was MISSING from both. Every
iteration of a fanned-out node presented the same key (same execution, same node, and
``call_index`` restarting at 0 in each iteration's own fresh Lambda), so the service
deduplicated them and handed every iteration the FIRST one's job. An 11-window transcription
fan-out returned 11 byte-identical chunk outputs and reported success.

Compared as a FORMULA rather than by running the TypeScript: the JS half is checked by reading
its source for the same colon-joined field order. That is weaker than executing it and it is
what can be done in a Python suite — the JS suite has its own test of the value.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PY = _REPO_ROOT / "layers/node-middleware-python/python/medialake_node_core/models.py"
_JS = _REPO_ROOT / "layers/node-middleware-js/nodejs/node_middleware/models.ts"

#: The field order both sides must hash, in order.
_EXPECTED_FIELDS = ("execution_id", "node_ref", "chunk_index", "index")
_EXPECTED_FIELDS_JS = ("executionId", "nodeRef", "chunkIndex", "index")


def _python_formula() -> str:
    source = _PY.read_text(encoding="utf-8")
    match = re.search(r'f"([^"]*)"\.encode\(\)', source)
    assert match is not None, "could not find the Python key formula in models.py"
    return match.group(1)


def _js_formula() -> str:
    source = _JS.read_text(encoding="utf-8")
    match = re.search(r"\.update\(`([^`]+)`\)", source)
    assert match is not None, "could not find the JS key formula in models.ts"
    return match.group(1)


def test_both_files_were_found() -> None:
    """Guard the paths; a rename would make every assertion below vacuous."""
    assert _PY.is_file() and _JS.is_file()


def test_python_hashes_the_expected_fields_in_order() -> None:
    formula = _python_formula()
    found = re.findall(r"\{(\w+)\}", formula)
    assert tuple(found) == _EXPECTED_FIELDS, (
        f"Python key formula is {formula!r}; expected the fields {_EXPECTED_FIELDS} in that order"
    )


def test_javascript_hashes_the_expected_fields_in_order() -> None:
    formula = _js_formula()
    found = re.findall(r"\$\{[\w.?]*?(\w+)\}", formula)
    assert tuple(found) == _EXPECTED_FIELDS_JS, (
        f"JS key formula is {formula!r}; expected the fields {_EXPECTED_FIELDS_JS} in that order"
    )


def test_the_two_formulas_have_the_same_shape() -> None:
    """Same field count, same separator. A reordering on one side only is the real risk."""
    py = re.findall(r"\{(\w+)\}", _python_formula())
    js = re.findall(r"\$\{[\w.?]*?(\w+)\}", _js_formula())
    assert len(py) == len(js), f"Python hashes {len(py)} fields, JS hashes {len(js)}"
    assert _python_formula().count(":") == _js_formula().count(":")


def test_neither_side_forgot_the_map_iteration() -> None:
    """The regression that cost a 61-minute run, stated as its own case."""
    assert "chunk_index" in _python_formula(), (
        "the Python idempotency key does not include the Map chunk index, so every iteration "
        "of a fanned-out node will present the same key and be handed the first one's job"
    )
    assert "chunkIndex" in _js_formula(), (
        "the JS idempotency key does not include the Map chunk index. JS nodes are not "
        "Map-eligible today, so this is latent rather than live — but it is the same fault"
    )


def test_both_sides_key_on_the_node_instance_before_the_node_type() -> None:
    """The node TYPE is shared by every instance of a node in one pipeline.

    Keyed on it, a music-detection submit and a music-identification submit — two
    instances of ``audio-analysis-submit`` — presented the same key, and the second was
    handed the first one's job. Both sides must prefer the instance id and fall back to
    the type only when no instance id is known.
    """
    py = _PY.read_text(encoding="utf-8")
    js = _JS.read_text(encoding="utf-8")
    assert re.search(
        r'node_ref = self\.caller_context\.get\("instance_id"\) or self\.caller_context\.get\("node_id"\)',
        py,
    ), "the Python key does not prefer the node instance id over the node type"
    assert re.search(r"const nodeRef = this\.instanceId \|\| this\.callerContext\?\.nodeId;", js), (
        "the JS key does not prefer the node instance id over the node type"
    )

"""A node-scoped validation error names the node it is about.

The message names it by alias for a person; ``instance_id`` is for the canvas,
which uses it to point at the node. Graph-wide errors leave it unset.
"""

from __future__ import annotations

from domain.validation import ValidationResult

from pipelines.api.routes._validation_errors import validation_failed_response


def test_add_carries_an_optional_node():
    r = ValidationResult()
    r.add(
        "PIPE_009", "Required input 'x' on node 'a' has no incoming connections.", instance_id="n_a"
    )
    r.add("PIPE_006", "Cyclic dependency detected involving nodes: ['a', 'b']")
    assert [e.instance_id for e in r.errors] == ["n_a", None]


def test_the_response_lists_every_error_and_the_node_when_known():
    import json

    r = ValidationResult()
    r.add(
        "PIPE_009",
        "Required input 'upstream_result' on node 'presign_2' has no incoming connections.",
        instance_id="n_p2",
    )
    r.add(
        "PIPE_009",
        "Required input 'audio' on node 'transcribe_2' has no incoming connections.",
        instance_id="n_t2",
    )
    r.add("PIPE_006", "Cyclic dependency detected involving nodes: ['a', 'b']")
    resp = validation_failed_response(r.errors)
    body = json.loads(resp.body)["error"]

    assert body["code"] == "PIPE_VALIDATION_FAILED"
    assert body["message"] == (
        "Required input 'upstream_result' on node 'presign_2' has no incoming connections. "
        "(and 2 more problems)"
    )
    assert [d.get("instanceId") for d in body["details"]] == ["n_p2", "n_t2", None]

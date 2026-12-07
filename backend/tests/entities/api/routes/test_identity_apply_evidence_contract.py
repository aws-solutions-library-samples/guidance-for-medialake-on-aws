"""``identity-apply``'s evidence POST body must satisfy the route's model.

The node and the route live in different trees, run in different processes, and
each carries its own tests — which is the exact shape of the PersonaIdentity
build's three late bugs ("a shape agreed on by two components, tested only by
each component against itself"). The node's suite asserts what it SENDS; the
route's suite asserts what it ACCEPTS; nothing asserted they were the same thing.

So this file reads the node's source (AST, not import — the handler needs the
node middleware on its path and this is the entities domain's process), lifts the
literal body out of the one ``/evidence`` POST, and runs it through the REAL
request model and the REAL pointer validator. A field renamed on either side
fails here, next to both contracts, instead of as a 400 in a deployed pipeline
that the node logs as a warning and swallows.

"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[5]
_NODE_HANDLER = _REPO / "extensions" / "nodes" / "identity-apply" / "1.0.0" / "src" / "handler.py"


def _evidence_post_body() -> dict:
    """The dict literal passed as ``json=`` to the ``/evidence`` POST.

    Located structurally: the call whose first argument is an f-string ending in
    ``/evidence``. Non-literal values (names, attribute reads) are rendered as
    the placeholder ``"x"`` — this test pins the SHAPE, and the values the node
    computes are its own suite's business.
    """
    tree = ast.parse(_NODE_HANDLER.read_text())
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not (node.args and isinstance(node.args[0], ast.JoinedStr)):
            continue
        tail = node.args[0].values[-1]
        if not (isinstance(tail, ast.Constant) and str(tail.value).endswith("/evidence")):
            continue
        for keyword in node.keywords:
            if keyword.arg == "json" and isinstance(keyword.value, ast.Dict):
                return _render(keyword.value)
    raise AssertionError(f"no /evidence POST with a literal json= body found in {_NODE_HANDLER}")


def _render(node: ast.expr):
    if isinstance(node, ast.Dict):
        return {
            _render(key): _render(value) for key, value in zip(node.keys, node.values, strict=True)
        }
    if isinstance(node, ast.Constant):
        return node.value
    return "x"  # a computed value; shape is what is under test


@pytest.fixture(scope="module")
def body() -> dict:
    return _evidence_post_body()


class TestTheBodySatisfiesTheRoute:
    def test_the_request_model_accepts_it(self, body):
        """`extra="forbid"` on the model means an extra key the node grows is a
        400 in production — and a failure HERE first."""
        from models import AttachEvidenceRequest

        parsed = AttachEvidenceRequest.model_validate(body)
        assert parsed.modality == "celebrity"

    def test_the_pointer_satisfies_the_domain_validator(self, body):
        """The validator refuses unknown fields and missing ones alike, so this
        pins the pointer keys to POINTER_FIELDS['celebrity'] exactly."""
        from domain.evidence import validate_pointer

        validate_pointer(body["modality"], body["pointer"])

    def test_the_authorization_is_a_review(self, body):
        """identity-apply applies a REVIEWER's decision; its bindings must carry
        the review as authorization, never a policyRef — that distinction is the
        whole audit trail."""
        assert set(body["authorization"]) == {"reviewId"}

    def test_the_provider_is_the_literal_the_reverse_lookup_will_be_asked_with(self, body):
        """The provider is half the canonical evidence key. A node that spells it
        `rekognition` while a lookup asks for `aws-rekognition` stores a binding
        nobody can find — no error on either side."""
        assert body["pointer"]["provider"] == "aws-rekognition"

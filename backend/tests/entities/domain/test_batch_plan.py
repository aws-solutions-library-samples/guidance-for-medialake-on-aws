"""Batch envelope validation: refused whole, before any write."""

from __future__ import annotations

import pytest
from domain.batch_plan import BatchEnvelopeError, endpoints, plan, resolve


def _op(ref, type_="create", payload=None, **extra):
    return {"ref": ref, "type": type_, "payload": payload if payload is not None else {}, **extra}


def _code(body):
    with pytest.raises(BatchEnvelopeError) as exc:
        plan(body, batch_id="b1")
    return exc.value.code


def test_a_valid_envelope_plans_in_request_order_with_default_keys():
    ops = plan(
        {
            "operations": [
                _op("p", payload={"entityTypeId": "person", "name": "A"}),
                _op(
                    "u",
                    "updateCore",
                    {"entityId": {"$ref": "p"}, "expectedVersion": 1, "name": "B"},
                ),
            ]
        },
        batch_id="b1",
    )
    assert [(o.ref, o.idempotency_key, o.depends_on) for o in ops] == [
        ("p", "b1:p", set()),
        ("u", "b1:u", {"p"}),
    ]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ([], "VALIDATION_ERROR"),
        ({"operations": []}, "VALIDATION_ERROR"),
        ({"operations": [_op("a")], "extra": 1}, "VALIDATION_ERROR"),
        ({"operations": [_op(f"r{i}") for i in range(101)]}, "BATCH_TOO_LARGE"),
        ({"operations": [_op("a"), _op("a")]}, "DUPLICATE_REF"),
        ({"operations": [_op("a", "purge")]}, "UNKNOWN_OPERATION"),
        ({"operations": [_op("a", payload=[])]}, "VALIDATION_ERROR"),
        ({"operations": [_op("bad ref!")]}, "VALIDATION_ERROR"),
        # forward ref, and so no cycle can be expressed
        (
            {
                "operations": [
                    _op("l", "addRelationship", {"entityId": {"$ref": "p"}, "targetEntityId": "x"}),
                    _op("p"),
                ]
            },
            "INVALID_REF",
        ),
        # a ref must name a create
        (
            {
                "operations": [
                    _op("u", "updateCore", {"entityId": "e1", "expectedVersion": 1}),
                    _op("l", "addRelationship", {"entityId": {"$ref": "u"}, "targetEntityId": "x"}),
                ]
            },
            "INVALID_REF",
        ),
        ({"operations": [_op("u", "updateCore", {"entityId": "e1"})]}, "EXPECTED_VERSION_REQUIRED"),
        (
            {"operations": [_op("a", idempotencyKey="k"), _op("b", idempotencyKey="k")]},
            "VALIDATION_ERROR",
        ),
    ],
)
def test_bad_envelopes_are_refused_whole(body, code):
    assert _code(body) == code


def test_refs_resolve_anywhere_in_the_payload_and_name_endpoints():
    ops = plan(
        {
            "operations": [
                _op("p"),
                _op("l", "addRelationship", {"entityId": "e1", "targetEntityId": {"$ref": "p"}}),
            ]
        },
        batch_id="b",
    )
    created = {"p": "entity-9"}
    assert resolve(ops[1].payload, created) == {"entityId": "e1", "targetEntityId": "entity-9"}
    assert endpoints(ops[1], created) == ["e1", "entity-9"]
    assert endpoints(ops[0], created) == ["entity-9"]

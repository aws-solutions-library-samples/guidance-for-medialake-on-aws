"""Self-tests for ``tests._support.iam_policy_subset``.

The connector and satellite boundary tests rely on this checker to catch a grant
the boundary would cap; if it passed everything, they would prove nothing.
"""

from __future__ import annotations

import pytest

from tests._support.iam_policy_subset import assert_allowed, uncovered

BOUNDARY = {
    "Version": "2012-10-17",
    "Statement": [
        {
            "Sid": "Objects",
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:PutObject"],
            "Resource": ["arn:aws:s3:::*/*"],
        },
        {
            "Sid": "Kms",
            "Effect": "Allow",
            "Action": ["kms:Decrypt"],
            "Resource": ["arn:aws:kms:*:111122223333:key/*"],
            "Condition": {"StringLike": {"kms:ViaService": "s3.*.amazonaws.com"}},
        },
        {"Sid": "Tracing", "Effect": "Allow", "Action": ["xray:PutTraceSegments"], "Resource": "*"},
    ],
}


def _stmt(action, resource, condition=None):
    stmt = {"Effect": "Allow", "Action": action, "Resource": resource}
    if condition:
        stmt["Condition"] = condition
    return stmt


def test_a_covered_grant_passes():
    assert_allowed(
        BOUNDARY,
        [
            _stmt(["s3:getobject"], ["arn:aws:s3:::bucket/prefix/*"]),
            _stmt(
                "kms:Decrypt",
                "arn:aws:kms:eu-west-1:111122223333:key/*",
                {"StringEquals": {"kms:ViaService": "s3.eu-west-1.amazonaws.com"}},
            ),
            _stmt("xray:PutTraceSegments", "*"),
        ],
    )


def test_a_wider_inline_resource_fails():
    problems = uncovered(BOUNDARY, [_stmt("s3:GetObject", "*")])
    assert problems and "no boundary statement" in problems[0]


def test_a_missing_action_fails():
    problems = uncovered(BOUNDARY, [_stmt("s3:DeleteObject", "arn:aws:s3:::bucket/*")])
    assert problems


def test_a_boundary_condition_the_inline_grant_lacks_fails():
    problems = uncovered(
        BOUNDARY, [_stmt("kms:Decrypt", "arn:aws:kms:eu-west-1:111122223333:key/*")]
    )
    assert problems and "condition" in problems[0]


def test_a_matching_boundary_deny_fails():
    boundary = {
        "Statement": [
            *BOUNDARY["Statement"],
            {"Effect": "Deny", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::secret/*"},
        ]
    }
    assert uncovered(boundary, [_stmt("s3:PutObject", "arn:aws:s3:::secret/*")])


def test_extra_needs_are_checked():
    assert uncovered(BOUNDARY, [], extra_needs=[("logs:PutLogEvents", "*")])


def test_an_empty_boundary_fails():
    with pytest.raises(AssertionError):
        assert_allowed({"Statement": []}, [_stmt("s3:GetObject", "arn:aws:s3:::b/*")])


def test_a_boundary_single_character_wildcard_does_not_cover_an_inline_star():
    boundary = {
        "Statement": [
            {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::b/tenant-?/*"}
        ]
    }
    assert uncovered(boundary, [_stmt("s3:GetObject", "arn:aws:s3:::b/tenant-*/*")])
    assert not uncovered(boundary, [_stmt("s3:GetObject", "arn:aws:s3:::b/tenant-a/*")])


def test_a_condition_value_outside_the_boundary_fails():
    problems = uncovered(
        BOUNDARY,
        [
            _stmt(
                "kms:Decrypt",
                "arn:aws:kms:eu-west-1:111122223333:key/*",
                {"StringEquals": {"kms:ViaService": "sqs.eu-west-1.amazonaws.com"}},
            )
        ],
    )
    assert problems and "condition" in problems[0]


def test_an_exact_boundary_condition_needs_the_same_exact_value():
    boundary = {
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "kms:Decrypt",
                "Resource": "*",
                "Condition": {"StringEquals": {"kms:ViaService": "s3.us-east-1.amazonaws.com"}},
            }
        ]
    }
    same = {"StringEquals": {"kms:ViaService": "s3.us-east-1.amazonaws.com"}}
    other = {"StringEquals": {"kms:ViaService": "s3.us-west-2.amazonaws.com"}}
    assert not uncovered(boundary, [_stmt("kms:Decrypt", "*", same)])
    assert uncovered(boundary, [_stmt("kms:Decrypt", "*", other)])


def test_not_resource_is_rejected_not_approved():
    statement = {"Effect": "Allow", "Action": "s3:GetObject", "NotResource": "arn:aws:s3:::x/*"}
    problems = uncovered(BOUNDARY, [statement])
    assert problems and "cannot evaluate" in problems[0]

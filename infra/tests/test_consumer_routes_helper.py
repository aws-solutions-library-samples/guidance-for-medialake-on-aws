"""``filter_pattern`` turns a V2 filter ``Pattern`` back into the JSON object."""

from __future__ import annotations

from tests._consumer_routes import filter_pattern


def test_a_plain_string_pattern_is_parsed():
    assert filter_pattern('{"source":["a"]}') == {"source": ["a"]}


def test_a_joined_pattern_puts_each_intrinsic_back_in_place():
    ref = {"Fn::GetAtt": ["Queue", "Arn"]}
    joined = {
        "Fn::Join": ["", ['{"detail":{"queue":["', ref, '"]},"source":["aws.mediaconvert"]}']]
    }
    assert filter_pattern(joined) == {"detail": {"queue": [ref]}, "source": ["aws.mediaconvert"]}


def test_two_intrinsics_stay_distinct():
    a, b = {"Ref": "A"}, {"Ref": "B"}
    joined = {"Fn::Join": ["", ['{"x":["', a, '","', b, '"]}']]}
    assert filter_pattern(joined) == {"x": [a, b]}

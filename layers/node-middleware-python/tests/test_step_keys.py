from __future__ import annotations

from medialake_node_core.step_keys import step_key


def test_a_separator_inside_a_part_cannot_collide():
    assert step_key("k-", ["e|i", "x", ""]) != step_key("k-", ["e", "i|x", ""])
    assert step_key("k-", ["a", 'b"c']) != step_key("k-", ['a", "b', "c"])


def test_same_parts_same_key_and_length_cuts_the_digest():
    assert step_key("k-", ["e", "i", "0"]) == step_key("k-", ["e", "i", "0"])
    assert step_key("k-", ["e", "i", "0"]) != step_key("k-", ["e", "i", "1"])
    assert len(step_key("k-", ["a"], 24)) == len("k-") + 24

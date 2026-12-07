"""The declared-matches-emitted check that node suites run against their real handler."""

from __future__ import annotations

import pytest
from medialake_node_core.output_contract import (
    assert_output_matches_manifest,
    declared_output_paths,
    missing_declared_paths,
    path_is_present,
    undeclared_output_keys,
)


def _manifest(*fields: str, handle: str = "out") -> dict:
    return {
        "connections": {
            "outputs": [
                {
                    "name": handle,
                    "kinds": ["data"],
                    "label": "Out",
                    "description": "d",
                    "output_schema": [{"path": p, "description": "d"} for p in fields],
                },
                {"name": "failure", "kinds": ["error"], "label": "F", "description": "d"},
            ]
        }
    }


class TestPresence:
    def test_a_null_value_is_present(self) -> None:
        # The resolver substitutes a present null; it leaves a MISSING key as a literal.
        assert path_is_present({"a": None}, "a")

    def test_a_missing_key_is_absent(self) -> None:
        assert not path_is_present({"a": 1}, "b")

    def test_nested(self) -> None:
        assert path_is_present({"a": {"b": {"c": 0}}}, "a.b.c")
        assert not path_is_present({"a": {"b": 1}}, "a.b.c")

    def test_a_row_path_reads_the_first_row(self) -> None:
        data = {"segments": [{"payload": {"label": "x"}}]}
        assert path_is_present(data, "segments[].payload.label")
        assert not path_is_present(data, "segments[].timeRange")

    def test_an_empty_list_does_not_satisfy_a_row_path(self) -> None:
        """An empty batch proves nothing about a row's shape."""
        assert not path_is_present({"segments": []}, "segments[].payload")
        assert path_is_present({"segments": []}, "segments")

    def test_a_wildcard_matches_any_author_chosen_key(self) -> None:
        data = {
            "conditions": {
                "proxy": {"representationId": "r"},
                "diar": {"metaVersion": 3},
            }
        }
        assert path_is_present(data, "conditions.*.metaVersion")
        assert path_is_present(data, "conditions.*.representationId")
        assert not path_is_present(data, "conditions.*.contentHash")

    def test_a_wildcard_over_an_empty_object_is_absent(self) -> None:
        assert not path_is_present({"params": {}}, "params.*")


class TestDeclaration:
    def test_error_handles_contribute_nothing(self) -> None:
        assert declared_output_paths(_manifest("a", "b.c")) == ["a", "b.c"]

    def test_a_named_handle_must_exist(self) -> None:
        with pytest.raises(ValueError, match="no output handle"):
            declared_output_paths(_manifest("a"), handle="nope")

    def test_undeclared_is_top_level_only(self) -> None:
        declared = ["a", "b.c"]
        assert undeclared_output_keys({"a": 1, "b": {"c": 1, "zzz": 2}, "d": 3}, declared) == ["d"]

    def test_a_row_declaration_admits_its_root(self) -> None:
        assert undeclared_output_keys({"segments": []}, ["segments[].payload"]) == []

    def test_a_top_level_wildcard_admits_every_key(self) -> None:
        assert undeclared_output_keys({"anything": 1}, ["*"]) == []

    def test_missing_honours_absent_ok(self) -> None:
        assert missing_declared_paths({"a": 1}, ["a", "b"], absent_ok=["b"]) == []


class TestTheAssertionFailsOnEachDefect:
    """Each branch is proved to FAIL — a check that cannot fail is not a check."""

    def test_passes_when_they_agree(self) -> None:
        assert_output_matches_manifest({"a": 1, "b": {"c": None}}, _manifest("a", "b.c"))

    def test_a_declared_path_the_handler_never_returns(self) -> None:
        # update-asset-metadata's `segments_written.count`, verbatim.
        with pytest.raises(
            AssertionError, match=r"declared but not emitted: \['segments_written.count'\]"
        ):
            assert_output_matches_manifest(
                {"segments_written": {"segment_count": 3}},
                _manifest("segments_written.count"),
            )

    def test_a_returned_key_nobody_declared(self) -> None:
        with pytest.raises(AssertionError, match=r"emitted but not declared: \['version'\]"):
            assert_output_matches_manifest({"a": 1, "version": 2}, _manifest("a"))

    def test_an_empty_schema_is_a_failure_not_a_pass(self) -> None:
        with pytest.raises(AssertionError, match="declares no output_schema"):
            assert_output_matches_manifest({"a": 1}, _manifest())

    def test_an_excuse_for_an_undeclared_path_is_refused(self) -> None:
        """A typo in absent_ok would otherwise pass while checking nothing."""
        with pytest.raises(AssertionError, match="absent_ok names paths"):
            assert_output_matches_manifest({"a": 1}, _manifest("a"), absent_ok=["aa"])

    def test_the_label_names_the_shape(self) -> None:
        with pytest.raises(AssertionError, match=r"^\[skip path\] "):
            assert_output_matches_manifest({}, _manifest("a"), label="skip path")

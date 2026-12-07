"""The moment-merge policy has to survive the wire, and reject junk at the edge.

``momentMerge.maxSpanSeconds`` decides how many ROWS a target produces, so a bad
value is caught here where the author can fix it. Two distinct failures matter and
they need different answers:

* a MALFORMED value (``"fast"``, ``true``, a list) is a 400 here — leaving it to
  ``float()`` deeper in the request turns it into a 500 that says nothing;
* a well-formed but out-of-range span is not this layer's business at all — it is
  refused by the publish gate, with a degradation that explains the ceiling.

The route module cannot be imported in tests: ``src/config`` on ``sys.path``
shadows the stdlib ``collections`` package, so the import dies before reaching any
of this. The helper is therefore extracted from the source and executed on its own,
the same technique the seeded-bindings tests use — which keeps the assertions
against the REAL parser rather than a copy that can drift.

"""

from __future__ import annotations

import ast
import math
import pathlib

import pytest

from shared_utilities.exceptions import ValidationError

ROUTES = (
    pathlib.Path(__file__).resolve().parents[3]
    / "src"
    / "config"
    / "api"
    / "routes"
    / "search_profiles.py"
)


#: The route's own domain module, for constants the extracted functions close over.
DOMAIN = ROUTES.parents[2] / "domain" / "search_profile.py"


def _domain_constant(name: str):
    """Read a module constant out of the config domain, rather than restating it.

    A copy of the default here would pass while the real one drifted, which is the exact
    failure this file exists to catch one layer up.
    """
    for stmt in ast.parse(DOMAIN.read_text(encoding="utf-8")).body:
        target = None
        if isinstance(stmt, ast.Assign) and isinstance(stmt.targets[0], ast.Name):
            target = stmt.targets[0].id
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            target = stmt.target.id
        if target == name:
            return ast.literal_eval(stmt.value)
    raise AssertionError(f"{name} not found in {DOMAIN.name}")


def _extract(name: str, **closed_over: object):
    """Compile ONE top-level function out of the route module.

    ``closed_over`` supplies module globals the function references — a constant it reads
    is a ``NameError`` once the function is executed on its own.
    """
    tree = ast.parse(ROUTES.read_text(encoding="utf-8"))
    node = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name),
        None,
    )
    assert node is not None, f"{name} not found in {ROUTES.name}"
    namespace: dict[str, object] = {"ValidationError": ValidationError, **closed_over}
    exec(  # noqa: S102 — one known function from a file in this repo
        compile(ast.Module(body=[node], type_ignores=[]), "<routes>", "exec"), namespace
    )
    return namespace[name]


@pytest.fixture(scope="module")
def parse_merge_float():
    """The shared parser the four numeric ``momentMerge`` settings go through.

    ``math`` is closed over because the parser rejects non-finite values; without it the
    extracted function raises ``NameError`` on the first well-formed number.
    """
    return _extract("_merge_float_from_wire", math=math)


@pytest.fixture(scope="module")
def parse_max_clips():
    """``_max_clips_from_wire``. Needs ``math`` for the same reason the float parser does."""
    return _extract("_max_clips_from_wire", math=math)


@pytest.fixture(scope="module")
def parse_span(parse_merge_float):
    """``_span_from_wire`` DELEGATES, so the helper it calls has to be in scope.

    Injected rather than re-extracted inside the function's namespace by hand: the four
    numeric merge settings share one parser, so a test that stubbed it here would stop
    exercising the code the route actually runs.
    """
    return _extract(
        "_span_from_wire",
        DEFAULT_MAX_MOMENT_SPAN_SECONDS=_domain_constant("DEFAULT_MAX_MOMENT_SPAN_SECONDS"),
        _merge_float_from_wire=parse_merge_float,
    )


@pytest.fixture(scope="module")
def parse_granularity():
    from enum import StrEnum

    class SemanticGranularity(StrEnum):
        SEGMENT = "segment"
        ASSET = "asset"

    return _extract("_granularity_from_wire", SemanticGranularity=SemanticGranularity)


class TestParsingTheAdjacencySettings:
    """The epsilon's zero is LOAD-BEARING, which is what these exist to pin.

    ``adjacencyScoreEpsilon: 0`` means "switch adjacency merging off". Every other numeric
    setting here treats 0 as illegal and lets the publish gate say so, so the natural
    ``float(raw or default)`` idiom is correct for them and silently wrong for this one:
    it would turn an explicit disable into the default and re-enable the feature, on every
    save, with the profile page still showing 0.
    """

    def test_zero_survives_the_parse(self, parse_merge_float):
        assert parse_merge_float(0, "adjacencyScoreEpsilon", 0.05) == 0.0
        assert parse_merge_float("0", "adjacencyScoreEpsilon", 0.05) == 0.0

    def test_absent_means_the_default(self, parse_merge_float):
        assert parse_merge_float(None, "adjacencyScoreEpsilon", 0.05) == 0.05

    def test_a_non_numeric_value_is_a_client_error_naming_its_field(self, parse_merge_float):
        """The field name is interpolated, so a shared parser still reports which of the
        four settings the author mistyped — a generic message would send them looking at
        the wrong one."""
        with pytest.raises(ValidationError) as caught:
            parse_merge_float("soon", "adjacencyGapSeconds", 0.25)
        assert "adjacencyGapSeconds" in str(caught.value)

    def test_a_bool_is_not_a_number(self, parse_merge_float):
        """``isinstance(True, int)`` is True in Python, so a bare numeric check would
        accept ``true`` and parse it as 1.0 — a one-second gap nobody asked for."""
        with pytest.raises(ValidationError):
            parse_merge_float(True, "adjacencyGapSeconds", 0.25)

    def test_an_out_of_range_value_is_left_to_the_publish_gate(self, parse_merge_float):
        """Same split as the span: out of range is a policy decision the gate explains,
        not a type error this layer can describe honestly."""
        assert parse_merge_float(-5, "adjacencyScoreEpsilon", 0.05) == -5.0
        assert parse_merge_float(99, "adjacencyGapSeconds", 0.25) == 99.0


class TestParsingTheSemanticGranularity:
    def test_absent_means_per_segment(self, parse_granularity):
        """Per-segment is the default because the interval is always computed; ``asset``
        is the mode that throws it away."""
        assert parse_granularity(None) == "segment"

    def test_each_known_value_round_trips(self, parse_granularity):
        assert parse_granularity("segment") == "segment"
        assert parse_granularity("asset") == "asset"

    def test_an_unknown_value_is_a_client_error_listing_the_choices(self, parse_granularity):
        """A 400 rather than a silent default, unlike the numeric settings: the two values
        produce visibly different result sets, so accepting a typo would hand back a
        profile that does not do what the author wrote."""
        with pytest.raises(ValidationError) as caught:
            parse_granularity("moment")
        message = str(caught.value)
        assert "segment" in message and "asset" in message

    def test_a_non_string_is_a_client_error(self, parse_granularity):
        with pytest.raises(ValidationError):
            parse_granularity(3)


class TestParsingTheMomentSpan:
    """``momentMerge.maxSpanSeconds`` splits malformed from merely wrong.

    A malformed value is the author's typo and 400s here. A value that is merely a bad
    IDEA (0, or an hour) is not this layer's business: it goes to the publish gate, which
    can explain why — a 400 saying "must be a number" for ``0`` would be a lie, and a
    400 saying "too large" here would duplicate the ceiling in two places that can drift.
    """

    def test_absent_means_the_default_not_zero(self, parse_span):
        """The one that matters. Defaulting a missing span to ``0.0`` leaves merging
        switched ON with a span that can never merge anything, so the operator sees the
        duplicate rows the feature exists to remove and nothing anywhere says why."""
        assert parse_span(None) == 30.0
        assert parse_span(None) > 0, "a default that cannot merge is worse than no merge"

    def test_a_number_is_taken_as_given(self, parse_span):
        assert parse_span(45) == 45.0
        assert parse_span(12.5) == 12.5

    def test_a_numeric_string_is_accepted(self, parse_span):
        """DynamoDB stores it as a string, so a client echoing a GET into a PUT sends
        one — rejecting it would make the API un-round-trippable."""
        assert parse_span("30.0") == 30.0

    @pytest.mark.parametrize("bad", ["soon", "", "1.0.0", [], {}])
    def test_a_non_numeric_span_is_a_client_error(self, parse_span, bad):
        with pytest.raises(ValidationError, match="must be a number"):
            parse_span(bad)

    def test_a_boolean_span_is_a_client_error(self, parse_span):
        """``float(True)`` is 1.0, so ``"maxSpanSeconds": true`` would quietly become a
        one-second span instead of telling the author their payload is wrong."""
        with pytest.raises(ValidationError, match="must be a number"):
            parse_span(True)

    @pytest.mark.parametrize("out_of_range", [0, -5, 3600])
    def test_an_out_of_range_span_is_left_to_the_publish_gate(self, parse_span, out_of_range):
        """Deliberate: the gate names the ceiling and the reason, and it is the single
        place the range is defined."""
        assert parse_span(out_of_range) == float(out_of_range)


class TestTheMergePolicyCrossesTheWire:
    def test_the_wire_field_names_match_in_both_directions(self):
        """The block the GET emits has to be the block the PUT reads, or an operator's
        read/modify/write silently resets the merge policy to its defaults."""
        source = ROUTES.read_text(encoding="utf-8")
        assert '"momentMerge": {' in source, "the GET representation must emit it"
        assert 'body.get("momentMerge")' in source, "the PUT must read it back"

    def test_both_keys_are_emitted(self):
        """`enabled` without `maxSpanSeconds` gives the UI a switch and no threshold."""
        source = ROUTES.read_text(encoding="utf-8")
        assert '"enabled": profile.merge_moments' in source
        assert '"maxSpanSeconds": profile.max_moment_span_seconds' in source

    def test_merging_defaults_to_on_when_the_block_is_absent(self):
        """A payload written before the merge existed must not switch it off — that
        would return three rows for one instant and read as a relevance regression."""
        source = ROUTES.read_text(encoding="utf-8")
        assert 'merge_moments=bool(merge.get("enabled", True))' in source


class TestNonFiniteMergeSettingsAreRefusedAtTheBoundary:
    """A ``NaN`` defeats every range check, so it has to be stopped at the parse.

    The publish gate's checks are all ``<`` or ``>`` comparisons, and BOTH are ``False``
    for ``NaN``. So before this was refused here, a ``NaN`` passed the floor, passed the
    ceiling, and was stored — ``str(nan)`` round-trips through DynamoDB as ``'nan'`` and
    reads back as ``NaN``. From there:

    - ``maxSpanSeconds`` and ``adjacencyGapSeconds`` reach ``int(value * 1000)`` in
      ``_merge_temporally``, which raises ``ValueError: cannot convert float NaN to
      integer`` — every search on that profile 500s indefinitely, from a stored config
      value, with nothing in the error naming the field.
    - ``adjacencyScoreEpsilon`` silently disables adjacency merging, since ``x <= NaN`` is
      ``False``: exactly the "reports itself enabled and joins nothing" failure the gate's
      own message says it prevents.
    - all three are echoed into ``searchPlan.merge``, and bare ``NaN`` is not valid JSON,
      so a strict client cannot parse the response at all.

    This is reachable from an ordinary request body, not only from a hand-built float:
    ``json.loads`` admits ``NaN``, ``Infinity`` and ``-Infinity`` literals by default.
    """

    @pytest.mark.parametrize(
        "field", ["maxSpanSeconds", "adjacencyScoreEpsilon", "adjacencyGapSeconds"]
    )
    def test_nan_is_a_client_error_naming_its_field(self, parse_merge_float, field):
        with pytest.raises(ValidationError) as caught:
            parse_merge_float(float("nan"), field, 1.0)
        assert field in str(caught.value)
        assert "finite" in str(caught.value)

    def test_the_json_literal_form_is_refused_too(self, parse_merge_float):
        """`json.loads('{"a": NaN}')` yields a float, so the literal is a real request."""
        import json

        parsed = json.loads('{"adjacencyGapSeconds": NaN}')["adjacencyGapSeconds"]
        assert math.isnan(parsed), "stdlib json admits the literal; that is the point"
        with pytest.raises(ValidationError):
            parse_merge_float(parsed, "adjacencyGapSeconds", 0.25)

    @pytest.mark.parametrize("raw", [float("inf"), float("-inf"), "inf", "-Infinity", "nan"])
    def test_infinities_and_string_spellings_are_refused(self, parse_merge_float, raw):
        """`float()` accepts these spellings, so a string body reaches the same state.

        Infinity is separately caught by the publish ceiling, but an infinite span is a
        typo rather than a policy decision, so it is refused here where the message is
        immediate.
        """
        with pytest.raises(ValidationError):
            parse_merge_float(raw, "maxSpanSeconds", 30.0)

    def test_ordinary_values_still_parse(self, parse_merge_float):
        """The guard must not disturb the values that matter, including the load-bearing 0."""
        assert parse_merge_float(0, "adjacencyScoreEpsilon", 0.05) == 0.0
        assert parse_merge_float("0.25", "adjacencyGapSeconds", 0.25) == 0.25
        assert parse_merge_float(30, "maxSpanSeconds", 30.0) == 30.0
        assert parse_merge_float(None, "maxSpanSeconds", 30.0) == 30.0


class TestTheClipCapRejectsNonFiniteValues:
    """Regression. ``maxClipsPerAsset`` is parsed as an INT, and that is where it escaped.

    ``float("NaN")`` and ``float("Infinity")`` both succeed, and the parser then reached
    ``int(value)`` — which raises ``ValueError`` for a NaN and ``OverflowError`` for an
    infinity. Neither is caught by the ``except ValueError`` around ``float()`` alone, so a
    client sending either got a 500 while every other malformed value in this parser gets a
    400. The finite check now runs before ``int()``, matching ``_merge_float_from_wire``.
    """

    @pytest.mark.parametrize(
        "raw", [float("nan"), float("inf"), float("-inf"), "nan", "NaN", "inf", "-Infinity"]
    )
    def test_it_is_a_client_error_not_a_server_error(self, parse_max_clips, raw):
        with pytest.raises(ValidationError) as caught:
            parse_max_clips(raw)

        assert "finite" in str(caught.value)

    def test_a_whole_number_still_parses(self, parse_max_clips):
        """The guard must not reject the values the field exists to accept."""
        assert parse_max_clips(3) == 3
        assert parse_max_clips("4") == 4
        assert parse_max_clips(5.0) == 5

    def test_a_fractional_value_is_still_rejected_as_before(self, parse_max_clips):
        """Unchanged behaviour: 7.5 clips is a typo, not something to round."""
        with pytest.raises(ValidationError) as caught:
            parse_max_clips(7.5)

        assert "whole number" in str(caught.value)

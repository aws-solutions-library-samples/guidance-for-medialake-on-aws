"""GET /pipelines — trigger-kind filter normalization.

The control in front of this axis is a multi-select, and a multi-select can put its
selections on the wire two ways: repeated params (`trigger_types=a&trigger_types=b`)
or one comma-joined value (`trigger_types=a,b`). Bound as a plain `str` the route
accepted only the second, and a client using the first lost every value past the one
the request parser happened to hand over — silently, with a 200 and a wrong list.

These cover the normalizer directly rather than through the HTTP layer: it is the
piece that decides, and it is pure.
"""

from __future__ import annotations

import pytest

from pipelines.api.routes.list_pipelines import _clean_trigger_types


class TestCleanTriggerTypes:
    def test_repeated_params_are_all_kept(self):
        assert (
            _clean_trigger_types(["schedule-trigger", "manual-trigger"])
            == "schedule-trigger,manual-trigger"
        )

    def test_one_comma_joined_value_is_split(self):
        # What this repo's own frontend sends.
        assert (
            _clean_trigger_types(["schedule-trigger,manual-trigger"])
            == "schedule-trigger,manual-trigger"
        )

    def test_the_two_shapes_mixed_together(self):
        assert (
            _clean_trigger_types(["schedule-trigger,manual-trigger", "agent-trigger"])
            == "schedule-trigger,manual-trigger,agent-trigger"
        )

    def test_surrounding_whitespace_is_stripped(self):
        assert _clean_trigger_types([" schedule-trigger , manual-trigger "]) == (
            "schedule-trigger,manual-trigger"
        )

    @pytest.mark.parametrize(
        "values",
        [None, [], [""], ["   "], [","], [" , "], ["", None]],
    )
    def test_absent_or_empty_means_no_filter(self, values):
        # NOT an empty string: downstream this becomes `{"terms": {...: []}}`, which
        # matches no documents — so a cleared control has to widen back to "all"
        # rather than hiding every pipeline.
        assert _clean_trigger_types(values) is None

    def test_a_single_kind_still_works(self):
        assert _clean_trigger_types(["manual-trigger"]) == "manual-trigger"

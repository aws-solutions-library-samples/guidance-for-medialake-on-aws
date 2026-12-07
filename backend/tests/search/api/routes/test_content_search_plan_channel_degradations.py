"""Every channel's compile-time degradations reach the plan the caller reads.

Each channel compiles against its own projection's bindings. The plan used to come from the
first compiled channel alone, so a filter the asset projection could evaluate but the segment
projection could not left the segment lane at `match_none`, reported `ok` with zero documents
and NO degradation. Seen live on a test deployment: one entity filter → 35 assets, 0 segments, nothing in
the plan.
"""

from __future__ import annotations

import json

from domain.field_binding import BindingProjection

from tests.search.api.routes.test_content_search_route import (
    TAGS,
    _bindings,
    _post,
    wired,  # noqa: F401 — pytest fixture
)


def _segment_projection_without_tags(_tenant: str, projection: str) -> BindingProjection:
    """The asset projection binds TAGS; the segment projection does not."""
    full = _bindings(projection)
    if projection != "segment":
        return full
    return BindingProjection(
        projection=full.projection,
        revision=full.revision,
        manifest_hash=full.manifest_hash,
        bindings={k: v for k, v in full.bindings.items() if k != TAGS},
    )


def _degradations(resp) -> list[dict]:
    return json.loads(resp["body"])["data"]["searchPlan"]["degradations"]


class TestTheLaneThatCannotEvaluateAFilterSaysSo:
    def test_the_other_channels_degradation_is_reported_with_its_channel_id(self, wired):  # noqa: F811
        store, _gateway = wired
        store.latest_binding_projection.side_effect = _segment_projection_without_tags

        resp = _post({"q": "concert", "filters": {"values": {TAGS: ["live"]}}})
        assert resp["statusCode"] == 200

        missing = [
            d
            for d in _degradations(resp)
            if d["reason"] == "projectionBindingMissing" and d["fieldId"] == TAGS
        ]
        assert missing, "the segment lane compiled match_none and the plan did not say so"
        assert missing[0]["channelId"] == "segments"
        assert missing[0]["feature"] == "filter"

    def test_a_filter_both_projections_evaluate_adds_nothing(self, wired):  # noqa: F811
        resp = _post({"q": "concert", "filters": {"values": {TAGS: ["live"]}}})
        assert resp["statusCode"] == 200
        assert not [d for d in _degradations(resp) if d["fieldId"] == TAGS]

    def test_a_profile_level_report_is_not_repeated_per_channel(self, wired):  # noqa: F811
        """A field the PROFILE does not expose is one fact, said identically by every lane."""
        resp = _post({"q": "concert", "filters": {"values": {"fld-not-a-facet": ["x"]}}})
        assert resp["statusCode"] == 200
        reports = [d for d in _degradations(resp) if d["fieldId"] == "fld-not-a-facet"]
        assert [(d["reason"], d["channelId"]) for d in reports] == [
            ("fieldNotExposedByProfile", None)
        ]

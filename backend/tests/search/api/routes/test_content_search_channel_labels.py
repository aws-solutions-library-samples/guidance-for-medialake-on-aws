"""Plan channels must carry a FRIENDLY label for vector lanes.

"Why these results?" listed ``vector-video-visual-segment-m35`` because the plan only
had the channel id. The route now attaches the route's display name; this pins that
contract and that the lookup is best-effort.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from domain.profile import ChannelKind, SearchChannel
from routes.content_search import _label_plan_channels


def _profile(*channels: SearchChannel):
    by_id = {c.channel_id: c for c in channels}
    return SimpleNamespace(channel=by_id.get)


_VECTOR = SearchChannel(
    channel_id="vector-video-visual-segment-m35",
    projection="asset",
    kind=ChannelKind.VECTOR,
    route_alias="video-visual-segment-m35",
)
_LEXICAL = SearchChannel(channel_id="segment", projection="segment")


def _plan():
    return {
        "channels": [
            {"channelId": "vector-video-visual-segment-m35", "documents": 15},
            {"channelId": "segment", "documents": 3},
        ]
    }


def test_vector_channel_gets_its_route_display_name():
    names = {"video-visual-segment-m35": "Video · Visual · Segment (Marengo 3.5)"}
    with patch("infra.vector_route_gateway.route_names", return_value=names) as lookup:
        plan = _label_plan_channels(_plan(), _profile(_VECTOR, _LEXICAL), "default")

    lookup.assert_called_once_with("default")
    assert plan["channels"][0]["label"] == "Video · Visual · Segment (Marengo 3.5)"
    # Lexical lanes are named client-side from their projection.
    assert "label" not in plan["channels"][1]


def test_no_names_leaves_the_plan_untouched():
    with patch("infra.vector_route_gateway.route_names", return_value={}):
        plan = _label_plan_channels(_plan(), _profile(_VECTOR, _LEXICAL), "default")
    assert all("label" not in entry for entry in plan["channels"])


def test_keyword_only_profile_makes_no_lookup():
    with patch("infra.vector_route_gateway.route_names") as lookup:
        _label_plan_channels(_plan(), _profile(_LEXICAL), "default")
    lookup.assert_not_called()


def test_a_failing_lookup_never_fails_the_search():
    with patch("infra.vector_route_gateway.route_names", side_effect=ImportError("stale layer")):
        plan = _label_plan_channels(_plan(), _profile(_VECTOR, _LEXICAL), "default")
    assert all("label" not in entry for entry in plan["channels"])

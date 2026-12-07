"""``reframe.enabled`` reaches the UI: deploy-config → ``UserInterfaceStack`` →
``AutomatedUIDeployment`` → ``aws-exports.json`` (``features.reframe``), with a
``VITE_REFRAME_ENABLED`` build variable as the local-dev fallback.
"""

import pytest

from tests.unit.test_poster_frame_seconds_setting import _generate


@pytest.mark.parametrize("raw,expected", [("true", True), ("false", False), (" FALSE ", False)])
def test_the_switch_is_written_under_features(raw, expected):
    assert _generate({"REFRAME_ENABLED": raw})["features"] == {"reframe": expected}


def test_an_absent_switch_means_on():
    assert _generate({})["features"] == {"reframe": True}

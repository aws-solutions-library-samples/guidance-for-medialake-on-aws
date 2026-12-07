"""Wave resolution from a placement policy."""

from __future__ import annotations

import pytest

from models.runtime.errors import ErrorCode, PlacementError
from models.runtime.state.placement import RolloutPolicy, RolloutWaveSpec
from models.runtime.state.rollout_waves import resolve_waves

from . import state_builders as b


def _policy(*waves: RolloutWaveSpec):  # noqa: ANN202
    members = [
        b.home_member(),
        b.home_member(location_id="loc-a"),
        b.home_member(location_id="loc-b"),
    ]
    return b.single_home_policy(members=members, rollout=RolloutPolicy(waves=list(waves)))


def _wave(name: str, members, **kw):  # noqa: ANN001, ANN003, ANN202
    return RolloutWaveSpec(name=name, members=members, deadline=kw.pop("deadline", "PT1H"), **kw)


def test_named_waves_then_star_cover_every_member_once() -> None:
    waves = resolve_waves(
        _policy(_wave("canary", ["loc-a"], bake="PT30M"), _wave("rest", "*")), now=b.NOW
    )
    assert [(w.name, w.members, w.state) for w in waves] == [
        ("canary", ["loc-a"], "running"),
        ("rest", ["home", "loc-b"], "pending"),
    ]
    assert waves[0].started_at == b.NOW and waves[1].started_at is None
    assert waves[0].bake == "PT30M"


def test_the_default_single_wave_takes_every_member() -> None:
    (wave,) = resolve_waves(b.single_home_policy(members=[b.home_member()]), now=b.NOW)
    assert wave.members == ["home"] and wave.state == "running"


@pytest.mark.parametrize(
    ("waves", "message"),
    [
        ((_wave("a", ["loc-x"]), _wave("b", "*")), "not a member"),
        ((_wave("a", ["loc-a"]), _wave("b", ["loc-a"]), _wave("c", "*")), "again"),
        ((_wave("a", "*"), _wave("b", ["loc-a"])), "only in the last wave"),
        ((_wave("a", ["loc-a"]),), "in no rollout wave"),
        ((_wave("a", ["home", "loc-a", "loc-b"]), _wave("b", "*")), "has no members"),
        ((_wave("a", ["loc-a"]), _wave("a", "*")), "distinct"),
    ],
)
def test_invalid_waves_are_refused(waves, message) -> None:  # noqa: ANN001
    with pytest.raises(PlacementError) as exc:
        resolve_waves(_policy(*waves), now=b.NOW)
    assert exc.value.code == ErrorCode.PLACEMENT_INVALID
    assert message in exc.value.message

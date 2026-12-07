"""Location status rules: pure domain checks.

The table-backed path (counting Deployments on ``location-index``) is tested in
``test_runtime_table.py``.
"""

from __future__ import annotations

import pytest

from models.runtime.errors import ErrorCode, StateError
from models.runtime.state.entities import Location, SatelliteRef
from models.runtime.state.enums import (
    DeploymentStatus,
    LocationKind,
    LocationStatus,
    SatelliteAttachment,
)
from models.runtime.state.location_rules import (
    DECOMMISSION_STATUSES,
    check_location_status_change,
    deployments_using,
)

from . import state_builders as b


def _code(fn) -> ErrorCode:  # noqa: ANN001
    with pytest.raises(StateError) as exc:
        fn()
    return exc.value.code


def _satellite() -> Location:
    ref = SatelliteRef(tenant_id="PLATFORM", satellite_id="sat-1")
    return Location(
        location_id="loc-eu-central-1-a",
        kind=LocationKind.SATELLITE,
        satellite_ref=ref,
        satellite_attachment=SatelliteAttachment.ATTACHED,
        attached_satellite_ref=ref.ref,
        status=LocationStatus.ENABLED,
    )


def test_home_cannot_be_disabled_while_any_deployment_uses_it() -> None:
    home = b.home()
    for live in (1, 3):
        assert _code(
            lambda live=live: check_location_status_change(
                home, LocationStatus.DISABLED, live_deployments=live
            )
        ) == (ErrorCode.LOCATION_IN_USE)
    check_location_status_change(home, LocationStatus.DISABLED, live_deployments=0)


@pytest.mark.parametrize("to", sorted(DECOMMISSION_STATUSES), ids=str)
@pytest.mark.parametrize("live", [0, 2])
def test_home_can_never_be_decommissioned(to: LocationStatus, live: int) -> None:
    assert _code(lambda: check_location_status_change(b.home(), to, live_deployments=live)) == (
        ErrorCode.LOCATION_PROTECTED
    )


def test_the_decommission_path_is_every_decommission_state() -> None:
    assert {
        LocationStatus.DECOMMISSIONING,
        LocationStatus.CLEANUP_PENDING,
        LocationStatus.CLEANUP_ABANDONED,
        LocationStatus.DECOMMISSIONED,
    } == DECOMMISSION_STATUSES


@pytest.mark.parametrize(
    "to",
    [LocationStatus.ENABLED, LocationStatus.DEGRADED, LocationStatus.PROBING],
    ids=str,
)
def test_home_may_change_to_other_statuses_while_used(to: LocationStatus) -> None:
    check_location_status_change(b.home(), to, live_deployments=5)


def test_satellite_rules_arrive_in_phase_7() -> None:
    sat = _satellite()
    check_location_status_change(sat, LocationStatus.DISABLED, live_deployments=2)
    check_location_status_change(sat, LocationStatus.DECOMMISSIONING, live_deployments=0)


def test_tombstones_do_not_use_a_location() -> None:
    rows = [{"status": s.value} for s in DeploymentStatus]
    # every status but `removed` holds resources there (cleanup_* included)
    assert deployments_using(rows) == len(DeploymentStatus) - 1
    assert deployments_using([{"status": "removed"}]) == 0

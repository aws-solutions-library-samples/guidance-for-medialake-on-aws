"""Registration-contract guardrail.

Greenfield, no backwards compatibility: the retired per-outcome endpoints
(`from-file`, `replace`, `add-location`, `links`) must NOT be offered, and the pinned
per-Location storage-state PATCH MUST be. This scans the route source so a re-introduced
legacy endpoint fails the build.
"""

from pathlib import Path

_ROUTES_DIR = Path(__file__).resolve().parents[4] / "src" / "assets" / "api" / "routes"


def _all_route_source() -> str:
    return "\n".join(
        p.read_text(encoding="utf-8") for p in _ROUTES_DIR.glob("*.py") if p.name != "__init__.py"
    )


def test_per_location_patch_endpoint_is_registered():
    src = _all_route_source()
    assert '@app.patch("/assets/<asset_id>/locations/<location_id>")' in src, (
        "The pinned per-Location storage-state PATCH endpoint must be registered."
    )


def test_retired_per_outcome_endpoints_are_absent():
    src = _all_route_source()
    # Route-registration decorators for the retired per-outcome endpoints must not exist.
    forbidden = [
        '"/assets/<asset_id>/from-file"',
        '"/assets/<asset_id>/replace"',
        '"/assets/<asset_id>/add-location"',
        '"/assets/<asset_id>/links"',
        "/from-file",
        "/add-location",
    ]
    offenders = [f for f in forbidden if f in src]
    assert not offenders, f"Retired per-outcome endpoints must be absent, found: {offenders}"


def test_no_asset_level_storage_state_endpoint():
    """Storage-state changes go ONLY through the per-Location PATCH, never an asset-level one."""
    src = _all_route_source()
    assert '@app.patch("/assets/<asset_id>/storage")' not in src
    assert '@app.post("/assets/<asset_id>/storage-class")' not in src

"""Count limits as deployment configuration.

Every count limit the segments plan introduced is a deployment setting rather than a
code constant, so an operator can size it per environment without a release. Each
travels the route ``poster_frame_seconds`` takes:

    DeploymentSection field (bounded, merged_models.py)
      → DEPLOYMENT_DEFAULTS (defaults.py) → environments/<env>/config.json
      → app.py → the owning stack's props → the Lambda environment variable
      the code reads once at cold start.

``DeploymentLimits`` is the one carrier between ``app.py`` and the stacks: each stack
takes it whole and spreads the ``*_env()`` map for the Lambdas that enforce its limits,
so a setting cannot reach one consumer of a limit and miss another.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import Any

#: Name → (default, lower bound, upper bound). The single source for the model's field
#: bounds, the defaults table and this module's own defaults.
LIMIT_BOUNDS: dict[str, tuple[int, int, int]] = {
    # Reviews: subjects one review may carry (create + pick-from-lane, and the UI).
    "max_review_subjects": (500, 1, 5000),
    # Pipelines: subjects one run group may launch on.
    "max_run_group_subjects": (500, 1, 5000),
    # Pipelines: rows one trigger may fan out to (ceiling on a trigger's own cap).
    "max_segment_row_fanout": (500, 1, 5000),
    # Assets: refs per POST /assets/resolve.
    "max_resolve_refs": (100, 1, 500),
    # Assets: overlapping rows returned per lane per ref by POST /assets/resolve.
    "max_resolve_rows_per_lane": (500, 1, 5000),
    # Assets: lanes overlaid per ref by POST /assets/resolve.
    "max_resolve_lanes_per_ref": (25, 1, 200),
    # Comments: comments on one subject (an asset or one segment of it).
    "max_comments_per_subject": (1000, 1, 10000),
    # Comments: comments across all subjects of one asset.
    "max_comments_per_asset": (10000, 1, 100000),
    # Assets: seconds a lane write may stay `applying` before it counts as dead. It reads as
    # failed, and the lane maintenance worker rolls it back so a re-run can write again.
    # The default is above the longest lane-writing Lambda timeout (the API's, and the
    # maintenance worker's 15-minute resume).
    "lane_applying_stale_seconds": (1800, 120, 86400),
}


def _default(name: str) -> int:
    return LIMIT_BOUNDS[name][0]


@dataclass(frozen=True)
class DeploymentLimits:
    """The resolved limits of one deployment, handed to every stack that enforces one."""

    max_review_subjects: int = _default("max_review_subjects")
    max_run_group_subjects: int = _default("max_run_group_subjects")
    max_segment_row_fanout: int = _default("max_segment_row_fanout")
    max_resolve_refs: int = _default("max_resolve_refs")
    max_resolve_rows_per_lane: int = _default("max_resolve_rows_per_lane")
    max_resolve_lanes_per_ref: int = _default("max_resolve_lanes_per_ref")
    max_comments_per_subject: int = _default("max_comments_per_subject")
    max_comments_per_asset: int = _default("max_comments_per_asset")
    lane_applying_stale_seconds: int = _default("lane_applying_stale_seconds")

    def __post_init__(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            _, lo, hi = LIMIT_BOUNDS[f.name]
            if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
                raise ValueError(f"{f.name} must be an integer in [{lo}, {hi}], got {value!r}")

    @classmethod
    def from_deployment(cls, deployment: Any) -> DeploymentLimits:
        """Read the limits off a validated ``DeploymentSection``."""
        return cls(**{f.name: getattr(deployment, f.name) for f in fields(cls)})

    def _env(self, *names: str) -> dict[str, str]:
        return {name.upper(): str(getattr(self, name)) for name in names}

    def assets_env(self) -> dict[str, str]:
        """The Assets API: the resolver caps, and the comment engine it hosts."""
        return self._env(
            "max_resolve_refs",
            "max_resolve_rows_per_lane",
            "max_resolve_lanes_per_ref",
            "max_comments_per_subject",
            "max_comments_per_asset",
        )

    def lane_maintenance_env(self) -> dict[str, str]:
        """The Assets API (which shows a dead write as failed) and the lane maintenance
        worker (which rolls it back): the stale-write limit."""
        return self._env("lane_applying_stale_seconds")

    def pipelines_api_env(self) -> dict[str, str]:
        """The Pipelines API: the run-group cap."""
        return self._env("max_run_group_subjects")

    def pipelines_deploy_env(self) -> dict[str, str]:
        """The deploy worker, which forwards the fan-out cap into each trigger worker."""
        return self._env("max_segment_row_fanout")

    def reviews_env(self) -> dict[str, str]:
        """Every Reviews Lambda: the model validates the cap wherever a review is parsed."""
        return self._env("max_review_subjects")

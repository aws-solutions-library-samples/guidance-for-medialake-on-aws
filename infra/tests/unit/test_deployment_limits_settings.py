"""Count limits as deployment configuration.

Each limit travels the route ``poster_frame_seconds`` takes: a bounded ``DeploymentSection``
field with its default in ``DEPLOYMENT_DEFAULTS`` → ``DeploymentLimits`` in ``app.py`` → the
owning stack → the environment variable of every Lambda that enforces it. Pinned here:

* the model's defaults and bounds (one table, ``LIMIT_BOUNDS``, feeds all three layers);
* the carrier refuses an out-of-range value;
* the code's own fallback for each variable equals the deployment default, so an
  un-configured local run enforces the same limit a deployment does;
* a non-default value reaches the Lambdas that enforce it — every one of them, for the
  reviews cap that is validated wherever a review is parsed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from pydantic import ValidationError

from config.defaults import DEPLOYMENT_DEFAULTS
from config.limits import LIMIT_BOUNDS, DeploymentLimits
from config.models.merged_models import DeploymentSection

_REPO = Path(__file__).resolve().parents[3]

# ------------------------------------------------------------------------------ the model


def _deployment(**overrides):
    return DeploymentSection(resource_prefix="ml", environment="dev", **overrides)


@pytest.mark.parametrize("name", sorted(LIMIT_BOUNDS))
def test_each_limit_defaults_from_the_one_table(name):
    default, _lo, _hi = LIMIT_BOUNDS[name]
    assert DEPLOYMENT_DEFAULTS[name] == default
    assert getattr(_deployment(), name) == default
    assert getattr(DeploymentLimits(), name) == default


@pytest.mark.parametrize("name", sorted(LIMIT_BOUNDS))
def test_each_limit_accepts_its_bounds_and_refuses_past_them(name):
    _default, lo, hi = LIMIT_BOUNDS[name]
    assert getattr(_deployment(**{name: lo}), name) == lo
    assert getattr(_deployment(**{name: hi}), name) == hi
    for bad in (lo - 1, hi + 1):
        with pytest.raises(ValidationError):
            _deployment(**{name: bad})


def test_the_plan_table_values():
    """The defaults and bounds the design's limits table states."""
    assert LIMIT_BOUNDS == {
        "max_review_subjects": (500, 1, 5000),
        "max_run_group_subjects": (500, 1, 5000),
        "max_segment_row_fanout": (500, 1, 5000),
        "max_resolve_refs": (100, 1, 500),
        "max_resolve_rows_per_lane": (500, 1, 5000),
        "max_resolve_lanes_per_ref": (25, 1, 200),
        "max_comments_per_subject": (1000, 1, 10000),
        "max_comments_per_asset": (10000, 1, 100000),
        "lane_applying_stale_seconds": (1800, 120, 86400),
    }


# ---------------------------------------------------------------------------- the carrier


def test_the_carrier_reads_a_deployment_section():
    limits = DeploymentLimits.from_deployment(
        _deployment(max_review_subjects=1200, max_resolve_refs=50)
    )
    assert limits.max_review_subjects == 1200
    assert limits.max_resolve_refs == 50
    assert limits.max_comments_per_asset == 10000


@pytest.mark.parametrize("bad", [0, 5001, True, "500"])
def test_the_carrier_refuses_an_unusable_value(bad):
    with pytest.raises(ValueError):
        DeploymentLimits(max_review_subjects=bad)


def test_each_limit_reaches_exactly_one_service_map():
    limits = DeploymentLimits()
    maps = [
        limits.assets_env(),
        limits.pipelines_api_env(),
        limits.pipelines_deploy_env(),
        limits.reviews_env(),
        limits.lane_maintenance_env(),
    ]
    names = [key for env in maps for key in env]
    assert sorted(names) == sorted(name.upper() for name in LIMIT_BOUNDS)


# ------------------------------------------------------------ code fallbacks == defaults

#: Where each variable is read, with the expression that provides its fallback.
_READERS = {
    "MAX_REVIEW_SUBJECTS": "backend/src/reviews/domain/models.py",
    "MAX_RUN_GROUP_SUBJECTS": "backend/src/pipelines/api/routes/run_groups.py",
    "MAX_SEGMENT_ROW_FANOUT": "backend/src/pipelines/workers/trigger/handler.py",
    "MAX_RESOLVE_REFS": "backend/src/assets/api/routes/resolve_batch.py",
    "MAX_RESOLVE_ROWS_PER_LANE": "backend/src/assets/api/routes/resolve_batch.py",
    "MAX_RESOLVE_LANES_PER_REF": "backend/src/assets/api/routes/resolve_batch.py",
    "MAX_COMMENTS_PER_SUBJECT": "layers/shared-utilities/python/shared_utilities/comments/models.py",
    "MAX_COMMENTS_PER_ASSET": "layers/shared-utilities/python/shared_utilities/comments/models.py",
    "LANE_APPLYING_STALE_SECONDS": "backend/src/assets/infra/lane_repository.py",
}

_CONSTANTS = {
    "DEFAULT_MAX_ROWS_PER_LANE": "backend/src/assets/domain/ref_resolution.py",
    "DEFAULT_MAX_LANES_PER_REF": "backend/src/assets/domain/ref_resolution.py",
    "DEFAULT_APPLYING_STALE_SECONDS": "backend/src/assets/infra/lane_repository.py",
}


def _fallback(var: str, source: str) -> int:
    match = re.search(
        rf'os\.environ\.get\(\s*"{var}"\s*,\s*(?:"(\d+)"|str\((\w+)\))\s*\)', source, re.S
    )
    assert match, f"{var} is not read with a literal or constant fallback"
    if match.group(1):
        return int(match.group(1))
    constant = match.group(2)
    text = (_REPO / _CONSTANTS[constant]).read_text()
    return int(re.search(rf"^{constant}\s*=\s*(\d+)", text, re.M).group(1))


@pytest.mark.parametrize("var", sorted(_READERS))
def test_the_code_fallback_equals_the_deployment_default(var):
    source = (_REPO / _READERS[var]).read_text()
    assert _fallback(var, source) == LIMIT_BOUNDS[var.lower()][0]


# --------------------------------------------------------------------- reaching the Lambdas

_ENV = Environment(account="123456789012", region="us-east-1")

#: Non-default, in bounds, and distinct from each other so a crossed wire shows.
_TUNED = DeploymentLimits(
    max_review_subjects=1201,
    max_run_group_subjects=1202,
    max_segment_row_fanout=1203,
    max_resolve_refs=204,
    max_resolve_rows_per_lane=1205,
    max_resolve_lanes_per_ref=106,
    max_comments_per_subject=1207,
    max_comments_per_asset=11208,
    lane_applying_stale_seconds=1809,
)


def _function_envs(template: Template) -> dict[str, dict]:
    return {
        logical: (props.get("Properties", {}).get("Environment") or {}).get("Variables", {})
        for logical, props in template.find_resources("AWS::Lambda::Function").items()
    }


def _with_core(app: App, prefix: str = "mlake", environment: str = "dev") -> None:
    from stacks.core_stack import CoreStack, CoreStackProps

    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(environment=environment, resource_prefix=prefix),
        env=_ENV,
    )


@pytest.fixture(scope="module")
def assets_envs():
    from stacks.asset_service_stack import AssetServiceStack, AssetServiceStackProps

    app = App()
    _with_core(app)
    stack = AssetServiceStack(
        app,
        "Asset-dev",
        props=AssetServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            limits=_TUNED,
        ),
        env=_ENV,
    )
    return _function_envs(Template.from_stack(stack))


@pytest.fixture(scope="module")
def pipelines_envs():
    from stacks.pipelines_service_stack import PipelinesServiceStack, PipelinesServiceStackProps

    app = App()
    _with_core(app)
    stack = PipelinesServiceStack(
        app,
        "Pipelines-dev",
        props=PipelinesServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            limits=_TUNED,
        ),
        env=_ENV,
    )
    return _function_envs(Template.from_stack(stack))


@pytest.fixture(scope="module")
def reviews_envs():
    from stacks.review_service_stack import ReviewServiceStack, ReviewServiceStackProps

    app = App()
    stack = ReviewServiceStack(
        app,
        "Review-dev",
        props=ReviewServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
            limits=_TUNED,
        ),
        env=_ENV,
    )
    return _function_envs(Template.from_stack(stack))


def _carriers(envs: dict[str, dict], var: str) -> dict[str, str]:
    return {logical: env[var] for logical, env in envs.items() if var in env}


def test_the_assets_api_carries_the_resolver_and_comment_caps(assets_envs):
    expected = _TUNED.assets_env()
    carriers = {var: _carriers(assets_envs, var) for var in expected}
    for var, value in expected.items():
        assert carriers[var], f"no Lambda carries {var}"
        assert set(carriers[var].values()) == {value}, var
    # All five ride the same function: the Assets API.
    assert len({tuple(sorted(c)) for c in carriers.values()}) == 1
    assert "AssetsApiFn" in next(iter(carriers["MAX_RESOLVE_REFS"]))


def test_the_assets_api_and_the_lane_worker_carry_the_stale_write_limit(assets_envs):
    carriers = _carriers(assets_envs, "LANE_APPLYING_STALE_SECONDS")
    assert set(carriers.values()) == {"1809"}
    assert any("AssetsApiFn" in logical for logical in carriers)
    assert any("LaneMaintenanceFn" in logical for logical in carriers)


def test_the_pipelines_api_carries_the_run_group_cap(pipelines_envs):
    carriers = _carriers(pipelines_envs, "MAX_RUN_GROUP_SUBJECTS")
    assert set(carriers.values()) == {"1202"}
    assert any("PipelinesApi" in logical for logical in carriers)


def test_the_deploy_worker_carries_the_fan_out_cap_it_forwards(pipelines_envs):
    carriers = _carriers(pipelines_envs, "MAX_SEGMENT_ROW_FANOUT")
    assert set(carriers.values()) == {"1203"}
    assert any("DeployPipelineWorker" in logical for logical in carriers)


def test_every_reviews_lambda_carries_the_subject_cap(reviews_envs):
    review_fns = {
        logical: env for logical, env in reviews_envs.items() if "REVIEWS_TABLE_NAME" in env
    }
    assert len(review_fns) >= 4
    assert {env.get("MAX_REVIEW_SUBJECTS") for env in review_fns.values()} == {"1201"}


def test_no_limit_leaks_into_another_service(assets_envs, pipelines_envs, reviews_envs):
    rendered = {
        "assets": json.dumps(assets_envs),
        "pipelines": json.dumps(pipelines_envs),
        "reviews": json.dumps(reviews_envs),
    }
    assert "MAX_REVIEW_SUBJECTS" not in rendered["assets"] + rendered["pipelines"]
    assert "MAX_RESOLVE_REFS" not in rendered["pipelines"] + rendered["reviews"]
    assert "MAX_RUN_GROUP_SUBJECTS" not in rendered["assets"] + rendered["reviews"]


# ----------------------------------------------------------- the review picker's ceiling


@pytest.mark.parametrize("raw,expected", [("500", 500), (" 1200 ", 1200), ("1", 1), ("5000", 5000)])
def test_the_review_cap_is_written_under_ui_for_the_picker(raw, expected):
    from tests.unit.test_poster_frame_seconds_setting import _generate

    assert _generate({"MAX_REVIEW_SUBJECTS": raw})["ui"]["maxReviewSubjects"] == expected


@pytest.mark.parametrize("raw", ["", "0", "5001", "abc", "2.5"])
def test_an_unusable_review_cap_is_left_out(raw):
    from tests.unit.test_poster_frame_seconds_setting import _generate

    assert "maxReviewSubjects" not in _generate({"MAX_REVIEW_SUBJECTS": raw}).get("ui", {})


def test_the_ui_stack_passes_the_review_cap_to_the_aws_exports_lambda(tmp_path):
    from stacks.user_interface_stack import UserInterfaceStack, UserInterfaceStackProps

    (tmp_path / "index.html").write_text("<html></html>")
    (tmp_path / "package.json").write_text("{}")
    stack = UserInterfaceStack(
        App(),
        "TestUIReviewCap",
        props=UserInterfaceStackProps(
            environment="dev",
            resource_prefix="medialake",
            ui_source_path=str(tmp_path),
            max_review_subjects=1201,
        ),
        env=_ENV,
    )
    rendered = json.dumps(Template.from_stack(stack).to_json())
    assert '"MAX_REVIEW_SUBJECTS": "1201"' in rendered
    assert "VITE_MAX_REVIEW_SUBJECTS" in rendered

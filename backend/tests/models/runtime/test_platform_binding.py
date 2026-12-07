"""The singleton platform binding."""

from __future__ import annotations

import pytest

from models.runtime.errors import ErrorCode, PlacementError
from models.runtime.state.enums import PlacementStrategy, PreviewOperation, PreviewStatus
from models.runtime.state.identity import hf_source_key, package_source_key
from models.runtime.state.platform_binding import PLATFORM_BINDINGS, validate_platform_binding
from models.runtime.state.preview import PreviewRequest, evaluate_preview

from . import state_builders as b

QWEN = package_source_key("qwen25-05b-search-intent")
LAMBDA_KEY = "lambda-runtime-v1#arm64"


def _member(**update: object):
    return b.home_member(driver="lambda-container", image_key=LAMBDA_KEY, **update)


def _check(source_key: str, *members, binding: str | None = "search-intent-router", **policy):
    validate_platform_binding(
        binding, source_key, b.single_home_policy(members=list(members), **policy), list(members)
    )


def test_the_router_package_on_its_one_placement_passes() -> None:
    _check(QWEN, _member())


def test_no_binding_is_not_checked() -> None:
    _check(hf_source_key("acme/model"), b.home_member(), binding=None)


def test_the_binding_names_one_source_one_location_one_driver() -> None:
    rule = PLATFORM_BINDINGS["search-intent-router"]
    assert (rule.source_key, rule.location_id, rule.driver) == (
        "package:qwen25-05b-search-intent#default",
        "home",
        "lambda-container",
    )


@pytest.mark.parametrize(
    ("source_key", "why"),
    [
        (hf_source_key("Qwen/Qwen2.5-0.5B"), "a Hub or admin import"),
        (package_source_key("qwen25-05b-search-intent", "fp16"), "another variant"),
        (package_source_key("moss-transcribe-diarize-0-9b"), "another package"),
    ],
)
def test_any_other_source_is_refused(source_key: str, why: str) -> None:
    with pytest.raises(PlacementError) as exc:
        _check(source_key, _member())
    assert exc.value.code is ErrorCode.PLATFORM_BINDING_REFUSED, why


def test_an_unknown_binding_is_refused() -> None:
    with pytest.raises(PlacementError) as exc:
        _check(QWEN, _member(), binding="search-ranker")
    assert exc.value.code is ErrorCode.PLATFORM_BINDING_REFUSED


@pytest.mark.parametrize(
    "members",
    [
        [b.home_member()],  # sagemaker-async
        [_member(location_id="sat-eu")],
        [_member(), _member(profile="other")],
    ],
)
def test_any_other_placement_is_refused(members) -> None:
    with pytest.raises(PlacementError) as exc:
        _check(QWEN, *members)
    assert exc.value.code is ErrorCode.PLATFORM_BINDING_REFUSED


def test_another_strategy_is_refused() -> None:
    with pytest.raises(PlacementError) as exc:
        _check(QWEN, _member(), strategy=PlacementStrategy.ACTIVE_PASSIVE)
    assert exc.value.code is ErrorCode.PLATFORM_BINDING_REFUSED


def test_a_preview_records_the_binding_refusal_before_the_placement_rules() -> None:
    # sagemaker-async at home is otherwise placeable, so only the binding refuses it.
    preview = evaluate_preview(
        PreviewRequest(PreviewOperation.INSTALL, source_key=QWEN, placement=b.single_home_policy()),
        now=b.NOW,
        locations={"home": b.home()},
        platform_binding="search-intent-router",
    )
    assert preview.status == PreviewStatus.REFUSED
    assert preview.refusal_code == ErrorCode.PLATFORM_BINDING_REFUSED.value

"""The MediaConvert deploy-config block: concurrent Inference feeds, quota-bounded."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from config.models.merged_models import MergedConfig
from config.models.yaml_models import MediaConvertConfig, ReframeConfig


def test_default_is_the_account_quota_floor() -> None:
    """A fresh account has an 'Active feeds per account' quota of 2, and MediaConvert refuses
    a queue asking for more — the DataPlane stack would fail to create. The default must
    deploy anywhere."""
    assert MediaConvertConfig().max_concurrent_feeds == 2
    assert MergedConfig.model_fields["mediaconvert"].default_factory().max_concurrent_feeds == 2


def test_an_environment_raises_it_with_its_quota() -> None:
    assert MediaConvertConfig(max_concurrent_feeds=10).max_concurrent_feeds == 10


@pytest.mark.parametrize("value", [0, -1, 101])
def test_out_of_range_is_refused(value: int) -> None:
    with pytest.raises(ValidationError):
        MediaConvertConfig(max_concurrent_feeds=value)


def test_unknown_keys_are_refused() -> None:
    with pytest.raises(ValidationError):
        MediaConvertConfig(queue_name="x")  # type: ignore[call-arg]


def test_reframe_is_on_by_default() -> None:
    assert ReframeConfig().enabled is True
    assert MergedConfig.model_fields["reframe"].default_factory().enabled is True


def test_reframe_refuses_unknown_keys() -> None:
    with pytest.raises(ValidationError):
        ReframeConfig(queue="Default")  # type: ignore[call-arg]

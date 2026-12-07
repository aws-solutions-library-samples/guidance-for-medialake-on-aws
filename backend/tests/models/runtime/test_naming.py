"""Deterministic physical names."""

from __future__ import annotations

import re

import pytest

from models.runtime.drivers.base import (
    LAMBDA_NAME_MAX,
    SAGEMAKER_NAME_MAX,
    endpoint_base_name,
    platform_binding_name,
)
from models.runtime.errors import ErrorCode, NamingError

_IDS = {
    "installation_id": "01JABCDEFGHJKMNPQRSTVWXYZ0",
    "source_key": "package:moss-transcribe-diarize-0-9b#default",
    "deployment_id": "01JDEPLOY00000000000000000",
}
_ALLOWED = re.compile(r"^[a-zA-Z0-9-]+$")


def _name(**kw) -> str:
    args = {"resource_prefix": "ml", "environment": "dev", "display_slug": "moss", **_IDS}
    args.update(kw)
    return endpoint_base_name(**args)


def test_shape_and_determinism() -> None:
    name = _name(display_slug="moss-transcribe-diarize")
    assert re.fullmatch(r"ml-dev-model-moss-transcribe-diariz-[0-9a-f]{10}", name)
    assert name == _name(display_slug="moss-transcribe-diarize")


def test_each_id_changes_the_digest() -> None:
    base = _name()
    for key in _IDS:
        assert _name(**{key: _IDS[key] + "x"}) != base


def test_the_triple_encoding_is_unambiguous() -> None:
    a = _name(installation_id="a", source_key="bc", deployment_id="d")
    b = _name(installation_id="ab", source_key="c", deployment_id="d")
    assert a != b


def test_hub_repo_slug_with_odd_characters_is_sanitized() -> None:
    name = _name(display_slug="black-forest-labs/FLUX.1-schnell@main ünïcödé ✓")
    assert _ALLOWED.match(name) and len(name) <= SAGEMAKER_NAME_MAX
    assert name.startswith("ml-dev-model-black-forest-labs-flux-")


@pytest.mark.parametrize("limit", [SAGEMAKER_NAME_MAX, LAMBDA_NAME_MAX])
def test_longest_prefix_truncates_the_slug_first(limit) -> None:
    prefix = "medialake-prefix"
    env = "environment-name"
    name = _name(
        resource_prefix=prefix,
        environment=env,
        display_slug="a-very-long-display-slug-indeed",
        content_hash="abcdef12",
        max_length=limit,
    )
    assert len(name) <= limit and _ALLOWED.match(name)
    assert name.startswith(f"{prefix}-{env}-model-") and name.endswith("-abcdef12")


def test_slug_is_dropped_before_the_prefix_or_digest_is_cut() -> None:
    name = _name(resource_prefix="p" * 25, environment="e" * 20, max_length=63)
    assert name == f"{'p' * 25}-{'e' * 20}-model-{name[-10:]}"
    assert len(name) == 63


def test_too_long_even_without_a_slug_is_refused() -> None:
    with pytest.raises(NamingError) as exc:
        _name(resource_prefix="p" * 40, environment="e" * 20)
    assert exc.value.code is ErrorCode.NAME_TOO_LONG


@pytest.mark.parametrize(
    "bad", [{"resource_prefix": "ml_x"}, {"environment": ""}, {"content_hash": "ABC"}]
)
def test_invalid_parts_are_refused(bad) -> None:
    with pytest.raises(NamingError) as exc:
        _name(**bad)
    assert exc.value.code is ErrorCode.NAME_INVALID


def test_platform_binding_name() -> None:
    assert (
        platform_binding_name(
            resource_prefix="ml", environment="dev", binding="search-intent-router"
        )
        == "ml-dev-model-search-intent-router"
    )

"""Property-based tests for promotion guard.

Source env not in target's promotion_source → ENV_002.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.environment import (
    EnvironmentConfig,
    EnvironmentError,
    EnvironmentManager,
)

env_slug_strategy = st.sampled_from(["development", "staging", "production"])


class TestPromotionGuard:
    """Promotion Guard."""

    @settings(max_examples=100, deadline=None)
    @given(
        source=env_slug_strategy,
        target=env_slug_strategy,
    )
    def test_invalid_promotion_raises_env_002(self, source, target):
        """

        If source env is not in target's promotion_source, raise ENV_002.
        """
        manager = EnvironmentManager()
        target_env = manager.get_environment(target)

        if source not in target_env.promotion_source:
            with pytest.raises(EnvironmentError) as exc_info:
                manager.validate_promotion(source, target)
            assert exc_info.value.code == "ENV_002"
        else:
            # Should not raise
            manager.validate_promotion(source, target)

    @settings(max_examples=100, deadline=None)
    @given(
        custom_source=st.from_regex(r"env-[a-z]{3,6}", fullmatch=True),
        custom_target=st.from_regex(r"env-[a-z]{3,6}", fullmatch=True),
    )
    def test_custom_env_without_promotion_source_raises_env_002(self, custom_source, custom_target):
        """

        Custom environments with empty promotion_source reject all promotions.
        """
        if custom_source == custom_target:
            return  # Skip same-env promotion

        manager = EnvironmentManager()
        manager.add_environment(
            EnvironmentConfig(
                slug=custom_source,
                name=custom_source,
                promotion_source=[],
            )
        )
        manager.add_environment(
            EnvironmentConfig(
                slug=custom_target,
                name=custom_target,
                promotion_source=[],
            )
        )

        with pytest.raises(EnvironmentError) as exc_info:
            manager.validate_promotion(custom_source, custom_target)
        assert exc_info.value.code == "ENV_002"

    @settings(max_examples=100, deadline=None)
    @given(
        source=st.from_regex(r"env-[a-z]{3,6}", fullmatch=True),
        target=st.from_regex(r"env-[a-z]{3,6}", fullmatch=True),
    )
    def test_valid_promotion_when_source_in_promotion_source(self, source, target):
        """

        Promotion succeeds when source is in target's promotion_source.
        """
        if source == target:
            return

        manager = EnvironmentManager()
        manager.add_environment(
            EnvironmentConfig(
                slug=source,
                name=source,
                promotion_source=[],
            )
        )
        manager.add_environment(
            EnvironmentConfig(
                slug=target,
                name=target,
                promotion_source=[source],
            )
        )

        # Should not raise
        manager.validate_promotion(source, target)

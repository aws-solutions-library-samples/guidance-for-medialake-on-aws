"""Property-based tests for DataPlaneStack FGAC configuration.

**FGAC patterns include dynamic index wildcards**
For any environment in {dev, staging, prod}, the OpenSearch FGAC ``search``
category SHALL include index patterns ``*-keyword-*`` and ``*-vector-*`` with
``create_index``, ``write``, and ``read`` actions, in addition to the existing
static patterns.

"""

from functools import lru_cache

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from hypothesis import given, settings
from hypothesis import strategies as st

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.data_plane_stack import DataPlaneStack, DataPlaneStackProps


@lru_cache(maxsize=4)
def _create_data_plane_template(
    environment: str,
    resource_prefix: str = "mlake",
) -> Template:
    """Create a DataPlaneStack template (cached per unique config)."""
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    core = CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    stack = DataPlaneStack(
        app,
        f"DataPlane-{environment}",
        props=DataPlaneStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            core=core,
        ),
        env=env,
    )
    return Template.from_stack(stack)


def _find_search_category(template: Template) -> dict | None:
    """Extract the 'search' FGAC category from the provisioner custom resource properties."""
    template_json = template.to_json()
    resources = template_json.get("Resources", {})

    for _rid, res in resources.items():
        if res.get("Type") != "AWS::CloudFormation::CustomResource":
            continue
        props = res.get("Properties", {})
        categories = props.get("categories", [])
        for cat in categories:
            if cat.get("name") == "search":
                return cat
    return None


class TestFGACDynamicIndexPatterns:
    """FGAC patterns include dynamic index wildcards."""

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_search_category_includes_keyword_wildcard(self, environment: str):
        """For any environment, the search FGAC category includes *-keyword-* pattern."""
        template = _create_data_plane_template(environment)

        search_cat = _find_search_category(template)
        assert search_cat is not None, (
            f"No 'search' FGAC category found in provisioner CR for env={environment}"
        )
        assert "*-keyword-*" in search_cat["index_patterns"], (
            f"'*-keyword-*' not in search category index_patterns for env={environment}: "
            f"{search_cat['index_patterns']}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_search_category_includes_vector_wildcard(self, environment: str):
        """For any environment, the search FGAC category includes *-vector-* pattern."""
        template = _create_data_plane_template(environment)

        search_cat = _find_search_category(template)
        assert search_cat is not None, (
            f"No 'search' FGAC category found in provisioner CR for env={environment}"
        )
        assert "*-vector-*" in search_cat["index_patterns"], (
            f"'*-vector-*' not in search category index_patterns for env={environment}: "
            f"{search_cat['index_patterns']}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_search_category_has_write_actions(self, environment: str):
        """For any environment, the search FGAC category includes create_index, write, and read actions."""
        template = _create_data_plane_template(environment)

        search_cat = _find_search_category(template)
        assert search_cat is not None, (
            f"No 'search' FGAC category found in provisioner CR for env={environment}"
        )
        required_actions = {"create_index", "write", "read"}
        actual_actions = set(search_cat["allowed_actions"])
        assert required_actions.issubset(actual_actions), (
            f"Search category missing required actions for env={environment}. "
            f"Required: {required_actions}, Got: {actual_actions}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_search_category_retains_static_patterns(self, environment: str):
        """For any environment, the search FGAC category retains existing static patterns."""
        template = _create_data_plane_template(environment)

        search_cat = _find_search_category(template)
        assert search_cat is not None, (
            f"No 'search' FGAC category found in provisioner CR for env={environment}"
        )
        static_patterns = {"assets-*", "entities-*", "search-*"}
        actual_patterns = set(search_cat["index_patterns"])
        assert static_patterns.issubset(actual_patterns), (
            f"Search category missing static patterns for env={environment}. "
            f"Required: {static_patterns}, Got: {actual_patterns}"
        )


class TestCostWarmWindowIsValidatedAtSynth:
    """A warm window that cannot exist must fail the BUILD, not the deploy.

    ``cost_warm_hot_days`` and ``cost_warm_total_days`` both come from config. A
    total at or below the hot window produces an ISM policy whose warm state has
    no window to exist in — it would either be rejected at registration or delete
    the warm projection sooner than intended.

    The guard lives in ``cost_ism_policy_body`` (the one place that consumes both
    values, so every caller is covered rather than just this stack). These tests
    pin that it actually reaches synth through DataPlaneStack, since a validator
    nothing exercises is indistinguishable from no validator.
    """

    @staticmethod
    def _synth(hot_days: int, total_days: int) -> None:
        app = App()
        env = Environment(account="123456789012", region="us-east-1")
        core = CoreStack(
            app,
            "Core-dev",
            props=CoreStackProps(environment="dev", resource_prefix="mlake"),
            env=env,
        )
        DataPlaneStack(
            app,
            "DataPlane-dev",
            props=DataPlaneStackProps(
                environment="dev",
                resource_prefix="mlake",
                core=core,
                cost_warm_hot_days=hot_days,
                cost_warm_total_days=total_days,
            ),
            env=env,
        )

    def test_a_total_equal_to_the_hot_window_fails_the_build(self) -> None:
        with pytest.raises(ValueError, match="must exceed hot_days"):
            self._synth(hot_days=30, total_days=30)

    def test_a_total_below_the_hot_window_fails_the_build(self) -> None:
        with pytest.raises(ValueError, match="must exceed hot_days"):
            self._synth(hot_days=30, total_days=7)

    # No positive counterpart here: a VALID window proceeds past the guard into
    # asset staging, which this suite's working directory cannot resolve (the same
    # reason the property tests above are the only ones that build a template).
    # The valid shape is covered by backend/tests/agents/unit/test_cost_mappings.py.

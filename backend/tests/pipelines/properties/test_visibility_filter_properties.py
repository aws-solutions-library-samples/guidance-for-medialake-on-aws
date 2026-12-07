"""CI property test: filter-visible ⊆ Cedar/authorize-visible.

For every action, any pipeline the grant-compiled query filter would surface
MUST also be allowed by the single decision matcher (``grants_allow``) — the
list can never show a pipeline the decision point would deny. Both sides read
the same grants through ``shared_utilities.pipeline_grants``, and this
property pins that alignment against regressions.

Also asserts the compiled OpenSearch clause structurally mirrors the compiled
targets (match_none for zero grants, match_all for the tenant-wide wildcard,
id/tag terms otherwise).
"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

_pipelines_src = str(Path(__file__).resolve().parents[3] / "src" / "pipelines")
if _pipelines_src not in sys.path:
    sys.path.insert(0, _pipelines_src)

from shared_utilities.pipeline_grants import (  # noqa: E402
    PIPELINE_ACTIONS,
    PipelineGrant,
    compile_grant_targets,
    grants_allow,
)

_TAGS = st.lists(
    st.sampled_from(["prod", "staging", "video", "ingest", "archive"]),
    max_size=3,
    unique=True,
)
_PIPELINE_IDS = st.sampled_from(["p1", "p2", "p3", "p4", "p5"])
_ACTIONS = st.sampled_from(sorted(PIPELINE_ACTIONS))

_GRANTS = st.lists(
    st.builds(
        PipelineGrant,
        actions=st.lists(
            st.sampled_from(sorted(PIPELINE_ACTIONS) + ["*"]),
            min_size=1,
            max_size=3,
            unique=True,
        ),
        pipeline_ids=st.lists(st.sampled_from(["p1", "p2", "p3", "*"]), max_size=3, unique=True),
        tags=_TAGS,
    ),
    max_size=4,
)


@settings(max_examples=300, deadline=None)
@given(grants=_GRANTS, action=_ACTIONS, pipeline_id=_PIPELINE_IDS, tags=_TAGS)
def test_filter_visible_is_subset_of_authorize_visible(grants, action, pipeline_id, tags):
    """Any pipeline matched by the compiled filter is allowed by authorize."""
    targets = compile_grant_targets(grants, action)
    if targets.matches(pipeline_id, tags):
        assert grants_allow(grants, action, pipeline_id, tags), (
            "compiled filter surfaced a pipeline the decision point denies "
            f"(action={action!r}, pipeline={pipeline_id!r}, tags={tags!r})"
        )


@settings(max_examples=300, deadline=None)
@given(grants=_GRANTS, action=_ACTIONS, pipeline_id=_PIPELINE_IDS, tags=_TAGS)
def test_authorize_visible_is_subset_of_filter_visible(grants, action, pipeline_id, tags):
    """The converse: the filter never hides a pipeline the decision allows.

    Together with the ⊆ direction this makes filter and decision point
    EQUAL — the list is exactly the authorized set, no stale or lossy
    compilation in either direction.
    """
    if grants_allow(grants, action, pipeline_id, tags):
        targets = compile_grant_targets(grants, action)
        assert targets.matches(pipeline_id, tags)


@settings(max_examples=200, deadline=None)
@given(grants=_GRANTS, action=_ACTIONS)
def test_compiled_opensearch_clause_mirrors_targets(grants, action):
    """The OpenSearch bool clause structurally encodes the compiled targets."""
    from infra.filter_compiler import (
        MATCH_ALL,
        MATCH_NOTHING,
        compile_targets_filter,
    )

    targets = compile_grant_targets(grants, action)
    clause = compile_targets_filter(targets)

    if targets.all_pipelines:
        assert clause == MATCH_ALL
    elif targets.is_empty:
        assert clause == MATCH_NOTHING
    else:
        should = clause["bool"]["should"]
        assert clause["bool"]["minimum_should_match"] == 1
        compiled_ids = compiled_tags = None
        for term in should:
            if "pipeline_id" in term.get("terms", {}):
                compiled_ids = set(term["terms"]["pipeline_id"])
            if "tags" in term.get("terms", {}):
                compiled_tags = set(term["terms"]["tags"])
        assert (compiled_ids or set()) == targets.pipeline_ids
        assert (compiled_tags or set()) == targets.tags


def test_zero_grants_compile_to_match_nothing():
    """Zero grants → match_none → honest empty list."""
    from infra.filter_compiler import MATCH_NOTHING, compile_action_filter

    assert compile_action_filter([], "view") == MATCH_NOTHING
    assert compile_action_filter([], "trigger") == MATCH_NOTHING

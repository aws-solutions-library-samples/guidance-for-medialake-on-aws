"""The Playback workers' FGAC identities are least-privilege by construction.

The consumer-side security property — only the writer can write the journal,
only the replay tool can read it, and the shared pipelines role cannot touch it
— is pinned in tests/stacks/test_pipelines_playback_role_split.py.

These tests pin the OpenSearch half: that each worker's category grants only
what its handler actually calls. They read the category definitions directly
rather than synthesizing DataPlaneStack, which needs assets this suite does not
resolve (its own test module is quarantined for that reason).

Grounding for each claim, from the handlers:

* playback_event_writer  — project_events_create_only(target_alias=EVENTS_WRITE_ALIAS)
* playback_journal_replay — project_events_create_only(target_alias=... events)
* playback_state_rebuild  — os_client.index(target_index) + indices.get_alias
                            + indices.update_aliases  → needs "manage"
* playback_coverage_reconciler — search(EVENTS_READ_ALIAS), get(STATE_READ_ALIAS),
                            update(STATE_WRITE_ALIAS) → no admin, no creation
"""

from __future__ import annotations

import pytest

from constants import OpenSearch as OsConst
from stacks.data_plane_stack import playback_fgac_categories

EVENTS = OsConst.PLAYBACK_EVENTS_PATTERN
STATE = OsConst.PLAYBACK_STATE_PATTERN


@pytest.fixture(scope="module")
def categories() -> dict:
    return {category.name: category for category in playback_fgac_categories()}


class TestIdentityShape:
    def test_there_is_one_identity_per_dedicated_pipelines_worker(self, categories) -> None:
        assert set(categories) == {
            OsConst.CATEGORY_PIPELINES_PLAYBACK_WRITER,
            OsConst.CATEGORY_PIPELINES_PLAYBACK_REPLAY,
            OsConst.CATEGORY_PIPELINES_PLAYBACK_REBUILD,
            OsConst.CATEGORY_PIPELINES_PLAYBACK_COVERAGE,
            OsConst.CATEGORY_PIPELINES_EXECUTION_ARCHIVER,
        }

    def test_no_identity_reuses_the_shared_pipelines_category(self, categories) -> None:
        assert OsConst.CATEGORY_PIPELINES not in categories

    def test_none_of_them_provision_schemas(self, categories) -> None:
        """The `pipelines` category owns the Playback templates, indices, ISM
        policies and rollover aliases. Duplicating any of them here would
        provision the same schema more than once per deploy."""
        for name, category in categories.items():
            assert category.index_templates == [], name
            assert category.indices == [], name
            assert category.ism_policies == [], name
            assert getattr(category, "rollover_indices", []) == [], name


class TestLeastPrivilege:
    @pytest.mark.parametrize(
        ("category", "expected_patterns"),
        [
            (OsConst.CATEGORY_PIPELINES_PLAYBACK_WRITER, [EVENTS]),
            (OsConst.CATEGORY_PIPELINES_PLAYBACK_REPLAY, [EVENTS]),
            (OsConst.CATEGORY_PIPELINES_PLAYBACK_REBUILD, [STATE]),
            (OsConst.CATEGORY_PIPELINES_PLAYBACK_COVERAGE, [EVENTS, STATE]),
            (OsConst.CATEGORY_PIPELINES_EXECUTION_ARCHIVER, [STATE]),
        ],
    )
    def test_index_patterns_match_what_the_handler_touches(
        self, categories, category: str, expected_patterns: list[str]
    ) -> None:
        assert categories[category].index_patterns == expected_patterns

    def test_the_event_projectors_have_no_state_access(self, categories) -> None:
        """The writer and replay tool project events only; a state pattern here
        would let either rewrite execution state."""
        for name in (
            OsConst.CATEGORY_PIPELINES_PLAYBACK_WRITER,
            OsConst.CATEGORY_PIPELINES_PLAYBACK_REPLAY,
        ):
            assert STATE not in categories[name].index_patterns, name

    def test_only_the_rebuild_tool_administers_indices(self, categories) -> None:
        """ "manage" is indices:admin/* — index creation, deletion and alias
        cutover. Only the state rebuild does any of that."""
        managers = {
            name for name, category in categories.items() if "manage" in category.allowed_actions
        }
        assert managers == {OsConst.CATEGORY_PIPELINES_PLAYBACK_REBUILD}, sorted(managers)

    def test_the_reconciler_cannot_create_indices(self, categories) -> None:
        """It only patches an existing state document; index creation would let a
        typo'd alias silently spawn a shadow index that nothing reads."""
        coverage = categories[OsConst.CATEGORY_PIPELINES_PLAYBACK_COVERAGE]
        assert coverage.allowed_actions == ["write", "read"]

    def test_the_archiver_only_deletes(self, categories) -> None:
        """The final step of the archive sequence is one delete by execution id, after
        the cold MERGE is confirmed. It reads its source row from the DynamoDB
        stream, so "read" would be unused, and it creates no index."""
        archiver = categories[OsConst.CATEGORY_PIPELINES_EXECUTION_ARCHIVER]
        assert archiver.allowed_actions == ["write"]
        assert EVENTS not in archiver.index_patterns

    def test_no_identity_gets_wildcard_or_all_access(self, categories) -> None:
        for name, category in categories.items():
            assert "*" not in category.index_patterns, name
            for action in category.allowed_actions:
                assert action not in ("all_access", "*"), (name, action)

    def test_cluster_permissions_stay_at_the_default(self, categories) -> None:
        """Template puts are CLUSTER-level in the security plugin; only the
        indexer's category needs that, and it is not one of these."""
        for name, category in categories.items():
            assert category.cluster_permissions == ["cluster_composite_ops"], name

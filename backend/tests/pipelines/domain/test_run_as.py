"""A pipeline's run-as: what it is, and who may lend that actor's access (``domain.run_as``)."""

from __future__ import annotations

import pytest

from pipelines.domain.run_as import (
    COLLECTION_WRITE_NODE_TYPES,
    RunAs,
    RunAsDenied,
    RunAsInvalid,
    authorize_run_as,
    changes_collections,
    parse_run_as,
    run_as_of,
)


class _Pipeline:
    def __init__(self, kind=None, ident=None):
        self.run_as_kind = kind
        self.run_as_id = ident


class TestParsing:
    def test_both_parts_make_a_run_as_and_neither_makes_none(self):
        assert parse_run_as("user", " u1 ") == RunAs("user", "u1")
        assert parse_run_as("team", "news") == RunAs("team", "news")
        assert parse_run_as(None, None) is None
        assert parse_run_as("", "  ") is None

    @pytest.mark.parametrize(
        ("kind", "ident"),
        [
            ("user", ""),
            ("", "u1"),
            ("admin", "u1"),
            ("service", "x"),
            ("team", "a b"),
            ("user", "#"),
        ],
    )
    def test_half_a_pair_an_unknown_kind_or_a_bad_id_is_refused(self, kind, ident):
        with pytest.raises(RunAsInvalid):
            parse_run_as(kind, ident)

    def test_it_is_read_off_a_pipeline(self):
        assert run_as_of(_Pipeline("team", "news")) == RunAs("team", "news")
        assert run_as_of(_Pipeline()) is None
        assert run_as_of(object()) is None
        with pytest.raises(RunAsInvalid):
            run_as_of(_Pipeline("user", None))


def _authorize(run_as, *, user="u1", admin=False, team_admin=None):
    asked: list[str] = []

    def is_team_admin(team_id):
        asked.append(team_id)
        return team_admin

    authorize_run_as(run_as, user_id=user, is_tenant_admin=admin, is_team_admin=is_team_admin)
    return asked


class TestWhoMaySetIt:
    def test_no_run_as_needs_no_authority(self):
        assert _authorize(None, user="") == []

    def test_a_user_may_name_themselves(self):
        _authorize(RunAs("user", "u1"), user="u1")

    def test_a_user_may_not_name_another_user(self):
        with pytest.raises(RunAsDenied):
            _authorize(RunAs("user", "u2"), user="u1")

    def test_a_team_admin_may_name_the_team(self):
        assert _authorize(RunAs("team", "news"), team_admin=True) == ["news"]

    def test_a_team_member_who_is_not_an_admin_may_not(self):
        with pytest.raises(RunAsDenied):
            _authorize(RunAs("team", "news"), team_admin=False)

    def test_a_team_whose_admins_cannot_be_confirmed_lends_nothing(self):
        with pytest.raises(RunAsDenied, match="try again"):
            _authorize(RunAs("team", "news"), team_admin=None)

    def test_a_tenant_admin_may_name_anyone_without_asking_teams(self):
        assert _authorize(RunAs("user", "u2"), admin=True) == []
        assert _authorize(RunAs("team", "news"), admin=True, team_admin=False) == []

    def test_nobody_behind_the_call_may_set_or_keep_one(self):
        with pytest.raises(RunAsDenied):
            _authorize(RunAs("user", "u1"), user="")
        with pytest.raises(RunAsDenied):
            _authorize(RunAs("team", "news"), user="", team_admin=True)


class TestWhichPipelinesChangeCollections:
    def test_a_writing_step_makes_it_one_and_reading_steps_do_not(self):
        assert changes_collections(["manual-trigger", "add-collection-items"]) is True
        assert changes_collections(["list-collection-items", "get-collection"]) is False
        assert changes_collections([]) is False
        assert changes_collections(None) is False

    def test_the_list_is_every_collections_node_that_is_not_read_only(self):
        """Read from the node manifests, so a new collections node that writes cannot ship
        without the run dialog knowing about it."""
        import json
        import pathlib

        nodes = pathlib.Path(__file__).resolve().parents[4] / "extensions" / "nodes"
        writers = set()
        for manifest_path in nodes.glob("*/*/node-manifest.json"):
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if manifest.get("category") != "collections":
                continue
            if manifest.get("write_scope") != "read_only":
                writers.add(manifest["node_id"])
        assert writers, "no collections nodes were found; did the directory move?"
        assert writers == set(COLLECTION_WRITE_NODE_TYPES)

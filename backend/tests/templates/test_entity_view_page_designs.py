"""The shipped page designs that author their own relationship-table columns.

A relationship table draws the linked entity's name and nothing else unless the design lists
``relationshipProfile.tableColumns`` (the "Linked" column is gone). So a shipped table with no
columns is a table with only names in it. These rows pin, for the designs that were given
columns and for the story page that was tidied:

* every shipped relationship table in the NEWEST version of every design has columns, except
  the one that is deliberately a name and a role;
* the columns of each design, and that every field a ``target`` or ``length`` column reads is
  declared by one of the types the rows can be, and every ``edge`` column by the relationship;
* the story page draws its summary once, hides the sections that can be empty, and is
  otherwise the 1.0.0 page;
* each package that installs a changed design floors the new version, and the old version
  directories still exist (a published version is immutable, so a change is a new directory).

The publish-gate reading (rule ENTITYVIEW-049 against the shipped types) is
``tests/entities/domain/test_view_semantics_shipped_seeds.py``, which checks the newest version
of every design.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_TEMPLATES = _REPO / "extensions" / "templates"
_VIEWS = _TEMPLATES / "resources" / "entity-views"
_SCHEMAS = _TEMPLATES / "resources" / "schemas"
_PACKAGES = _TEMPLATES / "packages"


def _version_key(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.split("."))


def _versions(root: Path) -> list[str]:
    return sorted(
        (p.name for p in root.iterdir() if p.is_dir() and p.name[0].isdigit()), key=_version_key
    )


def _body(entry_id: str, version: str) -> dict[str, Any]:
    return json.loads((_VIEWS / entry_id / version / "body.json").read_text(encoding="utf-8"))


def _newest(entry_id: str) -> str:
    return _versions(_VIEWS / entry_id)[-1]


def _section(body: dict[str, Any], section_id: str) -> dict[str, Any]:
    return next(s for s in body["sections"] if s["id"] == section_id)


def _names(schema_dir: str) -> set[str]:
    """The field names an entity-type or relationship-type resource declares (newest version)."""
    root = _SCHEMAS / schema_dir
    body = json.loads((root / _versions(root)[-1] / "body.json").read_text(encoding="utf-8"))
    return {f["name"] for f in body.get("fields") or []}


def _is_table(section: dict[str, Any]) -> bool:
    profile = section.get("relationshipProfile") or {}
    return section.get("component") == "relationship-table" or profile.get("renderer") == "table"


#: The one shipped table that is deliberately a name and the participant's role: the event
#: archetype's participants are people, whose only link data is the role, and no pipeline
#: writes an event's participants, so there is nothing else to show.
PLAIN_TABLES = {("entity-view-archetype-event", "participants")}

_TABLES = [
    (entry_id, section["id"], section)
    for entry_id in sorted(p.name for p in _VIEWS.iterdir() if p.is_dir())
    for section in _body(entry_id, _newest(entry_id)).get("sections", [])
    if _is_table(section)
]


class TestEveryShippedTableHasItsColumns:
    def test_there_are_tables_to_check(self):
        assert len(_TABLES) >= 6

    @pytest.mark.parametrize(("entry_id", "section_id", "section"), _TABLES)
    def test_a_table_lists_its_columns_or_is_the_plain_one(self, entry_id, section_id, section):
        profile = section["relationshipProfile"]
        if (entry_id, section_id) in PLAIN_TABLES:
            assert not profile.get("tableColumns")
            assert profile.get("edgeFields"), "the plain table still shows its role"
            return
        assert profile.get("tableColumns"), (
            f"{entry_id}:{section_id} is a relationship table with no tableColumns, so it "
            "draws only each row's name"
        )

    @pytest.mark.parametrize(("entry_id", "section_id", "section"), _TABLES)
    def test_no_table_draws_the_linked_column(self, entry_id, section_id, section):
        sources = [c["source"] for c in section["relationshipProfile"].get("tableColumns") or []]
        assert "linked" not in sources

    @pytest.mark.parametrize(("entry_id", "section_id", "section"), _TABLES)
    def test_a_table_has_three_to_six_columns(self, entry_id, section_id, section):
        columns = section["relationshipProfile"].get("tableColumns")
        if columns:
            assert 3 <= len(columns) <= 6


def _columns(entry_id: str, section_id: str) -> list[dict[str, Any]]:
    return _section(_body(entry_id, _newest(entry_id)), section_id)["relationshipProfile"][
        "tableColumns"
    ]


class TestTheDesignsThatWereGivenColumns:
    def test_the_feature_page_lists_what_a_script_import_fills_in(self):
        assert _newest("feature-entity-view") == "1.1.0"
        columns = _columns("feature-entity-view", "scenes")
        assert [(c["source"], c["fields"], c["label"]) for c in columns] == [
            ("target", ["sceneNumber"], "Scene"),
            ("target", ["intExt"], "Inside or outside"),
            ("target", ["timeOfDay"], "Time of day"),
            ("target", ["synopsis"], "Synopsis"),
        ]
        declared = _names("narrative-scene-entity-type")
        assert {f for c in columns for f in c["fields"]} <= declared

    def test_the_series_page_lists_its_seasons_numbers_dates_and_episode_counts(self):
        assert _newest("series-entity-view") == "1.1.0"
        columns = _columns("series-entity-view", "seasons")
        assert [(c["source"], c.get("fields"), c.get("label")) for c in columns] == [
            ("type", None, None),
            ("target", ["seasonNumber", "episodeNumber"], "Number"),
            ("target", ["firstAirDate", "airDate"], "First aired"),
            ("target", ["episodeCount"], "Episodes"),
        ]
        for column in columns[1:]:
            declared = _names("season-entity-type") | _names("episode-entity-type")
            assert set(column["fields"]) & declared
        assert "episodeCount" in _names("season-entity-type")

    def test_the_location_page_times_what_was_shot_there(self):
        assert _newest("location-entity-view") == "1.1.0"
        columns = _columns("location-entity-view", "activity")
        assert [
            (c["source"], c.get("fields"), c.get("endFields"), c.get("label")) for c in columns
        ] == [
            ("type", None, None, None),
            ("target", ["startsAt", "airDate"], None, "Start"),
            ("target", ["endsAt"], None, "End"),
            ("length", ["startsAt"], ["endsAt"], "Length"),
            ("edge", ["startDate"], None, "Shot from"),
            ("edge", ["endDate"], None, "Shot until"),
        ]
        rows = _names("event-entity-type") | _names("episode-entity-type")
        for column in columns:
            if column["source"] in ("target", "length"):
                names = set(column["fields"]) | set(column.get("endFields") or [])
                assert names & rows, column
            if column["source"] == "edge":
                assert set(column["fields"]) <= _names("shot-at-relationship-type")

    def test_a_table_that_named_its_target_fields_no_longer_asks_for_unread_ones(self):
        """``targetFields`` is the name alone: the columns name every other field they read."""
        for entry_id, section_id in [
            ("feature-entity-view", "scenes"),
            ("series-entity-view", "seasons"),
            ("location-entity-view", "activity"),
        ]:
            profile = _section(_body(entry_id, _newest(entry_id)), section_id)[
                "relationshipProfile"
            ]
            assert profile["targetFields"] == ["name"]
            assert "edgeFields" not in profile, "the edge columns are authored in tableColumns"

    def test_the_old_versions_are_kept_as_they_were(self):
        for entry_id, section_id in [
            ("feature-entity-view", "scenes"),
            ("series-entity-view", "seasons"),
            ("location-entity-view", "activity"),
            ("story-entity-view", "parts"),
        ]:
            assert _versions(_VIEWS / entry_id) == ["1.0.0", "1.1.0"]
            old = _section(_body(entry_id, "1.0.0"), section_id)
            assert "tableColumns" not in old.get("relationshipProfile", {})


class TestTheStoryPageDrawsItsSummaryOnce:
    def test_the_card_that_repeated_the_headers_summary_is_gone(self):
        old, new = _body("story-entity-view", "1.0.0"), _body("story-entity-view", "1.1.0")
        assert any(s["id"] == "summary" for s in old["sections"])
        assert not any(s["id"] == "summary" for s in new["sections"])
        # The header shows the story's description in full, and the pipeline writes the summary
        # to both fields, so removing the card loses nothing a reader saw.
        assert new["arrangement"] == "stacked"
        assert new["header"] == old["header"]

    def test_the_sections_that_can_be_empty_hide_themselves(self):
        new = _body("story-entity-view", "1.1.0")
        hidden = {s["id"] for s in new["sections"] if s.get("hideWhenEmpty") is True}
        assert hidden == {"key-people", "key-organizations", "topics", "places", "proposals"}
        # The parts always exist for a story, and the graph launcher is not a table of rows.
        assert not _section(new, "parts").get("hideWhenEmpty")

    def test_nothing_else_about_the_page_changed(self):
        old, new = _body("story-entity-view", "1.0.0"), _body("story-entity-view", "1.1.0")
        old_sections = [s for s in old["sections"] if s["id"] != "summary"]
        stripped = [{k: v for k, v in s.items() if k != "hideWhenEmpty"} for s in new["sections"]]
        assert stripped == old_sections
        assert {k: v for k, v in new.items() if k != "sections"} == {
            k: v for k, v in old.items() if k != "sections"
        }


def _view_range(package: str, version: str, view: str) -> str:
    manifest = yaml.safe_load((_PACKAGES / package / version / "manifest.yaml").read_text())
    (ref,) = [r for r in manifest["spec"]["resources"] if r["resource_ref"] == view]
    return ref["version_range"]


class TestThePackagesFloorTheNewDesigns:
    @pytest.mark.parametrize(
        ("package", "old", "new", "view"),
        [
            ("omc-narrative-package", "1.0.0", "1.1.0", "feature-entity-view"),
            ("episodic-package", "1.0.0", "1.1.0", "series-entity-view"),
            ("live-source-interviews", "1.2.0", "1.3.0", "story-entity-view"),
        ],
    )
    def test_the_new_package_version_floors_the_view_and_the_old_one_does_not(
        self, package, old, new, view
    ):
        assert _view_range(package, new, view) == "^1.1.0"
        assert _view_range(package, old, view) in ("^1.0.0",)
        release = yaml.safe_load((_PACKAGES / package / new / "release.yaml").read_text())
        assert release["supersedes"] == old
        manifest = yaml.safe_load((_PACKAGES / package / new / "manifest.yaml").read_text())
        assert manifest["spec"]["source"]["repo_path"].endswith(f"/{package}/{new}")

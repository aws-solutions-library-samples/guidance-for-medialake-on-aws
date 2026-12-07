"""The management surface's fold — one row per entity TYPE.

Four subjects, and the middle two are the reason this module exists rather than a client
join:

1. **The spine is TYPES**, so a type with no view anywhere still gets a row — the state a
   view-row-shaped list structurally cannot show, and the one the overview most needs.
2. **`status` and `consumersSee` are different questions** that disagree for two of the
   five statuses. Collapsing them would hide the mismatch an admin opens this surface to
   find.
3. **`checkedAt: null` means never checked**, not clean.
4. Lineage rides whichever row is current for the type, including an archived one's last
   version.
"""

from __future__ import annotations

import pytest
from domain.view_overview import (
    CONSUMERS_SEE_FALLBACK,
    CONSUMERS_SEE_PLATFORM,
    CONSUMERS_SEE_THIS_VIEW,
    SOURCE_UPDATE_AVAILABILITY_UNKNOWN,
    STATUS_ARCHIVED,
    STATUS_DRAFT,
    STATUS_NONE,
    STATUS_PLATFORM_DEFAULT,
    STATUS_PUBLISHED,
    STATUS_VOCABULARY,
    build_overview,
    consumers_see,
    partition_rows,
    status_for,
)


def _type(slug: str, *, display_name: str | None = None, origin: str = "tenant") -> dict:
    row = {"entity_type_id": slug, "origin": origin}
    if display_name is not None:
        row["display_name"] = display_name
    return row


def _draft(slug: str, **kwargs) -> dict:
    return {"row_kind": "DRAFT", "entity_type_id": slug, "revision": 1, **kwargs}


def _active(slug: str, *, version: int = 1, **kwargs) -> dict:
    return {"row_kind": "ACTIVE", "entity_type_id": slug, "version": version, **kwargs}


def _version(slug: str, *, version: int, **kwargs) -> dict:
    return {"row_kind": "VERSION", "entity_type_id": slug, "version": version, **kwargs}


def _flags(slug: str, **kwargs) -> dict:
    return {"row_kind": "FLAGS", "entity_type_id": slug, **kwargs}


def _fold(*, types=None, tenant=None, platform=None):
    return build_overview(
        entity_types=types or [],
        tenant=partition_rows(tenant or []),
        platform=partition_rows(platform or []),
    )


def _by_id(rows):
    return {row.entity_type_id: row for row in rows}


# ---------------------------------------------------------------------------
# The spine
# ---------------------------------------------------------------------------


class TestTheSpineIsEntityTypes:
    def test_a_type_with_NO_view_anywhere_still_gets_a_row(self):
        """The state the overview most needs and a view-row list cannot produce.

        Readers of this type get the generic screen. An admin cannot learn that from a list
        of views, because there is no view to list.
        """
        rows = _fold(types=[_type("press_clipping", display_name="Press Clipping")])
        assert [r.entity_type_id for r in rows] == ["press_clipping"]
        assert rows[0].status == STATUS_NONE
        assert rows[0].consumers_see == CONSUMERS_SEE_FALLBACK

    def test_a_view_row_for_an_UNKNOWN_type_is_still_listed(self):
        """A full outer join, not a left one.

        A view whose entity type the projection has no record of is still resolvable by
        readers, so hiding it would misreport a live document — and it is exactly the row
        an admin needs in order to archive it.
        """
        rows = _by_id(_fold(tenant=[_active("orphan", version=3)]))
        assert "orphan" in rows
        assert rows["orphan"].type_present is False
        assert rows["orphan"].display_name is None
        assert rows["orphan"].status == STATUS_PUBLISHED

    def test_a_known_type_reports_its_display_name_and_origin(self):
        rows = _by_id(_fold(types=[_type("person", display_name="Person", origin="system")]))
        assert rows["person"].display_name == "Person"
        assert rows["person"].type_origin == "system"
        assert rows["person"].type_present is True

    def test_a_TENANT_type_row_wins_over_a_system_one_of_the_same_slug(self):
        """The resolution ladder's own precedence. Callers pass SYSTEM first."""
        rows = _by_id(
            _fold(
                types=[
                    _type("person", display_name="Person", origin="system"),
                    _type("person", display_name="Person (ours)", origin="tenant"),
                ]
            )
        )
        assert rows["person"].display_name == "Person (ours)"
        assert rows["person"].type_origin == "tenant"

    def test_rows_are_sorted_by_display_name_and_NOT_by_state(self):
        """A map whose rows move when a sweep changes a flag is one nobody can navigate.

        The filter chips isolate attention; ordering stays stable so a row is where it was.
        """
        rows = _fold(
            types=[
                _type("zebra", display_name="Zebra"),
                _type("apple", display_name="Apple"),
                _type("mango", display_name="Mango"),
            ],
            tenant=[_flags("zebra", needs_attention=True, checked_at="t")],
        )
        assert [r.display_name for r in rows] == ["Apple", "Mango", "Zebra"]

    def test_unnamed_rows_sort_AFTER_named_ones_by_id(self):
        """An orphan is visible without displacing the rows an admin came to see."""
        rows = _fold(
            types=[_type("mango", display_name="Mango")],
            tenant=[_active("aaa-orphan"), _active("zzz-orphan")],
        )
        assert [r.display_name or r.entity_type_id for r in rows] == [
            "Mango",
            "aaa-orphan",
            "zzz-orphan",
        ]


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


class TestStatusIsTheTenantsLifecycleState:
    @pytest.mark.parametrize(
        "has_draft,has_active,has_versions,has_platform,expected",
        [
            (False, True, True, False, STATUS_PUBLISHED),
            (True, True, True, False, STATUS_PUBLISHED),  # active outranks draft
            (True, False, False, False, STATUS_DRAFT),
            (True, False, False, True, STATUS_DRAFT),  # own draft outranks the platform
            (False, False, True, False, STATUS_ARCHIVED),
            (False, False, True, True, STATUS_ARCHIVED),  # archive outranks platform
            (False, False, False, True, STATUS_PLATFORM_DEFAULT),
            (False, False, False, False, STATUS_NONE),
        ],
    )
    def test_the_precedence_table(
        self, has_draft, has_active, has_versions, has_platform, expected
    ):
        assert (
            status_for(
                has_draft=has_draft,
                has_active=has_active,
                has_versions=has_versions,
                has_platform_active=has_platform,
            )
            == expected
        )

    def test_active_outranks_draft_because_the_headline_answers_who_governs_readers(self):
        """A published view with a draft in progress reads "published"; the draft is a
        secondary chip. Reversing this would headline a document nobody can see."""
        rows = _by_id(_fold(tenant=[_active("person", version=6), _draft("person")]))
        assert rows["person"].status == STATUS_PUBLISHED
        assert rows["person"].has_draft is True
        assert rows["person"].version == 6

    def test_a_draft_reports_the_version_PUBLISHING_WOULD_MINT(self):
        """A draft row carries `revision` (its occ token) and NO version at all.

        Reading `version` off it yielded None and the surface rendered "Draft v" with an
        empty number — observed on a live account. The honest number is latest published + 1,
        the same rule the detail read's `next_version_number` applies.
        """
        first = _by_id(_fold(tenant=[_draft("sports_game")]))
        assert first["sports_game"].draft_next_version == 1

        second = _by_id(
            _fold(
                tenant=[
                    _draft("person"),
                    _version("person", version=3),
                    _active("person", version=3),
                ]
            )
        )
        assert second["person"].draft_next_version == 4

    def test_a_type_with_no_draft_has_no_next_version(self):
        assert _by_id(_fold(tenant=[_active("person")]))["person"].draft_next_version is None

    def test_a_never_published_draft_is_a_DRAFT_not_an_archive(self):
        """The version check is what separates "never published" from "published then
        archived" — both have no active row."""
        rows = _by_id(_fold(tenant=[_draft("sports_game")]))
        assert rows["sports_game"].status == STATUS_DRAFT
        assert rows["sports_game"].version_count == 0

    def test_an_archived_view_is_detectable_ONLY_from_its_version_rows(self):
        """``archive_active`` deletes the ACTIVE pointer, so history is the only trace.

        Without the VERSION rows in the read, an archived type would be indistinguishable
        from one that never had a view — the distinction archiving is about.
        """
        rows = _by_id(_fold(tenant=[_version("topic", version=1)]))
        assert rows["topic"].status == STATUS_ARCHIVED
        assert rows["topic"].version_count == 1
        assert rows["topic"].version is None

    def test_the_platform_seeds_version_rides_the_row(self):
        rows = _by_id(_fold(platform=[_active("person", version=3)]))
        assert rows["person"].status == STATUS_PLATFORM_DEFAULT
        assert rows["person"].platform_version == 3

    def test_the_vocabulary_is_closed_and_every_member_is_reachable(self):
        """A surface renders one chip per member; an unreachable member is a chip nobody
        can ever see, and a missing one is a row the surface cannot label."""
        reachable = {
            status_for(has_draft=d, has_active=a, has_versions=v, has_platform_active=p)
            for d in (True, False)
            for a in (True, False)
            for v in (True, False)
            for p in (True, False)
        }
        assert reachable == set(STATUS_VOCABULARY)


# ---------------------------------------------------------------------------
# Consumers see — the other question
# ---------------------------------------------------------------------------


class TestConsumersSeeIsADifferentQuestionFromStatus:
    def test_an_ARCHIVED_view_resolves_to_the_platform_default(self):
        """Archiving, and the first of the two disagreements the two columns exist for."""
        rows = _by_id(
            _fold(
                tenant=[_version("topic", version=1)],
                platform=[_active("topic", version=2)],
            )
        )
        assert rows["topic"].status == STATUS_ARCHIVED
        assert rows["topic"].consumers_see == CONSUMERS_SEE_PLATFORM

    def test_an_unpublished_DRAFT_resolves_to_the_generic_fallback(self):
        """The second disagreement: "draft v1" and "readers get nothing of yours" are both
        true at once, and only showing the first would be a surface that lies by omission.
        """
        rows = _by_id(_fold(tenant=[_draft("sports_game")]))
        assert rows["sports_game"].status == STATUS_DRAFT
        assert rows["sports_game"].consumers_see == CONSUMERS_SEE_FALLBACK

    def test_a_published_view_is_what_readers_get(self):
        rows = _by_id(_fold(tenant=[_active("person")], platform=[_active("person")]))
        assert rows["person"].consumers_see == CONSUMERS_SEE_THIS_VIEW

    def test_a_DRAFT_never_changes_what_consumers_see(self):
        """Asserted directly on the function, because the whole column is worthless if an
        unpublished document can move it."""
        assert consumers_see(has_active=False, has_platform_active=False) == (
            CONSUMERS_SEE_FALLBACK
        )
        assert consumers_see(has_active=False, has_platform_active=True) == (CONSUMERS_SEE_PLATFORM)
        assert consumers_see(has_active=True, has_platform_active=True) == (CONSUMERS_SEE_THIS_VIEW)


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------


class TestFlagsRideTheRowVerbatim:
    def test_never_checked_carries_a_null_timestamp_and_no_flags(self):
        """The distinction the drift plane built the row shape around: absent is not empty.

        A view the drift plane has never seen must not render as healthy.
        """
        rows = _by_id(_fold(tenant=[_active("person")]))
        assert rows["person"].checked_at is None
        assert rows["person"].flags == []
        assert rows["person"].needs_attention is False

    def test_checked_and_clean_carries_a_timestamp_with_no_flags(self):
        rows = _by_id(
            _fold(
                tenant=[
                    _active("person"),
                    _flags("person", flags=[], checked_at="2026-08-14T00:00:00Z"),
                ]
            )
        )
        assert rows["person"].checked_at == "2026-08-14T00:00:00Z"
        assert rows["person"].flags == []

    def test_the_conclusions_are_passed_through_UNCHANGED(self):
        """The drift plane owns this vocabulary. Re-deriving anything here would be a
        second place a flag could be computed differently — the failure the drift plane spent a
        whole review removing."""
        flag = {
            "kind": "stale-bindings",
            "severity": "attention",
            "message": "2 binding(s) no longer resolve",
            "count": 2,
        }
        rows = _by_id(_fold(tenant=[_active("x"), _flags("x", flags=[flag], needs_attention=True)]))
        assert rows["x"].flags == [flag]
        assert rows["x"].needs_attention is True

    def test_field_set_resolved_defaults_TRUE_when_the_row_omits_it(self):
        """An older FLAGS row predating the field must not read as unchecked."""
        rows = _by_id(_fold(tenant=[_flags("x", flags=[], checked_at="t")]))
        assert rows["x"].field_set_resolved is True

    def test_an_unchecked_view_says_so(self):
        rows = _by_id(
            _fold(tenant=[_flags("x", flags=[], checked_at="t", field_set_resolved=False)])
        )
        assert rows["x"].field_set_resolved is False

    def test_malformed_flag_entries_are_skipped_rather_than_crashing_the_read(self):
        rows = _by_id(_fold(tenant=[_flags("x", flags=["nonsense", None, 7])]))
        assert rows["x"].flags == []


# ---------------------------------------------------------------------------
# Lineage and currency
# ---------------------------------------------------------------------------


class TestLineageComesFromTheRowsThatActuallyCarryIt:
    """The ACTIVE row carries NO lineage, and reading it first is the bug this class fences.

    `build_active_row` is a pointer plus a body snapshot: `generation_provenance`,
    `source_template` and `source_version` live only on the DRAFT row and on the VERSION
    row that passes them through at publish. The obvious "newest wins" ordering therefore
    reported every template-imported published view as `blank` — "tenant-authored" in the
    Source column for a view that came from a template.
    """

    def test_the_published_VERSIONS_lineage_wins_over_a_draft(self):
        """The Source column describes the PUBLISHED view even when a draft exists; the
        draft gets its own chip rather than rewriting the row's provenance."""
        rows = _by_id(
            _fold(
                tenant=[
                    _active("episode", version=6),
                    _version(
                        "episode",
                        version=6,
                        generation_provenance="template",
                        source_template="episode-template",
                        source_version="4",
                    ),
                    _draft("episode", generation_provenance="wizard"),
                ]
            )
        )
        assert rows["episode"].generation_provenance == "template"
        assert rows["episode"].source_template == "episode-template"
        assert rows["episode"].source_version == "4"

    def test_a_published_view_does_not_report_blank_just_because_ACTIVE_has_no_lineage(self):
        """The regression, stated as its own row: a template-sourced published view must
        not read as tenant-authored."""
        rows = _by_id(
            _fold(
                tenant=[
                    _active("episode", version=1),
                    _version("episode", version=1, generation_provenance="template"),
                ]
            )
        )
        assert rows["episode"].generation_provenance == "template"

    def test_a_draft_only_type_reports_the_DRAFTS_lineage(self):
        rows = _by_id(_fold(tenant=[_draft("sports_game", generation_provenance="wizard")]))
        assert rows["sports_game"].generation_provenance == "wizard"

    def test_an_ARCHIVED_type_reports_its_last_VERSIONS_lineage(self):
        """Only the version row remembers where an archived view came from, and the Source
        column has to render for it — the mockup's archived row shows lineage."""
        rows = _by_id(
            _fold(
                tenant=[
                    _version("topic", version=1, generation_provenance="clone"),
                    _version("topic", version=2, generation_provenance="template"),
                ]
            )
        )
        assert rows["topic"].generation_provenance == "template"
        assert rows["topic"].version_count == 2

    def test_an_installer_seeded_view_with_no_history_honestly_reports_blank(self):
        """The last resort. An ACTIVE row with no version row behind it has nowhere to read
        lineage from, and `blank` is the true answer rather than a guess."""
        rows = _by_id(_fold(tenant=[_active("x")]))
        assert rows["x"].generation_provenance == "blank"
        assert rows["x"].source_template is None

    def test_currency_is_UNKNOWN_and_never_guessed(self):
        """The Templates domain exposes no bulk currency read, so "current ✓" and
        "↑ update available" are both unavailable. Reporting `unknown` is the only honest
        answer; implying currency from an absence would be the never-false-flag rule broken
        in the direction that looks reassuring."""
        rows = _by_id(_fold(tenant=[_active("x", source_template="t", source_version="4")]))
        assert rows["x"].source_currency == SOURCE_UPDATE_AVAILABILITY_UNKNOWN


# ---------------------------------------------------------------------------
# The bucketing read
# ---------------------------------------------------------------------------


class TestPartitionBucketing:
    def test_it_keeps_only_the_HIGHEST_version_per_type(self):
        """The list needs the latest for lineage and the count for the rollback
        affordance; full history is a per-selection read, not a column."""
        buckets = partition_rows(
            [_version("x", version=1), _version("x", version=7), _version("x", version=3)]
        )
        assert buckets.latest_versions["x"]["version"] == 7
        assert buckets.version_counts["x"] == 3

    def test_a_version_row_with_no_numeric_version_does_not_crash_the_read(self):
        """Hand-seeded and installer rows exist. A bare int() over one would fail a
        whole-tenant read in order to sort a list."""
        buckets = partition_rows([_version("x", version="not-a-number")])
        assert buckets.version_counts["x"] == 1

    @pytest.mark.parametrize("rows", [None, "nonsense", [None, {}, 7, {"row_kind": "DRAFT"}]])
    def test_malformed_rows_are_skipped(self, rows):
        buckets = partition_rows(rows)
        assert buckets.entity_type_ids == set()

    def test_WIZARD_rows_are_bucketed_as_wizards_and_nothing_else(self):
        """The wizard turns the WIZARD row into a fact the surface renders.

        It buckets into ``wizards`` and contributes an entity type id (a type whose ONLY
        row is a wizard still needs a row on the surface — that is where Resume lives).
        It must NOT land in any lifecycle bucket: a wizard is not a draft, and treating
        it as one would report an unpublished view that does not exist.
        """
        buckets = partition_rows([{"row_kind": "WIZARD", "entity_type_id": "x"}])
        assert buckets.entity_type_ids == {"x"}
        assert set(buckets.wizards) == {"x"}
        assert buckets.drafts == {}
        assert buckets.actives == {}
        assert buckets.flags == {}
        assert buckets.latest_versions == {}
        assert buckets.version_counts == {}


# ---------------------------------------------------------------------------
# The draft's occ token on the list
# ---------------------------------------------------------------------------


class TestTheDraftRevisionRidesOnTheRow:
    """The side panel's rebuild-accept needs the draft's occ token, and the alternative is a
    second per-type read of the whole draft body to recover one integer.

    It is easy to confuse with ``draft_next_version``, which is what a PUBLISH would mint — the
    two are different numbers with different jobs, and the wizard already shipped a bug from
    reading one where the other belonged.
    """

    def test_the_draft_revision_rides_on_the_overview_row(self):
        rows = _by_id(_fold(types=[_type("person")], tenant=[_draft("person", revision=7)]))

        assert rows["person"].draft_revision == 7
        # And it is NOT the publish number.
        assert rows["person"].draft_next_version == 1

    def test_a_type_with_no_draft_reports_NO_revision(self):
        """`None` rather than 0: an accept presenting 0 would be presenting a token no row ever
        had, and the server treats a missing revision as "create on absence"."""
        rows = _by_id(_fold(types=[_type("person")], tenant=[_active("person", version=2)]))

        assert rows["person"].draft_revision is None

    def test_a_DECIMAL_revision_survives_the_dynamo_round_trip(self):
        """DynamoDB returns numbers as `Decimal`, so an `isinstance(value, int)` guard would drop
        every real revision and make every accept unguarded."""
        from decimal import Decimal

        rows = _by_id(
            _fold(types=[_type("person")], tenant=[_draft("person", revision=Decimal(4))])
        )

        assert rows["person"].draft_revision == 4

    def test_a_BOOLEAN_revision_is_dropped_rather_than_read_as_1(self):
        """`isinstance(True, int)` is true in Python, so without the guard a corrupt row would
        yield a fabricated occ token of 1 — which is a REAL revision, so the conditional write
        would either succeed against the wrong row or fail for a reason nobody could read."""
        rows = _by_id(_fold(types=[_type("person")], tenant=[_draft("person", revision=True)]))

        assert rows["person"].draft_revision is None

    def test_it_appears_on_the_serialized_row(self):
        rows = _fold(types=[_type("person")], tenant=[_draft("person", revision=3)])

        assert rows[0].to_dict()["draft_revision"] == 3


# ---------------------------------------------------------------------------
# Whether a rebuild is on offer — decided ONCE, on the server
# ---------------------------------------------------------------------------


class TestTheRebuildRefusalIsFoldedHere:
    """The surface used to re-derive this from ``generation_provenance`` and got it wrong in BOTH
    directions, because the two folds are deliberately different:

    * ``_provenance`` lets a Templates lineage correct a stale ``blank`` for the SOURCE column;
    * the rebuild route reads ``draft or active``'s recorded provenance verbatim.

    So an AI draft over a template-published view was never offered a rebuild the server would
    have accepted, and a hand-authored draft over an AI-published view was offered one that 409s.
    One rule, one owner.
    """

    def test_a_wizard_draft_with_its_answers_is_offered_a_rebuild(self):
        rows = _by_id(
            _fold(
                types=[_type("person")],
                tenant=[
                    _draft("person", generation_provenance="wizard", generation_answers={"a": 1})
                ],
            )
        )

        assert rows["person"].rebuild_refusal is None

    def test_an_ai_draft_with_its_answers_is_offered_a_rebuild(self):
        rows = _by_id(
            _fold(
                types=[_type("person")],
                tenant=[_draft("person", generation_provenance="ai", generation_answers={"a": 1})],
            )
        )

        assert rows["person"].rebuild_refusal is None

    def test_a_template_sourced_view_is_refused_with_its_OWN_reason(self):
        rows = _by_id(
            _fold(
                types=[_type("person")],
                tenant=[_draft("person", generation_provenance="template")],
            )
        )

        assert rows["person"].rebuild_refusal == "template"

    @pytest.mark.parametrize("provenance", ["blank", "clone", None])
    def test_a_view_with_no_recipe_is_refused(self, provenance):
        row = _draft("person")
        if provenance is not None:
            row["generation_provenance"] = provenance
        rows = _by_id(_fold(types=[_type("person")], tenant=[row]))

        assert rows["person"].rebuild_refusal == "no-recipe"

    def test_a_recipe_with_NO_ANSWERS_gets_its_own_reason(self):
        """The remedy is a fresh wizard run. "This cannot be rebuilt" would not say so."""
        rows = _by_id(
            _fold(types=[_type("person")], tenant=[_draft("person", generation_provenance="ai")])
        )

        assert rows["person"].rebuild_refusal == "answers-unavailable"

    def test_it_reads_the_DRAFT_when_there_is_one_even_over_a_published_version(self):
        """The rebuild route prefers the draft, so this fold must too — otherwise the offer and
        the write disagree about which document's recipe is being re-run."""
        rows = _by_id(
            _fold(
                types=[_type("person")],
                tenant=[
                    _draft("person", generation_provenance="ai", generation_answers={"a": 1}),
                    _active("person", version=1, generation_provenance="template"),
                    _version("person", version=1, generation_provenance="template"),
                ],
            )
        )

        assert rows["person"].rebuild_refusal is None
        # And the SOURCE column reports the PUBLISHED version's lineage, because that is what a
        # consumer is looking at. The two answers are allowed to differ — this row is the proof
        # that they DO, which is exactly why they are two functions rather than one.
        assert rows["person"].generation_provenance == "template"

    def test_it_falls_back_to_the_ACTIVE_row_when_no_draft_is_open(self):
        rows = _by_id(
            _fold(
                types=[_type("person")],
                tenant=[
                    _active(
                        "person",
                        version=1,
                        generation_provenance="wizard",
                        generation_answers={"a": 1},
                    )
                ],
            )
        )

        assert rows["person"].rebuild_refusal is None

    def test_a_type_with_no_view_at_all_is_refused_rather_than_offered(self):
        rows = _by_id(_fold(types=[_type("person")], tenant=[]))

        assert rows["person"].rebuild_refusal == "no-recipe"

    def test_a_TEMPLATES_lineage_does_NOT_correct_a_blank_into_a_refusal_reason(self):
        """`_provenance` is allowed to say `template` for a row that recorded nothing — that is a
        correction for the Source column. Borrowing it here would turn a correction into a refusal
        an author cannot act on, and it is the WRONG refusal: the row may have a real recipe."""
        rows = _by_id(
            _fold(
                types=[_type("person")],
                tenant=[
                    _draft(
                        "person",
                        generation_provenance="wizard",
                        generation_answers={"a": 1},
                        source_template="person-entity-view",
                        source_version="1.1.0",
                    )
                ],
            )
        )

        assert rows["person"].rebuild_refusal is None

    def test_it_appears_on_the_serialized_row(self):
        rows = _fold(types=[_type("person")], tenant=[_draft("person")])

        assert rows[0].to_dict()["rebuild_refusal"] == "no-recipe"

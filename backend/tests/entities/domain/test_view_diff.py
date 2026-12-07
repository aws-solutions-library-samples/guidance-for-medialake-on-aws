"""View-definition diff in editor vocabulary.

The four rules in the module docstring are what this file holds. Each has a
failure mode that is worse than a missing feature, so each is asserted as its own
behaviour rather than as an incidental property of a general differ:

1. id matching — a reordered release must not report every field as changed;
2. section rollup — a new 12-field section is ONE entry, not twelve;
3. per-field bindings — the one list an author reasons about element-wise;
4. leaf options — "3 settings differ" is not something anyone can act on.

"""

from __future__ import annotations

from domain.view_diff import (
    CHANGE_ADDED,
    CHANGE_CHANGED,
    CHANGE_REMOVED,
    CHANGE_VOCABULARY,
    KIND_BINDING,
    KIND_OPTION,
    KIND_SECTION,
    MAX_RENDERED_LENGTH,
    diff_definitions,
    render_value,
)


def _definition(sections=(), **root):
    doc = {"schemaVersion": "1.0.0", "entityTypeId": "person", "sections": list(sections)}
    doc.update(root)
    return doc


def _section(section_id="hero", *, component="hero-banner", bindings=("name",), **extra):
    section = {"id": section_id, "component": component, "bindings": list(bindings)}
    section.update(extra)
    return section


def _by_path(diff):
    return {entry.path: entry for entry in diff.entries}


def _kinds(diff, kind):
    return [entry for entry in diff.entries if entry.kind == kind]


class TestIdenticalDocuments:
    def test_no_entries(self) -> None:
        doc = _definition([_section()])
        assert diff_definitions(doc, dict(doc)).is_empty

    def test_counts_carry_every_member_as_zero(self) -> None:
        """A caller reading ``counts["removed"]`` must not guard for absence to
        learn that nothing would be removed."""
        counts = diff_definitions(_definition(), _definition()).counts
        assert counts == dict.fromkeys(CHANGE_VOCABULARY, 0)

    def test_a_non_dict_side_yields_an_empty_diff_not_a_raise(self) -> None:
        """An unreadable release body is the gateway's failure to report; a differ
        that raised would turn a soft "currency unavailable" into a broken panel."""
        assert diff_definitions(_definition(), None).is_empty
        assert diff_definitions("nope", _definition()).is_empty


class TestRule1SectionsMatchById:
    def test_a_reordered_release_reports_nothing(self) -> None:
        """The rule's whole point: a positional differ reports every field of both
        sections as changed, and the author sees a wall for a no-op."""
        mine = _definition([_section("hero"), _section("facts", bindings=("dob",))])
        theirs = _definition([_section("facts", bindings=("dob",)), _section("hero")])
        assert diff_definitions(mine, theirs).is_empty

    def test_sections_without_ids_fall_back_to_position(self) -> None:
        mine = _definition([{"component": "a", "bindings": []}])
        theirs = _definition([{"component": "b", "bindings": []}])
        diff = diff_definitions(mine, theirs)
        # Matched positionally, so this is a component CHANGE, not add + remove.
        assert [entry.change for entry in diff.entries] == [CHANGE_CHANGED]
        assert diff.entries[0].kind == KIND_OPTION

    def test_a_positional_key_cannot_collide_with_an_authored_id(self) -> None:
        """The fallback key is prefixed, so a section named "0" cannot be matched
        against whatever happens to sit at index 0.

        The pair has to contain BOTH kinds of key to exercise the prefix: with every
        section carrying an id, no positional key is produced at all and the assertion
        holds whether or not the prefix exists (proved by mutation — dropping the ``#``
        left this row green). So ``theirs`` has an id-less section at index 0 and an
        authored id of ``"0"`` at index 1, and the two must not be paired.
        """
        mine = _definition([_section("0", component="metadata-table")])
        theirs = _definition(
            [{"component": "timeline", "bindings": []}, _section("0", component="metadata-table")]
        )
        diff = diff_definitions(mine, theirs)
        # The id-less upstream section is an ADD (it has no counterpart), and the
        # authored "0" section matched its own id, so nothing about it changed.
        section_entries = [entry for entry in diff.entries if entry.kind == KIND_SECTION]
        assert [entry.change for entry in section_entries] == [CHANGE_ADDED]
        assert section_entries[0].section == "#0"
        assert not [entry for entry in diff.entries if entry.section == "0"]


class TestRule2WholeSectionRollup:
    def test_an_added_section_is_one_entry(self) -> None:
        theirs_section = _section(
            "timeline",
            component="timeline",
            bindings=("start", "end"),
            placement={"group": "main", "order": 3},
            options={"density": "compact", "showEmpty": False},
        )
        diff = diff_definitions(
            _definition([_section()]), _definition([_section(), theirs_section])
        )
        section_entries = _kinds(diff, KIND_SECTION)
        assert len(section_entries) == 1
        assert section_entries[0].change == CHANGE_ADDED
        assert section_entries[0].section == "timeline"
        # And nothing from inside it leaked out as separate entries.
        assert len(diff.entries) == 1

    def test_a_removed_section_is_one_entry_from_the_tenants_point_of_view(self) -> None:
        mine = _definition([_section(), _section("custom", bindings=("a", "b", "c"))])
        diff = diff_definitions(mine, _definition([_section()]))
        assert len(diff.entries) == 1
        entry = diff.entries[0]
        assert (entry.kind, entry.change) == (KIND_SECTION, CHANGE_REMOVED)
        # The YOURS half is what is set; there is no upstream half to show.
        assert entry.mine is not None
        assert entry.theirs is None

    def test_the_section_summary_is_not_a_serialisation(self) -> None:
        """A one-line stand-in — component and binding count — not the raw JSON this
        module exists to avoid."""
        theirs_section = _section("timeline", component="timeline", bindings=("a", "b"))
        diff = diff_definitions(_definition(), _definition([theirs_section]))
        summary = diff.entries[0].theirs
        assert summary == "timeline · 2 bindings"

    def test_a_single_binding_summary_is_not_pluralised(self) -> None:
        diff = diff_definitions(_definition(), _definition([_section("s", bindings=("only",))]))
        assert diff.entries[0].theirs.endswith("1 binding")

    def test_the_label_prefers_the_authored_title(self) -> None:
        section = _section("timeline", title="Career timeline")
        diff = diff_definitions(_definition(), _definition([section]))
        assert diff.entries[0].label == "Career timeline"

    def test_the_label_falls_back_to_component_then_key(self) -> None:
        diff = diff_definitions(_definition(), _definition([_section("t", component="timeline")]))
        assert diff.entries[0].label == "timeline"
        bare = diff_definitions(_definition(), _definition([{"id": "t", "bindings": []}]))
        assert bare.entries[0].label == "t"


class TestRule3Bindings:
    def test_an_added_field_is_its_own_binding_entry(self) -> None:
        mine = _definition([_section(bindings=("name",))])
        theirs = _definition([_section(bindings=("name", "nickname"))])
        entries = _kinds(diff_definitions(mine, theirs), KIND_BINDING)
        assert len(entries) == 1
        assert (entries[0].change, entries[0].label) == (CHANGE_ADDED, "nickname")
        assert entries[0].section == "hero"

    def test_a_removed_field_is_reported_against_the_tenant(self) -> None:
        mine = _definition([_section(bindings=("name", "alias"))])
        theirs = _definition([_section(bindings=("name",))])
        entries = _kinds(diff_definitions(mine, theirs), KIND_BINDING)
        assert [(e.change, e.label, e.mine) for e in entries] == [
            (CHANGE_REMOVED, "alias", "alias")
        ]

    def test_a_pure_reorder_is_exactly_one_entry(self) -> None:
        """Order is meaningful (it is display order) but the author changed ONE
        thing; N move entries would misdescribe the act."""
        mine = _definition([_section(bindings=("a", "b", "c"))])
        theirs = _definition([_section(bindings=("c", "b", "a"))])
        entries = _kinds(diff_definitions(mine, theirs), KIND_BINDING)
        assert len(entries) == 1
        assert entries[0].change == CHANGE_CHANGED
        assert entries[0].label == "bindings"
        assert entries[0].theirs == "c, b, a"
        assert entries[0].mine == "a, b, c"

    def test_a_set_change_does_not_also_report_a_reorder(self) -> None:
        """Both would be true, but "you also reordered them" is noise beside an
        added and a removed field."""
        mine = _definition([_section(bindings=("a", "b"))])
        theirs = _definition([_section(bindings=("c", "a"))])
        entries = _kinds(diff_definitions(mine, theirs), KIND_BINDING)
        assert {e.change for e in entries} == {CHANGE_ADDED, CHANGE_REMOVED}

    def test_bindings_are_never_reported_as_an_option(self) -> None:
        mine = _definition([_section(bindings=("a",))])
        theirs = _definition([_section(bindings=("a", "b"))])
        paths = {entry.path for entry in _kinds(diff_definitions(mine, theirs), KIND_OPTION)}
        assert not any("bindings" in path for path in paths)


class TestRule4LeafOptions:
    def test_a_nested_object_is_walked_to_its_leaves(self) -> None:
        mine = _definition([_section(placement={"group": "main", "order": 1})])
        theirs = _definition([_section(placement={"group": "sidebar", "order": 1})])
        diff = diff_definitions(mine, theirs)
        entry = _by_path(diff)["sections.0.placement.group"]
        assert (entry.kind, entry.change) == (KIND_OPTION, CHANGE_CHANGED)
        assert (entry.theirs, entry.mine) == ("sidebar", "main")
        # ``order`` agreed, so it is absent — a differ that listed it would make
        # the reader hunt for the one line that matters.
        assert "sections.0.placement.order" not in _by_path(diff)

    def test_the_label_is_the_leaf_key_not_the_path(self) -> None:
        mine = _definition([_section(placement={"group": "main"})])
        theirs = _definition([_section(placement={"group": "side"})])
        assert diff_definitions(mine, theirs).entries[0].label == "group"

    def test_a_root_option_carries_no_section(self) -> None:
        diff = diff_definitions(_definition(), _definition(schemaVersion="1.1.0"))
        entry = diff.entries[0]
        assert entry.section == ""
        assert entry.path == "schemaVersion"
        assert "section" not in entry.to_dict()

    def test_object_lists_at_the_root_are_matched_by_id(self) -> None:
        """``actions`` and ``groups`` get sections' treatment for sections' reason."""
        mine = _definition(actions=[{"id": "edit", "label": "Edit"}, {"id": "del", "label": "X"}])
        theirs = _definition(actions=[{"id": "del", "label": "X"}, {"id": "edit", "label": "Edit"}])
        assert diff_definitions(mine, theirs).is_empty

    def test_a_changed_leaf_inside_an_object_list_is_addressed_by_id(self) -> None:
        mine = _definition(actions=[{"id": "edit", "label": "Edit"}])
        theirs = _definition(actions=[{"id": "edit", "label": "Modify"}])
        entry = diff_definitions(mine, theirs).entries[0]
        assert entry.path == "actions.edit.label"
        assert (entry.theirs, entry.mine) == ("Modify", "Edit")

    def test_a_scalar_list_is_one_leaf_because_its_order_is_its_meaning(self) -> None:
        mine = _definition([_section(tags=["a", "b"])])
        theirs = _definition([_section(tags=["b", "a"])])
        entries = diff_definitions(mine, theirs).entries
        assert len(entries) == 1
        assert entries[0].path == "sections.0.tags"

    def test_the_path_uses_the_tenants_index_not_the_upstream_one(self) -> None:
        """The reader is looking at their own editor; an upstream index would
        address a control they do not have."""
        mine = _definition([_section("a", component="x"), _section("hero", component="old")])
        theirs = _definition([_section("hero", component="new"), _section("a", component="x")])
        entry = _by_path(diff_definitions(mine, theirs))["sections.1.component"]
        assert entry.section == "hero"


class TestAbsentVersusNull:
    def test_an_absent_option_and_a_null_option_render_differently(self) -> None:
        """Otherwise "this was removed" and "this was set to nothing" look the same."""
        removed = diff_definitions(
            _definition([_section(density="compact")]), _definition([_section()])
        )
        nulled = diff_definitions(
            _definition([_section(density="compact")]), _definition([_section(density=None)])
        )
        removed_entry = _by_path(removed)["sections.0.density"]
        nulled_entry = _by_path(nulled)["sections.0.density"]
        assert (removed_entry.change, removed_entry.theirs) == (CHANGE_REMOVED, None)
        assert (nulled_entry.change, nulled_entry.theirs) == (CHANGE_CHANGED, "null")

    def test_an_addition_ships_no_yours_half(self) -> None:
        diff = diff_definitions(_definition([_section()]), _definition([_section(density="airy")]))
        entry = _by_path(diff)["sections.0.density"]
        assert entry.mine is None
        assert "mine" not in entry.to_dict()


class TestRenderValue:
    def test_booleans_render_as_lowercase_literals(self) -> None:
        """Checked before the int branch — bool is an int, and "True" is a spelling
        no author recognises."""
        assert render_value(True) == "true"
        assert render_value(False) == "false"

    def test_none_renders_as_the_null_literal(self) -> None:
        assert render_value(None) == "null"

    def test_numbers_and_strings_pass_through(self) -> None:
        assert render_value(3) == "3"
        assert render_value(1.5) == "1.5"
        assert render_value("main") == "main"

    def test_scalar_lists_join(self) -> None:
        assert render_value(["a", 1, True]) == "a, 1, true"

    def test_long_values_are_truncated_with_an_ellipsis(self) -> None:
        rendered = render_value("x" * (MAX_RENDERED_LENGTH * 2))
        assert len(rendered) == MAX_RENDERED_LENGTH
        assert rendered.endswith("…")

    def test_an_empty_dict_is_a_leaf(self) -> None:
        assert render_value({}) == "{}"


class TestOrdering:
    def test_entries_are_grouped_by_section_then_kind(self) -> None:
        """Within a section: the section line, then bindings, then options — the order
        an author edits them in.

        The fixture is built so the UNSORTED emission order differs from the required
        one: ``_diff_sections`` walks common sections before it appends the added one,
        and it emits each section's bindings before its options, so a document whose
        section ids sort the other way round is what makes the sort load-bearing.
        Deleting ``entries.sort(...)`` used to leave this row green (mutation-proved),
        because the natural order already matched.
        """
        mine = _definition([_section("hero", component="old", bindings=("a",))])
        theirs = _definition(
            [_section("hero", component="new", bindings=("a", "b")), _section("extra", bindings=())]
        )
        diff = diff_definitions(mine, theirs)
        assert [(e.section, e.kind) for e in diff.entries] == [
            ("extra", KIND_SECTION),
            ("hero", KIND_BINDING),
            ("hero", KIND_OPTION),
        ]

    def test_a_section_added_LATE_still_sorts_before_an_earlier_section_id(self) -> None:
        """The mutation-catching row: unsorted, the added section is emitted FIRST (the
        add pass runs before the common-section walk) while its id sorts LAST."""
        mine = _definition([_section("alpha", component="old", bindings=("a",))])
        theirs = _definition(
            [_section("alpha", component="new", bindings=("a",)), _section("zulu", bindings=())]
        )
        diff = diff_definitions(mine, theirs)
        assert [(e.section, e.kind) for e in diff.entries] == [
            ("alpha", KIND_OPTION),
            ("zulu", KIND_SECTION),
        ]

    def test_the_order_is_stable_across_runs(self) -> None:
        """Two runs over the same input, which a deterministic function cannot fail —
        this row is about the CONTRACT (the client renders in the order it receives),
        and the row above is what actually holds the sort."""
        mine = _definition([_section("hero", bindings=("a", "b"), placement={"group": "g"})])
        theirs = _definition([_section("hero", bindings=("b", "a"), placement={"group": "h"})])
        first = [e.path for e in diff_definitions(mine, theirs).entries]
        second = [e.path for e in diff_definitions(mine, theirs).entries]
        assert first == second

"""The three-way lattice, and the four decisions that make it safe.

Template diff (``base → target``, what the author changed) and tenant drift
(``base → theirs``, what the tenant changed) are orthogonal, and conflating them is
the classic error. These tests pin the lattice itself plus the four judgement calls
in :mod:`domain.reconcile`: governed-path scoping, key normalisation, identity-keyed
list matching, and unobservable-is-not-unchanged.

Validates: prerequisite 3
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.reconcile import (
    ChangeKind,
    Verdict,
    diff_documents,
    is_layout_path,
    leaf_paths,
    normalize_document,
    reconcile,
    set_leaves,
    tenant_layout,
    unwrap_envelope,
)


class TestTheLattice:
    """One row of the design's table per test. The table IS the specification."""

    def test_neither_side_moved_is_nothing_to_do(self) -> None:
        result = reconcile({"a": 1}, {"a": 1}, {"a": 1})
        assert result.verdicts["a"] == Verdict.UNCHANGED.value
        assert result.conflicts == ()
        assert result.is_noop

    def test_only_the_author_moved_is_apply(self) -> None:
        result = reconcile({"a": 1}, {"a": 1}, {"a": 2})
        assert result.verdicts["a"] == Verdict.APPLY.value
        assert result.template_changes[0].after == 2
        assert result.tenant_drift == ()
        assert not result.is_noop

    def test_only_the_tenant_moved_is_kept_silently(self) -> None:
        """**Not a conflict.** A tenant edit to a field the author did not touch is a
        correct, silent outcome, and surfacing it as a conflict would ask a user to
        adjudicate a collision that does not exist."""
        result = reconcile({"a": 1}, {"a": 99}, {"a": 1})
        assert result.verdicts["a"] == Verdict.KEEP_TENANT.value
        assert result.conflicts == ()
        assert result.has_drift

    def test_both_moved_to_the_same_value_is_converged(self) -> None:
        result = reconcile({"a": 1}, {"a": 2}, {"a": 2})
        assert result.verdicts["a"] == Verdict.CONVERGED.value
        assert result.converged == ("a",)
        assert result.conflicts == ()
        # Reported so a reviewer can see the update is smaller than the raw diff.
        assert result.is_noop

    def test_both_moved_differently_is_a_conflict(self) -> None:
        result = reconcile({"a": 1}, {"a": 3}, {"a": 2})
        assert result.verdicts["a"] == Verdict.CONFLICT.value
        assert result.blocked
        conflict = result.conflicts[0]
        # All three values travel, because a user choosing between take_theirs and
        # keep_mine is choosing between two specific values.
        assert (conflict.base, conflict.theirs, conflict.target) == (1, 3, 2)

    def test_a_conflict_on_one_field_does_not_block_the_others(self) -> None:
        result = reconcile({"a": 1, "b": 1}, {"a": 3, "b": 1}, {"a": 2, "b": 2})
        assert result.verdicts["a"] == Verdict.CONFLICT.value
        assert result.verdicts["b"] == Verdict.APPLY.value


class TestGovernedPathScoping:
    """The comparison is scoped to what the template governs (decision 1)."""

    def test_a_destination_field_the_template_never_sent_is_not_drift(self) -> None:
        """A naive diff reports the destination's whole representation as drift.

        Ids, statuses, defaults it filled in — none of it is the tenant's doing, and
        all of it would drown the real signal.
        """
        result = reconcile(
            {"name": "x"},
            {"name": "x", "pipeline_id": "pl-1", "status": "deployed", "node_count": 3},
            {"name": "x"},
        )
        assert result.tenant_drift == ()
        assert result.verdicts == {"name": Verdict.UNCHANGED.value}

    def test_server_owned_leaves_are_never_compared(self) -> None:
        """Even when the create payload contains one.

        ``templates`` sends nothing here that it should compare — a timestamp or a
        revision counter differs by construction, and comparing it produces drift on
        every resource forever from a field the tenant cannot see.
        """
        result = reconcile(
            {"a": 1, "updated_at": "2026-01-01T00:00:00Z", "current_version": 1},
            {"a": 1, "updated_at": "2026-07-31T00:00:00Z", "current_version": 4},
            {"a": 1, "updated_at": "2026-01-01T00:00:00Z", "current_version": 1},
        )
        assert result.tenant_drift == ()
        assert "updated_at" not in result.verdicts
        assert "current_version" not in result.verdicts

    def test_a_field_only_the_target_adds_is_governed(self) -> None:
        """The author adding a field is the commonest update there is."""
        result = reconcile({"a": 1}, {"a": 1}, {"a": 1, "b": 2})
        assert result.verdicts["b"] == Verdict.APPLY.value
        assert result.template_changes[0].kind == ChangeKind.ADDED.value

    def test_root_template_lineage_is_not_governed(self) -> None:
        """``template_id``/``template_version`` are engine-injected lineage.

        The pipelines GET echoes them as ``source_template_*``, so governing them made
        every pipeline upgrade report ``template_version`` as unobservable — which
        withheld ``merge`` on every pipeline conflict and stopped the upgrade baseline
        from ever advancing.
        """
        result = reconcile(
            {"name": "x", "template_id": "t", "template_version": "1.0.0"},
            {"name": "x", "source_template_id": "t", "source_template_version": "1.0.0"},
            {"name": "x", "template_id": "t", "template_version": "1.1.0"},
        )
        assert result.unobservable == ()
        assert result.template_changes == ()
        assert "template_version" not in result.verdicts

    def test_a_nested_template_id_is_still_author_content(self) -> None:
        """Only the ROOT lineage paths are excluded; a node's own setting stays governed."""
        result = reconcile(
            {"configuration": {"template_id": "a"}},
            {"configuration": {"template_id": "a"}},
            {"configuration": {"template_id": "b"}},
        )
        assert result.verdicts["configuration.template_id"] == Verdict.APPLY.value


class TestKeyNormalisation:
    """The two sides do not speak the same case (decision 2)."""

    def test_camel_and_snake_spellings_of_one_field_are_the_same_field(self) -> None:
        """Compared verbatim, every multi-word field on every resource reads as drift."""
        result = reconcile(
            {"configuration": {"settings": {"auto_start": True}}},
            {"configuration": {"settings": {"autoStart": True}}},
            {"configuration": {"settings": {"auto_start": True}}},
        )
        assert result.tenant_drift == ()

    def test_a_real_camel_case_change_is_still_detected(self) -> None:
        """Normalisation must not flatten values, only keys."""
        result = reconcile(
            {"configuration": {"settings": {"auto_start": True}}},
            {"configuration": {"settings": {"autoStart": False}}},
            {"configuration": {"settings": {"auto_start": True}}},
        )
        assert [c.path for c in result.tenant_drift] == ["configuration.settings.auto_start"]

    def test_normalise_leaves_values_alone(self) -> None:
        assert normalize_document({"aB": {"cD": "keepMe"}}) == {"a_b": {"c_d": "keepMe"}}

    def test_the_response_envelope_is_stripped(self) -> None:
        """Otherwise ``meta.request_id`` is a changed field on every comparison."""
        assert unwrap_envelope({"data": {"a": 1}, "meta": {"requestId": "r"}}) == {"a": 1}
        assert unwrap_envelope({"a": 1}) == {"a": 1}

    def test_reconcile_unwraps_what_observe_returns(self) -> None:
        result = reconcile({"a": 1}, {"data": {"a": 2}, "meta": {"requestId": "r"}}, {"a": 1})
        assert result.verdicts["a"] == Verdict.KEEP_TENANT.value


class TestIdentityKeyedLists:
    """Lists are matched by identity where the items have one (decision 3)."""

    def test_inserting_an_item_does_not_report_every_later_item_as_changed(self) -> None:
        """Positional diffing turns one insertion into N changes.

        The resulting conflicts would be entirely an artifact of the diff, which is
        the worst kind: they look like real collisions and cannot be resolved.
        """
        base = {"nodes": [{"instance_id": "b", "alias": "second"}]}
        target = {
            "nodes": [
                {"instance_id": "a", "alias": "first"},
                {"instance_id": "b", "alias": "second"},
            ]
        }
        changes = diff_documents(base, target)
        assert [c.path for c in changes] == [
            "nodes.instance_id=a.alias",
            "nodes.instance_id=a.instance_id",
        ]

    def test_a_changed_item_is_addressed_by_its_identity(self) -> None:
        base = {"fields": [{"field_id": "f1", "type": "string"}]}
        theirs = {"fields": [{"field_id": "f1", "type": "number"}]}
        result = reconcile(base, theirs, base)
        assert [c.path for c in result.tenant_drift] == ["fields.field_id=f1.type"]

    def test_a_list_of_scalars_is_one_leaf_not_one_per_index(self) -> None:
        """Order carries meaning in a tag list; per-index paths would report a
        reorder as several unrelated changes with no way to see they were one."""
        assert leaf_paths({"tags": ["a", "b"]}) == {"tags": ["a", "b"]}

    def test_items_with_no_identity_fall_back_to_position(self) -> None:
        paths = leaf_paths({"rows": [{"x": 1}, {"x": 2}]})
        assert set(paths) == {"rows.[0].x", "rows.[1].x"}

    def test_empty_containers_are_leaves(self) -> None:
        """Otherwise clearing a list is invisible: no leaf path, so no change."""
        assert leaf_paths({"nodes": [], "settings": {}}) == {"nodes": [], "settings": {}}

    def test_a_base_path_the_destination_did_not_return_is_not_claimed_as_drift(self) -> None:
        """A tenant clearing a list and a route not echoing it look identical.

        So neither is asserted. It costs nothing for correctness — the author is not
        writing there, so the update will not touch it — and it is why the planner
        does not rely on structure alone for "did this drift at all": that question is
        answered by the coarse timestamp/revision verdict, and this answers *which
        fields* where it can.
        """
        result = reconcile({"nodes": [{"id": "n"}]}, {"nodes": []}, {"nodes": [{"id": "n"}]})
        assert result.tenant_drift == ()
        assert result.conflicts == ()
        # And where the author IS writing there, it is unmergeable rather than guessed.
        touched = reconcile(
            {"nodes": [{"id": "n", "a": 1}]}, {"nodes": []}, {"nodes": [{"id": "n", "a": 2}]}
        )
        assert touched.mergeable is False


class TestUnobservableIsNotUnchanged:
    """The honest half (decision 4).

    ``GET`` on a destination does not necessarily round-trip what ``POST`` accepted —
    a prompt's body lives behind its draft route, not on the item. Treating a field
    that simply was not echoed as "the tenant left it alone" would let a merge
    overwrite an edit nobody looked at.
    """

    def test_an_author_change_to_an_unechoed_path_is_unobservable(self) -> None:
        result = reconcile({"body": "old"}, {"name": "p"}, {"body": "new"})
        assert result.unobservable == ("body",)
        assert result.verdicts["body"] == Verdict.UNOBSERVABLE.value
        assert result.mergeable is False

    def test_a_path_the_author_adds_is_applied_not_called_unobservable(self) -> None:
        """It is absent from ``theirs`` *because it is new*, which is not ambiguity.

        Calling it unobservable would make every additive update unmergeable — the
        exact class the design calls safe by construction, and the whole of stage 1.
        """
        result = reconcile({"a": 1}, {"a": 1}, {"a": 1, "b": 2})
        assert result.unobservable == ()
        assert result.mergeable is True
        assert result.verdicts["b"] == Verdict.APPLY.value

    def test_a_path_both_sides_added_independently_can_still_conflict(self) -> None:
        """Absent from the base, present in both — so both "moved", and differently."""
        result = reconcile({"a": 1}, {"a": 1, "b": 9}, {"a": 1, "b": 2})
        assert result.verdicts["b"] == Verdict.CONFLICT.value

    def test_an_unechoed_path_the_author_did_not_touch_is_not_reported(self) -> None:
        """It is not part of this update, so it is not a finding."""
        result = reconcile({"body": "same"}, {"name": "p"}, {"body": "same"})
        assert result.unobservable == ()
        assert result.mergeable is True

    def test_a_resource_that_could_not_be_read_is_not_mergeable(self) -> None:
        """ "We could not look" and "nothing changed" are the two readings a merge
        must never confuse — so a failed observe reports every author-touched path as
        unobservable rather than reporting no drift."""
        result = reconcile({"a": 1}, None, {"a": 2}, observed=False)
        assert result.mergeable is False
        assert result.unobservable == ("a",)
        assert result.tenant_drift == ()

    def test_an_unobservable_path_is_never_a_conflict(self) -> None:
        """A conflict asserts that both sides moved. Unobservable asserts that one
        side is unknown — presenting it as a conflict would offer a user a choice
        between a value and a blank."""
        result = reconcile({"a": 1}, {"b": 2}, {"a": 2}, observed=True)
        assert result.conflicts == ()
        assert result.unobservable == ("a",)


class TestRealisticShapes:
    def test_a_pipeline_author_adding_a_node_beside_a_tenant_rename(self) -> None:
        """The case the whole design exists for: both sides changed, no collision.

        The author added a node; the tenant renamed a different one. A verb-level
        planner ("update the resource") loses the rename; the lattice keeps it.
        """
        base = {
            "name": "review",
            "configuration": {
                "nodes": [{"instance_id": "n1", "alias": "analyze"}],
                "edges": [],
                "settings": {"auto_start": True},
            },
        }
        theirs = {
            "data": {
                "pipelineId": "pl-1",
                "name": "review",
                "currentVersion": 3,
                "configuration": {
                    "nodes": [{"instanceId": "n1", "alias": "myAnalyze"}],
                    "edges": [],
                    "settings": {"autoStart": True},
                },
            }
        }
        target = {
            "name": "review",
            "configuration": {
                "nodes": [
                    {"instance_id": "n1", "alias": "analyze"},
                    {"instance_id": "n2", "alias": "notify"},
                ],
                "edges": [],
                "settings": {"auto_start": True},
            },
        }
        result = reconcile(base, theirs, target)
        assert result.conflicts == ()
        assert result.mergeable
        drift_paths = [c.path for c in result.tenant_drift]
        assert drift_paths == ["configuration.nodes.instance_id=n1.alias"]
        assert result.verdicts["configuration.nodes.instance_id=n1.alias"] == (
            Verdict.KEEP_TENANT.value
        )
        assert result.verdicts["configuration.nodes.instance_id=n2.alias"] == Verdict.APPLY.value

    def test_the_same_field_edited_by_both_is_the_conflict_that_parks(self) -> None:
        base = {"configuration": {"settings": {"timeout": 30}}}
        theirs = {"data": {"configuration": {"settings": {"timeout": 300}}}}
        target = {"configuration": {"settings": {"timeout": 60}}}
        result = reconcile(base, theirs, target)
        assert result.blocked
        assert result.conflicts[0].path == "configuration.settings.timeout"
        assert result.conflicts[0].theirs == 300
        assert result.conflicts[0].target == 60


class TestWritingLeavesBack:
    """The write half of the addressing, for `merge`.

    A merge applies the author's non-conflicting changes and keeps the tenant's value on
    the fields the two collided over — which means writing `theirs` back onto exactly the
    conflicting paths of a body that is otherwise the target.
    """

    def test_it_writes_where_leaf_paths_reads(self) -> None:
        """The property that makes the pair trustworthy: whatever `leaf_paths` can
        address, `set_leaves` can write, with no path parsing in between."""
        doc = {
            "configuration": {
                "settings": {"autoStart": True, "timeout": 60},
                "nodes": [{"instanceId": "n1", "alias": "analyze"}],
            },
            "tags": ["a", "b"],
        }
        for path in leaf_paths(normalize_document(doc)):
            rewritten = set_leaves(doc, {path: "SENTINEL"})
            assert "SENTINEL" in json.dumps(rewritten), path

    def test_a_camel_case_key_is_matched_but_written_back_in_its_own_case(self) -> None:
        """The document is a destination payload in whatever case the author wrote; the
        paths come from the normalised comparison space. Rewriting the key would send the
        destination a field it does not have."""
        out = set_leaves({"autoStart": True}, {"auto_start": False})
        assert out == {"autoStart": False}

    def test_a_list_item_is_addressed_by_identity_not_position(self) -> None:
        doc = {
            "nodes": [{"instance_id": "a", "alias": "one"}, {"instance_id": "b", "alias": "two"}]
        }
        out = set_leaves(doc, {"nodes.instance_id=b.alias": "kept"})
        assert out["nodes"][0]["alias"] == "one"
        assert out["nodes"][1]["alias"] == "kept"

    def test_a_list_of_scalars_is_replaced_whole(self) -> None:
        assert set_leaves({"tags": ["a"]}, {"tags": ["x", "y"]}) == {"tags": ["x", "y"]}

    def test_a_path_the_document_does_not_have_is_not_written(self) -> None:
        """Correct for the one caller: a conflict exists on both sides by definition, so
        a missing path means the caller is confused and inventing the key would send the
        destination something the target never contained."""
        assert set_leaves({"a": 1}, {"b": 2}) == {"a": 1}

    def test_nothing_to_write_returns_the_document_untouched(self) -> None:
        doc = {"a": 1}
        assert set_leaves(doc, {}) is doc

    def test_the_input_is_not_mutated(self) -> None:
        doc = {"configuration": {"settings": {"timeout": 60}}}
        set_leaves(doc, {"configuration.settings.timeout": 300})
        assert doc["configuration"]["settings"]["timeout"] == 60

    def test_a_merge_keeps_the_tenants_value_and_takes_the_rest(self) -> None:
        """The whole point, end to end over the reconcile's own output."""
        base = {"configuration": {"settings": {"timeout": 30, "retries": 1}}}
        theirs = {"data": {"configuration": {"settings": {"timeout": 300, "retries": 1}}}}
        target = {"configuration": {"settings": {"timeout": 60, "retries": 5}}}
        result = reconcile(base, theirs, target)
        assert [c.path for c in result.conflicts] == ["configuration.settings.timeout"]

        merged = set_leaves(target, {c.path: c.theirs for c in result.conflicts})
        # The tenant's value survives on the field they both changed…
        assert merged["configuration"]["settings"]["timeout"] == 300
        # …and the author's change lands on the field only they changed.
        assert merged["configuration"]["settings"]["retries"] == 5


class TestDuplicateIdentitiesDoNotShadowEachOther:
    """Two list items sharing an identity used to collapse into one path.

    ``leaf_paths`` writes into a dict, so the second item's leaves overwrote the first's
    and a change to the shadowed item was **invisible to the diff** — the failure class
    this module exists to prevent, because an update that silently declines to report a
    field looks identical to one with nothing to report.
    """

    _DOC = {
        "segments": [
            {"segment_id": "system", "template_body": "first"},
            {"segment_id": "system", "template_body": "second"},
        ]
    }

    def test_both_items_are_addressable(self) -> None:
        paths = leaf_paths(self._DOC)
        bodies = {p: v for p, v in paths.items() if p.endswith("template_body")}
        assert len(bodies) == 2, bodies
        assert set(bodies.values()) == {"first", "second"}

    def test_a_change_to_the_shadowed_item_is_reported(self) -> None:
        after = {
            "segments": [
                {"segment_id": "system", "template_body": "first"},
                {"segment_id": "system", "template_body": "CHANGED"},
            ]
        }
        changes = diff_documents(self._DOC, after)
        assert [c.after for c in changes] == ["CHANGED"], changes

    def test_a_unique_identity_keeps_its_bare_token(self) -> None:
        """The stable addressing that makes reordering a non-event is untouched."""
        paths = leaf_paths({"nodes": [{"instance_id": "n1", "alias": "a"}]})
        assert "nodes.instance_id=n1.alias" in paths

    def test_set_leaves_writes_to_the_same_item_the_diff_addressed(self) -> None:
        """Read and write halves share one token function, so they cannot disagree —
        a merge writing `theirs` to a path the diff addressed differently would write it
        to the wrong item."""
        paths = leaf_paths(self._DOC)
        target = next(p for p, v in paths.items() if v == "second")
        out = set_leaves(self._DOC, {target: "written"})
        assert [seg["template_body"] for seg in out["segments"]] == ["first", "written"]


class TestLayoutIsTheTenants:
    """A canvas node's position is never template content (``is_layout_path``)."""

    @staticmethod
    def _pipeline(positions, timeout=30):
        return {
            "configuration": {
                "nodes": [
                    {"instance_id": iid, "alias": iid, "position": {"x": x, "y": y}}
                    for iid, (x, y) in positions.items()
                ],
                "settings": {"timeout": timeout},
            }
        }

    def test_the_path_rule(self) -> None:
        assert is_layout_path("configuration.nodes.instance_id=n1.position.x")
        assert is_layout_path("nodes.instance_id=n1.position")
        # A field that happens to be called position, anywhere else, is content.
        assert not is_layout_path("configuration.nodes.instance_id=n1.configuration.position")
        assert not is_layout_path("position.x")
        assert not is_layout_path("configuration.settings.timeout")

    def test_a_tenant_rearrangement_is_not_drift(self) -> None:
        base = self._pipeline({"n1": (0, 0), "n2": (280, 0)})
        theirs = self._pipeline({"n1": (40, 900), "n2": (400, 900)})
        result = reconcile(base, theirs, base)
        assert result.tenant_drift == ()
        assert result.is_noop

    def test_a_template_re_spacing_is_not_an_update(self) -> None:
        base = self._pipeline({"n1": (0, 0), "n2": (280, 0)})
        target = self._pipeline({"n1": (0, 0), "n2": (400, 0)})
        result = reconcile(base, base, target)
        assert result.template_changes == ()
        assert result.is_noop

    def test_both_moving_a_node_is_not_a_conflict(self) -> None:
        """The case that used to block an upgrade over layout alone."""
        base = self._pipeline({"n1": (0, 0)}, timeout=30)
        theirs = self._pipeline({"n1": (40, 900)}, timeout=30)
        target = self._pipeline({"n1": (0, 300)}, timeout=60)
        result = reconcile(base, theirs, target)
        assert result.conflicts == ()
        assert [c.path for c in result.template_changes] == ["configuration.settings.timeout"]

    def test_tenant_layout_reads_positions_through_the_envelope(self) -> None:
        theirs = {
            "data": {
                "configuration": {"nodes": [{"instanceId": "n1", "position": {"x": 40, "y": 900}}]}
            }
        }
        assert tenant_layout(theirs) == {
            "configuration.nodes.instance_id=n1.position.x": 40,
            "configuration.nodes.instance_id=n1.position.y": 900,
        }

    def test_tenant_layout_applies_only_to_nodes_the_body_has(self) -> None:
        body = {
            "configuration": {
                "nodes": [
                    {"instanceId": "n1", "position": {"x": 0, "y": 0}},
                    {"instanceId": "n_new", "position": {"x": 560, "y": 0}},
                ]
            }
        }
        theirs = {
            "configuration": {
                "nodes": [
                    {"instanceId": "n1", "position": {"x": 40, "y": 900}},
                    {"instanceId": "n_gone", "position": {"x": 1, "y": 1}},
                ]
            }
        }
        out = set_leaves(body, tenant_layout(theirs))
        assert out["configuration"]["nodes"] == [
            {"instanceId": "n1", "position": {"x": 40, "y": 900}},
            {"instanceId": "n_new", "position": {"x": 560, "y": 0}},
        ]

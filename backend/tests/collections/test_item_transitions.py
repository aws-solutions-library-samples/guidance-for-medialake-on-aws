"""The inclusion transition table, row by row (design: Items). Pure functions, no DynamoDB."""

from __future__ import annotations

import pytest
from domain import item_transitions as t
from domain.models import (
    MANUAL_INCLUSION,
    Inclusion,
    Item,
    ItemKind,
    ItemRef,
    Transition,
    rule_inclusion_id,
)

REF = ItemRef(kind=ItemKind.ASSET, ref_key="ASSET#a1", ref={"kind": "asset", "assetId": "a1"})
DRAFT = t.ItemDraft(
    tenant_id="t",
    collection_id="c",
    ref=REF,
    order_key="a0",
    actor="u1",
    now="2026-01-01T00:00:00Z",
)
NOW = "2026-01-02T00:00:00Z"
R1 = rule_inclusion_id("r1")
R2 = rule_inclusion_id("r2")


def row(*inclusions: str, excluded: bool = False, version: int = 3, seqs=None) -> Item:
    seqs = seqs or {}
    return Item(
        tenant_id="t",
        collection_id="c",
        kind=ItemKind.ASSET,
        ref_key="ASSET#a1",
        inclusions={
            i: (
                Inclusion()
                if i == MANUAL_INCLUSION
                else Inclusion(rule_version=seqs.get(i, (1, 10))[0], seq=seqs.get(i, (1, 10))[1])
            )
            for i in inclusions
        },
        excluded=excluded,
        order_key="a0",
        item_version=version,
        created_by="u0",
        updated_by="u0",
    )


class TestRefValidation:
    def test_kind_must_match_the_key(self):
        with pytest.raises(ValueError):
            ItemRef(kind=ItemKind.ENTITY, ref_key="ASSET#a1")
        with pytest.raises(ValueError):
            ItemRef(kind=ItemKind.ASSET, ref_key="nonsense")

    def test_segment_and_entity(self):
        ItemRef(kind=ItemKind.ASSET_SEGMENT, ref_key="ASEG#a1#T#0#5")
        ItemRef(kind=ItemKind.ENTITY, ref_key="ENTITY#e1")


class TestAddManual:
    def test_no_row_creates_it(self):
        out = t.add_manual(None, DRAFT)
        assert (out.write, out.transition, out.item_version) == ("put", Transition.ADDED, 1)
        assert set(out.item.inclusions) == {MANUAL_INCLUSION}
        assert out.item.order_key == "a0"
        assert out.item.created_by == "u1"

    def test_already_manual_is_a_no_op(self):
        out = t.add_manual(row(MANUAL_INCLUSION), DRAFT)
        assert (out.write, out.transition, out.item_version) == ("none", Transition.NONE, 3)

    def test_present_via_rule_gains_manual_without_a_transition(self):
        out = t.add_manual(row(R1), DRAFT)
        assert (out.write, out.transition, out.item_version) == ("put", Transition.NONE, 4)
        assert set(out.item.inclusions) == {R1, MANUAL_INCLUSION}

    def test_excluded_row_is_restored_by_adding(self):
        out = t.add_manual(row(R1, excluded=True), DRAFT)
        assert (out.write, out.transition) == ("put", Transition.ADDED)
        assert out.item.excluded is False
        assert set(out.item.inclusions) == {R1, MANUAL_INCLUSION}

    def test_keeps_the_existing_order_key(self):
        draft = t.ItemDraft(**{**DRAFT.__dict__, "order_key": "zz"})
        out = t.add_manual(row(R1), draft)
        assert out.item.order_key == "a0"


class TestRemoveManual:
    def test_manual_only_deletes_the_row(self):
        out = t.remove_manual(row(MANUAL_INCLUSION), actor="u", now=NOW)
        assert (out.write, out.transition, out.item_version) == ("delete", Transition.REMOVED, 4)
        assert out.item is None

    def test_manual_plus_rule_keeps_the_row_excluded(self):
        out = t.remove_manual(row(MANUAL_INCLUSION, R1), actor="u", now=NOW)
        assert (out.write, out.transition, out.item_version) == ("put", Transition.REMOVED, 4)
        assert out.item.excluded is True
        assert set(out.item.inclusions) == {R1}

    def test_rule_only_row_is_excluded(self):
        out = t.remove_manual(row(R1), actor="u", now=NOW)
        assert (out.write, out.transition) == ("put", Transition.REMOVED)
        assert out.item.excluded is True

    def test_already_excluded_is_a_no_op(self):
        out = t.remove_manual(row(R1, excluded=True), actor="u", now=NOW)
        assert (out.write, out.transition, out.item_version) == ("none", Transition.NONE, 3)

    def test_absent_row_is_a_no_op(self):
        out = t.remove_manual(None, actor="u", now=NOW)
        assert (out.write, out.transition, out.item_version) == ("none", Transition.NONE, 0)

    def test_exclude_is_the_same_action(self):
        assert t.exclude is t.remove_manual


class TestRuleHit:
    def hit(self, current, *, version=1, seq=10, rule="r1"):
        return t.rule_hit(current, DRAFT, rule_id=rule, rule_version=version, seq=seq)

    def test_no_row_creates_it(self):
        out = self.hit(None)
        assert (out.write, out.transition, out.item_version) == ("put", Transition.ADDED, 1)
        assert out.item.inclusions[R1].seq == 10
        assert out.item.inclusions[R1].rule_version == 1

    def test_newer_seq_replaces(self):
        out = self.hit(row(R1), seq=11)
        assert (out.write, out.transition, out.item_version) == ("put", Transition.NONE, 4)
        assert out.item.inclusions[R1].seq == 11

    def test_older_seq_with_same_version_is_ignored(self):
        out = self.hit(row(R1), seq=9)
        assert (out.write, out.item_version) == ("none", 3)

    def test_equal_seq_and_version_is_ignored(self):
        assert self.hit(row(R1), seq=10).write == "none"

    def test_older_seq_with_newer_rule_version_only_advances_the_version(self):
        out = self.hit(row(R1), version=2, seq=5)
        assert out.write == "put"
        assert out.item.inclusions[R1].seq == 10
        assert out.item.inclusions[R1].rule_version == 2

    def test_equal_seq_newer_version_advances(self):
        out = self.hit(row(R1), version=2, seq=10)
        assert out.item.inclusions[R1].rule_version == 2

    def test_second_rule_adds_without_a_transition(self):
        out = self.hit(row(R1), rule="r2")
        assert out.transition is Transition.NONE
        assert set(out.item.inclusions) == {R1, R2}

    def test_never_clears_excluded(self):
        out = self.hit(row(R1, excluded=True), seq=99)
        assert out.item.excluded is True
        assert out.transition is Transition.NONE

    def test_hit_on_excluded_row_for_another_rule_stays_excluded(self):
        out = self.hit(row(R1, excluded=True), rule="r2")
        assert out.item.excluded is True
        assert out.transition is Transition.NONE


class TestRuleMiss:
    def miss(self, current, *, seq=10, rule="r1"):
        return t.rule_miss(current, rule_id=rule, seq=seq, actor="u", now=NOW)

    def test_last_inclusion_deletes_the_row(self):
        out = self.miss(row(R1))
        assert (out.write, out.transition, out.item_version) == ("delete", Transition.REMOVED, 4)

    def test_another_inclusion_keeps_the_row_and_presence(self):
        out = self.miss(row(R1, R2))
        assert (out.write, out.transition) == ("put", Transition.NONE)
        assert set(out.item.inclusions) == {R2}

    def test_manual_keeps_the_row(self):
        out = self.miss(row(R1, MANUAL_INCLUSION))
        assert (out.write, out.transition) == ("put", Transition.NONE)

    def test_newer_seq_than_the_miss_is_ignored(self):
        out = self.miss(row(R1), seq=9)
        assert (out.write, out.transition, out.item_version) == ("none", Transition.NONE, 3)

    def test_equal_seq_removes(self):
        assert self.miss(row(R1), seq=10).write == "delete"

    def test_excluded_row_without_other_rules_is_deleted_silently(self):
        out = self.miss(row(R1, excluded=True))
        assert (out.write, out.transition) == ("delete", Transition.NONE)

    def test_excluded_row_with_another_rule_stays_excluded(self):
        out = self.miss(row(R1, R2, excluded=True))
        assert (out.write, out.transition) == ("put", Transition.NONE)
        assert out.item.excluded is True

    def test_unknown_rule_and_absent_row_are_no_ops(self):
        assert self.miss(row(R1), rule="other").write == "none"
        assert self.miss(None).write == "none"


class TestRuleSweep:
    def sweep(self, current, below):
        return t.rule_sweep(current, rule_id="r1", below_rule_version=below, actor="u", now=NOW)

    def test_older_version_is_dropped(self):
        out = self.sweep(row(R1, seqs={R1: (1, 10)}), below=2)
        assert (out.write, out.transition) == ("delete", Transition.REMOVED)

    def test_current_version_is_kept(self):
        assert self.sweep(row(R1, seqs={R1: (2, 10)}), below=2).write == "none"

    def test_manual_survives_the_sweep(self):
        out = self.sweep(row(R1, MANUAL_INCLUSION), below=2)
        assert (out.write, out.transition) == ("put", Transition.NONE)
        assert set(out.item.inclusions) == {MANUAL_INCLUSION}


class TestRestore:
    def test_clears_excluded(self):
        out = t.restore(row(R1, excluded=True), actor="u", now=NOW)
        assert (out.write, out.transition, out.item_version) == ("put", Transition.ADDED, 4)
        assert out.item.excluded is False

    def test_not_excluded_is_a_no_op(self):
        assert t.restore(row(R1), actor="u", now=NOW).write == "none"

    def test_absent_is_a_no_op(self):
        assert t.restore(None, actor="u", now=NOW).write == "none"

    def test_excluded_row_with_no_inclusion_is_deleted(self):
        out = t.restore(row(excluded=True), actor="u", now=NOW)
        assert (out.write, out.transition) == ("delete", Transition.NONE)


class TestPurge:
    def test_present_row_is_removed(self):
        out = t.purge(row(R1))
        assert (out.write, out.transition, out.item_version) == ("delete", Transition.REMOVED, 4)

    def test_excluded_row_goes_silently(self):
        assert t.purge(row(R1, excluded=True)).transition is Transition.NONE

    def test_absent_row(self):
        assert t.purge(None).write == "none"


class TestRuleRelease:
    """The rule delete: ``keep`` turns the rule inclusion into a manual one in one write."""

    @staticmethod
    def _row(**kw):
        from domain.models import Inclusion, Item, ItemKind, rule_inclusion_id

        inclusions = {rule_inclusion_id("r1"): Inclusion(rule_version=1, seq=1)}
        inclusions.update(kw.pop("extra", {}))
        return Item(
            tenant_id="t",
            collection_id="c",
            kind=ItemKind.ASSET,
            ref_key="ASSET#a",
            inclusions=inclusions,
            order_key="a0",
            created_by="u",
            updated_by="u",
            **kw,
        )

    def test_keep_adds_manual_and_drops_the_rule(self):
        from domain.item_transitions import rule_release

        out = rule_release(self._row(), rule_id="r1", keep=True, actor="a", now="n")
        assert out.write == "put" and list(out.item.inclusions) == ["manual"]
        assert out.transition.value == "none" and out.item.item_version == 2

    def test_remove_deletes_a_row_left_empty(self):
        from domain.item_transitions import rule_release

        out = rule_release(self._row(), rule_id="r1", keep=False, actor="a", now="n")
        assert out.write == "delete" and out.transition.value == "removed"

    def test_remove_keeps_a_row_another_inclusion_holds(self):
        from domain.item_transitions import rule_release
        from domain.models import Inclusion

        row = self._row(extra={"rule:r2": Inclusion(rule_version=1, seq=1)})
        out = rule_release(row, rule_id="r1", keep=False, actor="a", now="n")
        assert out.write == "put" and list(out.item.inclusions) == ["rule:r2"]

    def test_an_excluded_item_is_not_made_manual(self):
        from domain.item_transitions import rule_release

        out = rule_release(self._row(excluded=True), rule_id="r1", keep=True, actor="a", now="n")
        assert out.write == "delete"

    def test_nothing_to_release_is_a_no_op(self):
        from domain.item_transitions import rule_release

        assert rule_release(None, rule_id="r1", keep=True, actor="a", now="n").write == "none"
        assert (
            rule_release(self._row(), rule_id="r9", keep=True, actor="a", now="n").write == "none"
        )

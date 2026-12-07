"""Erasure step ordering and resumption.

The ordering rule is the whole test.

Erasure derives what to do from the **rollup ledger**: which assets to redact, which
runs produced artifacts. Delete the ledger before reading it and every subsequent
step finds nothing to do — and then writes a completion record saying so. That
failure is invisible: no error, no partial state, just an audit record asserting an
erasure that did not happen. It is the worst outcome available in this feature, and
the only thing preventing it is that ``ROLLUPS`` runs after its readers.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

import pytest  # noqa: E402
from workers.erasure import steps  # noqa: E402


class TestOrdering:
    def test_every_ledger_reader_runs_before_the_ledger_is_deleted(self):
        """The load-bearing assertion.

        Lanes, reviews and artifacts are all enumerated FROM the ledger. If
        ``ROLLUPS`` ran first they would each find an empty list, do nothing, and
        report success — an erasure that redacted no lanes and deleted no crops while
        writing a completion record claiming otherwise.
        """
        rollups_at = steps.ORDER.index(steps.ROLLUPS)
        for reader in steps.LEDGER_READERS:
            assert steps.ORDER.index(reader) < rollups_at, (
                f"{reader} reads the ledger and must run before ROLLUPS deletes it"
            )

    def test_enumerate_is_first(self):
        """Reads only, and everything downstream is derived from it."""
        assert steps.ORDER[0] == steps.ENUMERATE

    def test_complete_is_last(self):
        """The completion record's presence has to mean what it says."""
        assert steps.ORDER[-1] == steps.COMPLETE

    def test_faces_precede_crops(self):
        """The vector is the stronger obligation and the one whose absence a later
        step cannot compensate for; the crop is an image on a bucket."""
        assert steps.ORDER.index(steps.FACES) < steps.ORDER.index(steps.CROPS)

    def test_evidence_runs_before_rollups_and_before_the_entity_row(self):
        """Evidence rows are identity-surface state
        and must be gone before the walk deletes the aggregates and the row —
        an erasure that removes the entity but leaves an EVPTR# resolving to it
        has not erased the binding a recognizer would use to re-identify."""
        evidence_at = steps.ORDER.index(steps.EVIDENCE)
        assert evidence_at < steps.ORDER.index(steps.ROLLUPS)
        assert evidence_at < steps.ORDER.index(steps.CORE)

    def test_evidence_is_not_a_ledger_reader(self):
        """It reads only its own prefix, so it may move freely relative to
        ROLLUPS without touching the LEDGER_READERS invariant — asserted so a
        future reordering knows the constraint it does NOT have to preserve."""
        assert steps.EVIDENCE not in steps.LEDGER_READERS

    def test_entity_row_goes_after_everything_that_needs_it(self):
        """The entity row is soft-deleted at the end. Removing it early would not
        break the key paths (they are all prefix reads), but it would make an
        interrupted erasure look finished in every UI while its faces, lanes and
        crops were still there."""
        entity_at = steps.ORDER.index(steps.CORE)
        for step in (steps.FACES, steps.CROPS, steps.LANES, steps.ROLLUPS, steps.RELATIONSHIPS):
            assert steps.ORDER.index(step) < entity_at, step

    def test_presentation_art_is_erased_before_the_entity_row(self):
        """The poster is an image OF the person and must not outlive the erasure.

        Placed next to CROPS because both are images of this identity in object
        storage, and before ENTITY for the same reason as everything else: an
        interrupted erasure must not look finished while a portrait is still
        served.
        """
        art_at = steps.ORDER.index(steps.ART)
        assert art_at < steps.ORDER.index(steps.CORE)
        assert steps.ART not in steps.LEDGER_READERS

    def test_the_partition_goes_before_projections_and_core_goes_last(self):
        """No Activity row may be left to be indexed after its documents are deleted,
        and CORE stays (purging) until everything else is gone."""
        order = steps.ORDER
        assert order.index(steps.RELATIONSHIPS) < order.index(steps.PARTITION)
        assert order.index(steps.PARTITION) < order.index(steps.PROJECTIONS)
        assert order.index(steps.PROJECTIONS) < order.index(steps.CORE)
        assert order[-2:] == (steps.CORE, steps.COMPLETE)

    def test_order_has_no_duplicates(self):
        assert len(steps.ORDER) == len(set(steps.ORDER))

    def test_ledger_readers_are_all_real_steps(self):
        """Guards against a step being renamed and the ordering assertion silently
        checking a name nothing uses."""
        assert set(steps.ORDER) >= steps.LEDGER_READERS


class TestResumption:
    def test_nothing_done_runs_everything(self):
        assert steps.remaining_steps(None) == list(steps.ORDER)
        assert steps.remaining_steps([]) == list(steps.ORDER)

    def test_resumes_at_the_failed_step_in_order(self):
        """Resumption picks up at the first step ORDER has not recorded as done.

        The expected next step is derived from ``ORDER`` rather than named, so
        inserting a step into the walk does not make this assertion stale — which
        it did once, when ``ART`` landed between ``CROPS`` and ``EVIDENCE``.
        """
        completed = [steps.ENUMERATE, steps.FACES, steps.CROPS]
        remaining = steps.remaining_steps(completed)
        expected = [s for s in steps.ORDER if s not in completed]
        assert remaining[0] == expected[0]
        assert remaining == expected

    def test_resumption_preserves_order_even_with_an_odd_checkpoint(self):
        """A checkpoint is a set, so it cannot reorder anything — the ORDER tuple is
        the only thing that decides sequence. Asserted because a set-based
        "remaining" that lost the order would run ROLLUPS before LANES."""
        completed = [steps.CROPS, steps.ENUMERATE]
        remaining = steps.remaining_steps(completed)
        assert remaining.index(steps.LANES) < remaining.index(steps.ROLLUPS)

    def test_unknown_checkpoint_entries_are_ignored(self):
        """A record written by an older version of the worker must not skip steps it
        does not recognise, nor crash the resume."""
        assert steps.remaining_steps(["some-retired-step"]) == list(steps.ORDER)

    def test_completion_is_detected(self):
        assert steps.is_complete(list(steps.ORDER)) is True
        assert steps.is_complete([steps.ENUMERATE, steps.FACES]) is False

    def test_a_finished_erasure_has_nothing_left(self):
        assert steps.remaining_steps(list(steps.ORDER)) == []


@pytest.mark.parametrize("step", list(steps.ORDER))
def test_every_step_is_a_nonempty_slug(step):
    """Steps are persisted on the completion record, so they are a wire format."""
    assert step and step.islower() and " " not in step


def test_voice_vectors_are_deleted_before_the_evidence_rows():
    """the voice rows are the only path to the vectors."""
    assert steps.ORDER.index(steps.VOICE) < steps.ORDER.index(steps.EVIDENCE)

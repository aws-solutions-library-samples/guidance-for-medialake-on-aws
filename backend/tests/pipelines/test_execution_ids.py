"""Execution ids — every trigger kind embeds the pipeline; the kind stays visible.

Pins the property the ids exist for: a reader holding any execution id can see
which pipeline ran and how it was started, without a lookup. And the constraint
that makes that safe: the longest form fits Step Functions' 80-char name limit.
"""

from __future__ import annotations

import re
import uuid

from domain.execution_ids import (
    MANUAL,
    RERUN,
    event_execution_id,
    manual_execution_id,
    rerun_execution_id,
    trigger_kind,
)

PIPELINE = str(uuid.uuid4())
SFN_NAME_LIMIT = 80


class TestEveryKindEmbedsThePipeline:
    def test_event_triggered(self):
        eid = event_execution_id(PIPELINE, {"a": 1})
        assert eid.startswith(f"{PIPELINE}-")
        assert re.fullmatch(rf"{re.escape(PIPELINE)}-[0-9a-f]{{16}}", eid)

    def test_manual(self):
        eid = manual_execution_id(PIPELINE)
        assert eid.startswith(f"{PIPELINE}-{MANUAL}-")

    def test_rerun(self):
        eid = rerun_execution_id(PIPELINE)
        assert eid.startswith(f"{PIPELINE}-{RERUN}-")

    def test_two_manual_runs_never_collide(self):
        assert manual_execution_id(PIPELINE) != manual_execution_id(PIPELINE)


class TestTheEventFormIsDeterministic:
    def test_same_payload_same_id(self):
        assert event_execution_id(PIPELINE, {"a": 1, "b": 2}) == event_execution_id(
            PIPELINE, {"b": 2, "a": 1}
        )

    def test_different_payload_different_id(self):
        assert event_execution_id(PIPELINE, {"a": 1}) != event_execution_id(PIPELINE, {"a": 2})


class TestStepFunctionsNameLimit:
    """The id IS the SFN execution name; a uuid pipeline id is the longest realistic prefix.

    Asserting headroom, not just the limit: the first cut used a full uuid tail
    and landed on exactly 80 — accepted, and one character from failing.
    """

    HEADROOM = 16

    def test_manual_fits_with_headroom(self):
        assert len(manual_execution_id(PIPELINE)) <= SFN_NAME_LIMIT - self.HEADROOM

    def test_rerun_fits_with_headroom(self):
        assert len(rerun_execution_id(PIPELINE)) <= SFN_NAME_LIMIT - self.HEADROOM

    def test_all_three_forms_share_a_16_char_tail(self):
        for eid in (
            event_execution_id(PIPELINE, {}),
            manual_execution_id(PIPELINE),
            rerun_execution_id(PIPELINE),
        ):
            assert re.fullmatch(r"[0-9a-f]{16}", eid.rsplit("-", 1)[1]), eid

    def test_event_fits(self):
        assert len(event_execution_id(PIPELINE, {"x": "y" * 500})) <= SFN_NAME_LIMIT


class TestTriggerKindIsReadable:
    def test_manual_and_rerun_are_named(self):
        assert trigger_kind(manual_execution_id(PIPELINE)) == MANUAL
        assert trigger_kind(rerun_execution_id(PIPELINE)) == RERUN

    def test_event_form_has_no_kind(self):
        assert trigger_kind(event_execution_id(PIPELINE, {})) is None

    def test_old_prefix_only_ids_still_read(self):
        # Rows minted before the pipeline prefix was added.
        assert trigger_kind("manual-4846042f-290f-45c2-afe8-0af36b8ac71b") == MANUAL
        assert trigger_kind("rerun-4846042f-290f-45c2-afe8-0af36b8ac71b") == RERUN

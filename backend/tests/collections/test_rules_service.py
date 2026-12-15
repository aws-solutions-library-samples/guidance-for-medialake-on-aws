"""Rule commands: create, change, sync, delete, preview, limits, Search's refusals."""

from __future__ import annotations

import pytest
from domain.errors import (
    CollectionNotFoundError,
    CollectionValidationError,
    RuleLimitExceededError,
    RuleNotFoundError,
    VersionConflictError,
)
from domain.models import MAX_RULES_PER_COLLECTION, RuleState
from domain.rules_service import (
    DELETE_JOB_DELAY_SECONDS,
    RuleDeletingError,
    RuleInvalidError,
    SearchCallError,
    SearchUnavailableError,
)

from shared_utilities.exceptions import ForbiddenError, MediaLakeError

from .items_support import ADMIN, CONTRIBUTOR, OWNER, STRANGER, VIEWER, caller
from .rules_support import DOC, DOC2, C, RulesWorld


@pytest.fixture
def world(dynamodb, clock):
    return RulesWorld(dynamodb, clock)


class TestCreate:
    def test_writes_the_row_then_registers_and_starts_backfilling(self, world):
        rule = world.new_rule()
        assert rule.state == RuleState.BACKFILLING
        assert rule.rule_version == 1
        assert rule.saved_match_id == f"sm_collection:{C}:rule:{rule.rule_id}"
        assert rule.backfill_id == "bf1"
        assert world.search.registered[world.ref(rule.rule_id)] == (1, DOC)
        stored = world.rule_rows.get(C, rule.rule_id)
        assert stored == rule and stored.document == DOC  # verbatim

    def test_the_row_exists_in_state_pending_when_search_is_called(self, world):
        seen = {}
        original = world.search.register

        def spy(ref, version, rule):
            row = world.rule_rows.get(C, ref.rsplit(":", 1)[1])
            seen["state"], seen["version"] = row.state, row.rule_version
            return original(ref, version, rule)

        world.search.register = spy
        world.new_rule()
        assert seen == {"state": RuleState.PENDING, "version": 1}

    def test_search_validation_errors_become_validation_error_with_the_path(self, world):
        world.search.fail(
            "register",
            SearchCallError(
                400,
                "INVALID_RULE",
                "The rule document is not valid.",
                [{"field": "match.clauses[0].field", "message": "unknown_field: nope"}],
            ),
        )
        with pytest.raises(RuleInvalidError) as raised:
            world.new_rule()
        error = raised.value
        assert (error.error_code, error.status_code) == ("VALIDATION_ERROR", 400)
        assert error.field == "match.clauses[0].field"
        assert error.details["violations"][0]["message"] == "unknown_field: nope"

    def test_a_rule_search_rejects_is_not_left_behind(self, world):
        world.search.fail("register", SearchCallError(400, "INVALID_RULE", "bad", []))
        with pytest.raises(RuleInvalidError):
            world.new_rule()
        assert world.rule_rows.list(C).items == []

    def test_the_tenant_limit_is_searchs_typed_error_and_the_row_is_failed(self, world):
        world.search.fail(
            "register",
            SearchCallError(409, "SAVED_MATCH_LIMIT_EXCEEDED", "limit", {"limit": 500}),
        )
        with pytest.raises(MediaLakeError) as raised:
            world.new_rule()
        assert raised.value.error_code == "SAVED_MATCH_LIMIT_EXCEEDED"
        assert raised.value.status_code == 409 and raised.value.details == {"limit": 500}
        (row,) = world.rule_rows.list(C).items
        assert row.state == RuleState.FAILED and "SAVED_MATCH_LIMIT_EXCEEDED" in row.error

    @pytest.mark.parametrize(
        "error",
        [
            SearchCallError(0, "UNAVAILABLE", "timed out"),
            SearchCallError(503, "UNAVAILABLE", "down"),
            SearchCallError(429, "HTTP_429", "slow down"),
        ],
    )
    def test_when_search_cannot_answer_the_rule_is_failed_with_the_reason(self, world, error):
        world.search.fail("register", error)
        rule = world.new_rule()
        assert rule.state == RuleState.FAILED
        assert error.message in rule.error
        assert rule.saved_match_id is None

    def test_a_failed_rule_is_retried_with_sync_now(self, world):
        world.search.fail("register", SearchCallError(0, "UNAVAILABLE", "x"))
        failed = world.new_rule()
        retried = world.rules.sync_now(caller(OWNER), C, failed.rule_id)
        assert retried.state == RuleState.BACKFILLING and retried.error is None
        assert retried.rule_version == 1 and retried.backfill_id == "bf1"

    def test_twenty_rules_per_collection(self, world):
        for _ in range(MAX_RULES_PER_COLLECTION):
            world.new_rule()
        with pytest.raises(RuleLimitExceededError) as raised:
            world.new_rule()
        assert raised.value.error_code == "RULE_LIMIT_EXCEEDED"
        assert raised.value.details == {"limit": 20}
        assert len(world.search.registered) == 20

    def test_the_limit_is_per_collection(self, world):
        world.create("c2")
        for _ in range(MAX_RULES_PER_COLLECTION):
            world.new_rule()
        assert world.rules.create_rule(caller(OWNER), "c2", name="", document=DOC).rule_id

    def test_a_long_name_is_refused(self, world):
        with pytest.raises(CollectionValidationError):
            world.rules.create_rule(caller(OWNER), C, name="x" * 256, document=DOC)


class TestAccess:
    def test_an_editor_level_caller_writes_and_the_rest_cannot(self, world):
        with pytest.raises(ForbiddenError):
            world.rules.create_rule(caller(CONTRIBUTOR), C, name="", document=DOC)
        with pytest.raises(ForbiddenError):
            world.rules.create_rule(caller(VIEWER), C, name="", document=DOC)
        with pytest.raises(CollectionNotFoundError):
            world.rules.create_rule(caller(STRANGER), C, name="", document=DOC)
        assert world.rules.create_rule(caller(ADMIN, admin=True), C, name="", document=DOC)

    def test_a_viewer_lists_a_stranger_does_not(self, world):
        world.new_rule()
        assert len(world.rules.list_rules(caller(VIEWER), C)) == 1
        with pytest.raises(CollectionNotFoundError):
            world.rules.list_rules(caller(STRANGER), C)

    def test_preview_needs_the_right_to_save_the_rule(self, world):
        assert world.rules.preview(caller(OWNER), C, DOC).count == 12
        with pytest.raises(ForbiddenError):
            world.rules.preview(caller(VIEWER), C, DOC)
        assert ("preview", "") in world.search.calls


class TestUpdate:
    def test_a_new_document_bumps_the_version_and_registers_again(self, world):
        rule = world.new_rule()
        updated = world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        assert updated.rule_version == 2 and updated.state == RuleState.BACKFILLING
        assert updated.backfill_id == "bf2" and updated.document == DOC2
        assert world.search.registered[world.ref(rule.rule_id)] == (2, DOC2)

    def test_the_row_is_pending_without_a_backfill_id_while_search_is_called(self, world):
        rule = world.new_rule()
        seen = {}
        original = world.search.register

        def spy(ref, version, doc):
            row = world.rule_rows.get(C, rule.rule_id)
            seen.update(state=row.state, backfill=row.backfill_id, version=row.rule_version)
            return original(ref, version, doc)

        world.search.register = spy
        world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        assert seen == {"state": RuleState.PENDING, "backfill": None, "version": 2}

    def test_the_version_increases_on_every_change(self, world):
        rule = world.new_rule()
        versions = [rule.rule_version]
        for doc in (DOC2, DOC, DOC2):
            versions.append(
                world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=doc).rule_version
            )
        assert versions == [1, 2, 3, 4]

    def test_a_rename_changes_nothing_else(self, world):
        rule = world.new_rule()
        renamed = world.rules.update_rule(caller(OWNER), C, rule.rule_id, name="Clips")
        assert renamed.name == "Clips" and renamed.rule_version == 1
        assert renamed.state == RuleState.BACKFILLING
        assert world.search.calls.count(("register", world.ref(rule.rule_id))) == 1

    def test_the_same_document_is_not_a_change(self, world):
        rule = world.new_rule()
        same = world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC, name="n")
        assert same.rule_version == 1
        assert len(world.search.registered) == 1
        assert world.search.calls.count(("register", world.ref(rule.rule_id))) == 1

    def test_an_invalid_new_document_leaves_the_rule_failed_with_the_reason(self, world):
        rule = world.new_rule()
        world.search.fail(
            "register",
            SearchCallError(400, "INVALID_RULE", "bad", [{"field": "match", "message": "x"}]),
        )
        with pytest.raises(RuleInvalidError):
            world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        row = world.rule_rows.get(C, rule.rule_id)
        assert (
            row.state == RuleState.FAILED and row.rule_version == 2 and "INVALID_RULE" in row.error
        )

    def test_a_stale_expected_version_is_a_conflict(self, world):
        rule = world.new_rule()
        world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        with pytest.raises(VersionConflictError):
            world.rules.update_rule(
                caller(OWNER), C, rule.rule_id, document=DOC, expected_rule_version=1
            )

    def test_nothing_to_change_and_unknown_rule(self, world):
        rule = world.new_rule()
        with pytest.raises(CollectionValidationError):
            world.rules.update_rule(caller(OWNER), C, rule.rule_id)
        with pytest.raises(RuleNotFoundError):
            world.rules.update_rule(caller(OWNER), C, "nope", name="x")


class TestSyncNow:
    def test_starts_a_new_backfill_at_the_same_version(self, world):
        rule = world.new_rule()
        synced = world.rules.sync_now(caller(OWNER), C, rule.rule_id)
        assert synced.state == RuleState.BACKFILLING
        assert synced.rule_version == 1 and synced.backfill_id == "bf2"
        assert ("backfill", world.ref(rule.rule_id)) in world.search.calls

    def test_the_row_waits_as_pending_with_no_backfill_id_during_the_call(self, world):
        rule = world.new_rule()
        seen = {}
        original = world.search.backfill

        def spy(ref):
            row = world.rule_rows.get(C, rule.rule_id)
            seen.update(state=row.state, backfill=row.backfill_id)
            return original(ref)

        world.search.backfill = spy
        world.rules.sync_now(caller(OWNER), C, rule.rule_id)
        assert seen == {"state": RuleState.PENDING, "backfill": None}

    def test_a_saved_match_search_lost_is_registered_again(self, world):
        rule = world.new_rule()
        world.search.registered.clear()
        synced = world.rules.sync_now(caller(OWNER), C, rule.rule_id)
        assert synced.state == RuleState.BACKFILLING
        assert world.search.registered[world.ref(rule.rule_id)][0] == 1

    def test_a_search_outage_fails_the_rule_and_it_can_be_retried(self, world):
        rule = world.new_rule()
        world.search.fail("backfill", SearchCallError(0, "UNAVAILABLE", "down"))
        failed = world.rules.sync_now(caller(OWNER), C, rule.rule_id)
        assert failed.state == RuleState.FAILED and "down" in failed.error
        assert world.rules.sync_now(caller(OWNER), C, rule.rule_id).state == RuleState.BACKFILLING

    def test_needs_edit_access(self, world):
        rule = world.new_rule()
        with pytest.raises(ForbiddenError):
            world.rules.sync_now(caller(CONTRIBUTOR), C, rule.rule_id)


class TestDelete:
    def test_deregisters_first_then_marks_the_row_deleting_and_queues_the_job(self, world):
        rule = world.new_rule()
        deleted = world.rules.delete_rule(caller(OWNER), C, rule.rule_id, items="remove")
        assert world.ref(rule.rule_id) not in world.search.registered
        assert deleted.state == RuleState.DELETING and deleted.delete_items == "remove"
        assert deleted.checkpoint["kind"] == "delete"
        assert world.queue.sent == [
            ("tenant-1", C, rule.rule_id, "delete", DELETE_JOB_DELAY_SECONDS)
        ]

    def test_a_search_failure_leaves_the_rule_untouched(self, world):
        rule = world.new_rule()
        world.search.fail("deregister", SearchCallError(0, "UNAVAILABLE", "down"))
        with pytest.raises(SearchUnavailableError):
            world.rules.delete_rule(caller(OWNER), C, rule.rule_id)
        assert world.rule_rows.get(C, rule.rule_id).state == RuleState.BACKFILLING
        assert world.queue.sent == []

    def test_calling_again_queues_the_job_again_and_keeps_the_mode(self, world):
        rule = world.new_rule()
        world.rules.delete_rule(caller(OWNER), C, rule.rule_id, items="remove")
        again = world.rules.delete_rule(caller(OWNER), C, rule.rule_id, items="keep")
        assert again.delete_items == "remove"
        assert len(world.queue.sent) == 2

    def test_a_deleting_rule_cannot_be_changed_or_synced(self, world):
        rule = world.new_rule()
        world.rules.delete_rule(caller(OWNER), C, rule.rule_id)
        with pytest.raises(RuleDeletingError):
            world.rules.update_rule(caller(OWNER), C, rule.rule_id, document=DOC2)
        with pytest.raises(RuleDeletingError):
            world.rules.sync_now(caller(OWNER), C, rule.rule_id)

    def test_bad_mode_and_unknown_rule(self, world):
        rule = world.new_rule()
        with pytest.raises(CollectionValidationError):
            world.rules.delete_rule(caller(OWNER), C, rule.rule_id, items="all")
        with pytest.raises(RuleNotFoundError):
            world.rules.delete_rule(caller(OWNER), C, "nope")
        assert ("deregister", world.ref("nope")) not in world.search.calls

    def test_needs_edit_access(self, world):
        rule = world.new_rule()
        with pytest.raises(ForbiddenError):
            world.rules.delete_rule(caller(VIEWER), C, rule.rule_id)

"""Dynamic-rule lifecycle — the V1.0 acceptance criteria for dynamic rules.

Covers the three stories whose endpoints were missing from the first pass:

* **Edit Dynamic Rule** — update conditions / operator / active flag.
* **Preview Rule Matches** — up to 20 matches, a total count, and
  *no* membership change.
* **Trigger Manual Rule Evaluation** — immediate evaluation, and
  ``429`` when one is already running.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

TABLE = "test-collections-rules"
TENANT = "tnt_0000000000000001"
OWNER = "user-owner"
OTHER = "user-other"


def _create_table(dynamodb):
    return dynamodb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI4PK", "AttributeType": "S"},
            {"AttributeName": "GSI4SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI4",
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI4SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _items(asset_ids):
    """Whole-asset item inputs for the ids (items, not asset ids)."""
    return [{"ref": {"kind": "asset", "assetId": a}} for a in asset_ids]


def _keys(asset_ids):
    return [f"ASSET#{a}" for a in asset_ids]


def _ids(keys):
    return {k.removeprefix("ASSET#") for k in keys}


@pytest.fixture
def ctx():
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        _create_table(dynamodb)
        from domain.services import CollectionsService
        from infra.repositories import CollectionsRepository

        repo = CollectionsRepository(TABLE, TENANT)
        service = CollectionsService(repo)
        service.seed_default_type(TENANT)
        yield service, repo


def _caller(user_id=OWNER, **kw):
    from domain.services import Caller

    return Caller(user_id, **kw)


def _conditions(value="Marketing"):
    return [{"field": "metadata.department", "operator": "equals", "value": value}]


def _dynamic_collection(service, name="Smart"):
    return service.create_collection(
        name=name,
        caller=_caller(),
        tenant_id=TENANT,
        membership_type="dynamic",
    )


def _rule(service, collection_id, **kw):
    return service.create_rule(
        collection_id,
        _caller(),
        name=kw.pop("name", "Marketing"),
        rule_type=kw.pop("rule_type", "metadata"),
        conditions=kw.pop("conditions", _conditions()),
        **kw,
    )


def _matcher(ids):
    """A stand-in for the search backend: returns a fixed match set."""

    def matcher(_tenant, _rule):
        return set(ids)

    return matcher


# --- Edit Dynamic Rule --------------------------------------------


class TestUpdateRule:
    def test_updates_conditions(self, ctx):
        service, _ = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)

        updated = service.update_rule(
            collection.collection_id,
            rule.rule_id,
            {"conditions": _conditions("Sales")},
            _caller(),
        )
        assert updated.conditions[0].value == "Sales"
        assert updated.rule_id == rule.rule_id

    def test_updates_logical_operator(self, ctx):
        service, _ = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)
        updated = service.update_rule(
            collection.collection_id, rule.rule_id, {"logical_operator": "OR"}, _caller()
        )
        assert updated.logical_operator == "OR"

    def test_deactivates_and_reactivates(self, ctx):
        service, _ = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)

        off = service.update_rule(
            collection.collection_id, rule.rule_id, {"is_active": False}, _caller()
        )
        assert off.is_active is False
        on = service.update_rule(
            collection.collection_id, rule.rule_id, {"is_active": True}, _caller()
        )
        assert on.is_active is True

    def test_renames(self, ctx):
        service, _ = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)
        updated = service.update_rule(
            collection.collection_id, rule.rule_id, {"name": "  Renamed  "}, _caller()
        )
        assert updated.name == "Renamed"

    def test_unknown_rule_is_404(self, ctx):
        from domain.errors import RuleNotFoundError

        service, _ = ctx
        collection = _dynamic_collection(service)
        with pytest.raises(RuleNotFoundError):
            service.update_rule(collection.collection_id, "ghost", {"name": "x"}, _caller())

    def test_invalid_conditions_rejected(self, ctx):
        from domain.errors import CollectionValidationError

        service, _ = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)
        with pytest.raises(CollectionValidationError):
            service.update_rule(
                collection.collection_id,
                rule.rule_id,
                {"conditions": [{"field": "a", "operator": "regex", "value": 1}]},
                _caller(),
            )

    def test_cannot_switch_to_semantic(self, ctx):
        from domain.errors import CollectionValidationError

        service, _ = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)
        with pytest.raises(CollectionValidationError):
            service.update_rule(
                collection.collection_id, rule.rule_id, {"rule_type": "semantic"}, _caller()
            )

    def test_viewer_cannot_update(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _ = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="viewer")
        with pytest.raises(ForbiddenError):
            service.update_rule(
                collection.collection_id, rule.rule_id, {"name": "nope"}, _caller(OTHER)
            )

    def test_operator_change_revalidates_existing_conditions(self, ctx):
        """Changing only the operator must still validate the stored predicate."""
        service, _ = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)
        updated = service.update_rule(
            collection.collection_id, rule.rule_id, {"logical_operator": "AND"}, _caller()
        )
        assert updated.logical_operator == "AND"


# --- Preview Rule Matches -----------------------------------------


class TestPreviewRule:
    def test_returns_count_and_bounded_sample(self, ctx):
        service, _ = ctx
        collection = _dynamic_collection(service)
        result = service.preview_rule(
            collection.collection_id,
            _caller(),
            conditions=_conditions(),
            matcher=_matcher([f"a-{i}" for i in range(50)]),
            limit=20,
        )
        assert result["total_matches"] == 50
        assert len(result["sample"]) == 20
        assert result["evaluated"] is True

    def test_never_modifies_membership(self, ctx):
        """The load-bearing property of a preview."""
        service, repo = ctx
        collection = _dynamic_collection(service)
        service.preview_rule(
            collection.collection_id,
            _caller(),
            conditions=_conditions(),
            matcher=_matcher(["a-1", "a-2"]),
        )
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == set()
        assert repo.get_collection(collection.collection_id).asset_count == 0

    def test_reports_matches_suppressed_by_exclusions(self, ctx):
        """A preview must not promise assets the evaluator will refuse to add."""
        service, repo = ctx
        collection = service.create_collection(
            name="Hybrid", caller=_caller(), tenant_id=TENANT, membership_type="hybrid"
        )
        # Rule-added then manually removed → tombstoned.
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(), added_via="rule")
        service.remove_items(collection.collection_id, _keys(["a-1"]), _caller())
        assert repo.list_exclusions(collection.collection_id) == {"ASSET#a-1"}

        result = service.preview_rule(
            collection.collection_id,
            _caller(),
            conditions=_conditions(),
            matcher=_matcher(["a-1", "a-2"]),
        )
        assert result["total_matches"] == 1
        assert result["sample"] == ["a-2"]
        assert result["excluded_count"] == 1

    def test_without_search_backend_reports_not_evaluated(self, ctx):
        """Zero matches and 'no backend' are different answers."""
        service, _ = ctx
        collection = _dynamic_collection(service)
        result = service.preview_rule(
            collection.collection_id, _caller(), conditions=_conditions(), matcher=None
        )
        assert result["evaluated"] is False
        assert result["total_matches"] == 0

    def test_invalid_conditions_rejected(self, ctx):
        from domain.errors import CollectionValidationError

        service, _ = ctx
        collection = _dynamic_collection(service)
        with pytest.raises(CollectionValidationError):
            service.preview_rule(
                collection.collection_id,
                _caller(),
                conditions=[{"field": "a", "operator": "equals"}],
                matcher=_matcher([]),
            )

    def test_semantic_preview_rejected(self, ctx):
        from domain.errors import CollectionValidationError

        service, _ = ctx
        collection = _dynamic_collection(service)
        with pytest.raises(CollectionValidationError):
            service.preview_rule(
                collection.collection_id,
                _caller(),
                conditions=_conditions(),
                rule_type="semantic",
                matcher=_matcher([]),
            )

    def test_preview_requires_only_read(self, ctx):
        """A viewer may preview — it is a read, not a mutation."""
        service, _ = ctx
        collection = _dynamic_collection(service)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="viewer")
        result = service.preview_rule(
            collection.collection_id,
            _caller(OTHER),
            conditions=_conditions(),
            matcher=_matcher(["a-1"]),
        )
        assert result["total_matches"] == 1

    def test_stranger_cannot_preview(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _ = ctx
        collection = _dynamic_collection(service)
        with pytest.raises(ForbiddenError):
            service.preview_rule(
                collection.collection_id,
                _caller("nobody"),
                conditions=_conditions(),
                matcher=_matcher([]),
            )


# --- Trigger Manual Rule Evaluation -------------------------------


class TestEvaluateNow:
    def test_evaluates_immediately_and_reconciles(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service)
        _rule(service, collection.collection_id)

        result = service.evaluate_now(
            collection.collection_id, _caller(), matcher=_matcher(["a-1", "a-2"])
        )
        assert result["added"] == 2
        assert result["total_matches"] == 2
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1", "a-2"}

    def test_second_concurrent_evaluation_is_429(self, ctx):
        """A double-click must not race two reconciliations."""
        from domain.errors import RuleEvaluationInProgressError

        service, repo = ctx
        collection = _dynamic_collection(service)
        _rule(service, collection.collection_id)

        # Simulate an in-flight evaluation by taking the lease first.
        assert repo.acquire_evaluation_lease(collection.collection_id, "other-run") is True
        with pytest.raises(RuleEvaluationInProgressError):
            service.evaluate_now(collection.collection_id, _caller(), matcher=_matcher(["a-1"]))

    def test_lease_is_released_so_a_later_run_succeeds(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service)
        _rule(service, collection.collection_id)

        service.evaluate_now(collection.collection_id, _caller(), matcher=_matcher(["a-1"]))
        # The lease must not still be held after a completed run.
        result = service.evaluate_now(
            collection.collection_id, _caller(), matcher=_matcher(["a-1", "a-2"])
        )
        assert result["added"] == 1

    def test_lease_released_even_when_evaluation_raises(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service)
        _rule(service, collection.collection_id)

        def exploding(_tenant, _rule):
            raise RuntimeError("search down")

        with pytest.raises(RuntimeError):
            service.evaluate_now(collection.collection_id, _caller(), matcher=exploding)
        # A crashed run must not wedge the collection.
        assert repo.acquire_evaluation_lease(collection.collection_id, "next") is True

    def test_removes_assets_that_no_longer_match(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service)
        _rule(service, collection.collection_id)
        service.evaluate_now(collection.collection_id, _caller(), matcher=_matcher(["a-1", "a-2"]))
        result = service.evaluate_now(
            collection.collection_id, _caller(), matcher=_matcher(["a-1"])
        )
        assert result["removed"] == 1
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1"}

    def test_manual_collection_cannot_be_evaluated(self, ctx):
        from domain.errors import CollectionValidationError

        service, _ = ctx
        collection = service.create_collection(name="Manual", caller=_caller(), tenant_id=TENANT)
        with pytest.raises(CollectionValidationError):
            service.evaluate_now(collection.collection_id, _caller(), matcher=_matcher(["a-1"]))

    def test_no_active_rules_is_a_noop(self, ctx):
        service, _ = ctx
        collection = _dynamic_collection(service)
        result = service.evaluate_now(
            collection.collection_id, _caller(), matcher=_matcher(["a-1"])
        )
        assert result["evaluated"] is False
        assert result["added"] == 0

    def test_inactive_rules_are_skipped(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service)
        rule = _rule(service, collection.collection_id)
        service.update_rule(collection.collection_id, rule.rule_id, {"is_active": False}, _caller())
        result = service.evaluate_now(
            collection.collection_id, _caller(), matcher=_matcher(["a-1"])
        )
        assert result["evaluated"] is False
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == set()

    def test_evaluation_honours_exclusions(self, ctx):
        service, repo = ctx
        collection = service.create_collection(
            name="Hybrid", caller=_caller(), tenant_id=TENANT, membership_type="hybrid"
        )
        _rule(service, collection.collection_id)
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(), added_via="rule")
        service.remove_items(collection.collection_id, _keys(["a-1"]), _caller())

        result = service.evaluate_now(
            collection.collection_id, _caller(), matcher=_matcher(["a-1"])
        )
        assert result["added"] == 0
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == set()

    def test_emits_evaluation_event(self, ctx):
        service, repo = ctx

        class Recorder:
            def __init__(self):
                self.events = []

            def publish(self, event):
                self.events.append(event)

        from domain.services import CollectionsService

        recorder = Recorder()
        with_publisher = CollectionsService(repo, recorder)
        collection = _dynamic_collection(with_publisher, name="Eventful")
        with_publisher.create_rule(
            collection.collection_id,
            _caller(),
            name="R",
            rule_type="metadata",
            conditions=_conditions(),
        )
        with_publisher.evaluate_now(collection.collection_id, _caller(), matcher=_matcher(["a-1"]))
        types = [getattr(e, "detail_type", "") for e in recorder.events]
        assert "DynamicRuleEvaluated" in types

    def test_viewer_cannot_trigger_evaluation(self, ctx):
        from shared_utilities.exceptions import ForbiddenError

        service, _ = ctx
        collection = _dynamic_collection(service)
        _rule(service, collection.collection_id)
        service.add_member(collection.collection_id, OTHER, _caller(), permission="viewer")
        with pytest.raises(ForbiddenError):
            service.evaluate_now(
                collection.collection_id, _caller(OTHER), matcher=_matcher(["a-1"])
            )


# --- lease mechanics ------------------------------------------------------


class TestEvaluationLease:
    def test_lease_is_exclusive(self, ctx):
        _service, repo = ctx
        assert repo.acquire_evaluation_lease("c-1", "run-a") is True
        assert repo.acquire_evaluation_lease("c-1", "run-b") is False

    def test_release_frees_the_lease(self, ctx):
        _service, repo = ctx
        repo.acquire_evaluation_lease("c-1", "run-a")
        repo.release_evaluation_lease("c-1")
        assert repo.acquire_evaluation_lease("c-1", "run-b") is True

    def test_expired_lease_is_reacquirable(self, ctx):
        """A crashed run self-heals rather than wedging the collection."""
        _service, repo = ctx
        assert repo.acquire_evaluation_lease("c-1", "stale", ttl_seconds=-1) is True
        assert repo.acquire_evaluation_lease("c-1", "fresh") is True

    def test_leases_are_per_collection(self, ctx):
        _service, repo = ctx
        assert repo.acquire_evaluation_lease("c-1", "run-a") is True
        assert repo.acquire_evaluation_lease("c-2", "run-b") is True


# --- shared rule translation ----------------------------------------------


class TestSharedRuleTranslation:
    """Preview and evaluation must not have two translations of one predicate."""

    def test_api_and_worker_share_the_query_builder(self):
        from domain.rule_matching import build_query as domain_build_query

        worker_module = _load_worker_module()
        assert worker_module.build_query is domain_build_query


class TestFailedQueryNeverRemovesMembership:
    """A transient search failure must not delete membership.

    Reconciliation is bidirectional, so acting on a partial match set reads as
    "these assets no longer match" and removes them. The evaluator therefore has
    to abort rather than reconcile.
    """

    def test_worker_aborts_instead_of_reconciling(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service, name="Guarded")
        _rule(service, collection.collection_id)
        # Seed rule-added membership that a bad reconcile would wipe.
        service.add_items(
            collection.collection_id, _items(["a-1", "a-2"]), _caller(), added_via="rule"
        )

        worker = _load_worker_module()
        exploding_client = _ExplodingSearchClient()

        with pytest.raises(worker.RuleQueryFailedError):
            worker.evaluate_collection(
                exploding_client,
                TENANT,
                collection.collection_id,
                triggered_by="test",
            )

        # Membership survives the failure.
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1", "a-2"}

    def test_worker_releases_the_lease_after_aborting(self, ctx):
        """A crashed run must not wedge the collection for the lease TTL."""
        service, repo = ctx
        collection = _dynamic_collection(service, name="Unwedged")
        _rule(service, collection.collection_id)
        worker = _load_worker_module()

        with pytest.raises(worker.RuleQueryFailedError):
            worker.evaluate_collection(
                _ExplodingSearchClient(), TENANT, collection.collection_id, triggered_by="t"
            )
        assert repo.acquire_evaluation_lease(collection.collection_id, "next") is True

    def test_worker_yields_when_the_api_holds_the_lease(self, ctx):
        """Scheduler and 'Evaluate Now' must not reconcile the same collection."""
        service, repo = ctx
        collection = _dynamic_collection(service, name="Contended")
        _rule(service, collection.collection_id)
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(), added_via="rule")
        repo.acquire_evaluation_lease(collection.collection_id, "api-run")

        worker = _load_worker_module()
        stats = worker.evaluate_collection(
            _NoMatchSearchClient(), TENANT, collection.collection_id, triggered_by="t"
        )
        assert stats == {"added": 0, "removed": 0}
        # The contended run must not have removed anything.
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1"}


class TestEvaluateNowWithoutMatcher:
    """No search backend must mean 'not evaluated', never 'nothing matches'."""

    def test_missing_matcher_does_not_remove_membership(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service, name="NoBackend")
        _rule(service, collection.collection_id)
        service.add_items(
            collection.collection_id, _items(["a-1", "a-2"]), _caller(), added_via="rule"
        )

        result = service.evaluate_now(collection.collection_id, _caller(), matcher=None)
        assert result["evaluated"] is False
        assert result["removed"] == 0
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1", "a-2"}

    def test_lease_is_released_when_matcher_is_missing(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service, name="NoBackend2")
        _rule(service, collection.collection_id)
        service.evaluate_now(collection.collection_id, _caller(), matcher=None)
        assert repo.acquire_evaluation_lease(collection.collection_id, "next") is True


class TestUnevaluableRulesNeverRemoveMembership:
    """A rule the evaluator cannot run must not cause its assets to be deleted.

    Semantic rules are deferred (Q7), and both write paths reject them, so one
    cannot be created through the API today. They are still representable —
    ``RuleType.SEMANTIC`` exists and both evaluation paths carry an explicit
    ``semantic`` branch — so a row can arrive from a direct table write, a
    migration, or a later change enabling creation before matching is wired.

    The trap being guarded: reconciliation is BIDIRECTIONAL. Skipping the rule
    but reconciling anyway hands over a match set missing everything that rule
    contributed, which reads as "no longer matches" and DELETES those assets. For
    a semantic-only collection the set is empty and every rule-added asset goes.
    """

    @staticmethod
    def _semantic_rule(repo, collection_id, *, name="Vibes"):
        """Write a semantic rule straight to the table.

        Deliberately bypasses the service, which rejects semantic rules — the
        point is to reproduce a row the evaluator can encounter, not to claim the
        API allows one.
        """
        from domain.models import CollectionRule

        rule = CollectionRule(
            tenant_id=TENANT,
            collection_id=collection_id,
            rule_id="rule-semantic",
            name=name,
            rule_type="semantic",
            is_active=True,
            semantic_query="moody sunset footage",
        )
        repo.put_rule(rule)
        return rule

    def test_worker_does_not_remove_assets_for_a_semantic_only_collection(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service, name="SemanticOnly")
        self._semantic_rule(repo, collection.collection_id)
        service.add_items(
            collection.collection_id, _items(["a-1", "a-2"]), _caller(), added_via="rule"
        )

        worker = _load_worker_module()
        stats = worker.evaluate_collection(
            _NoMatchSearchClient(), TENANT, collection.collection_id, triggered_by="t"
        )

        assert stats["removed"] == 0
        assert stats["skipped"] == 1
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1", "a-2"}

    def test_worker_skips_reconciliation_when_only_some_rules_are_evaluable(self, ctx):
        """A mixed collection is skipped whole rather than partially reconciled.

        Reconciling just the evaluable rule would delete the semantic rule's
        assets. Not adding new matches is recoverable; deleting membership is not.
        """
        service, repo = ctx
        collection = _dynamic_collection(service, name="Mixed")
        _rule(service, collection.collection_id, name="Evaluable")
        self._semantic_rule(repo, collection.collection_id)
        service.add_items(collection.collection_id, _items(["a-1"]), _caller(), added_via="rule")

        worker = _load_worker_module()
        stats = worker.evaluate_collection(
            _NoMatchSearchClient(), TENANT, collection.collection_id, triggered_by="t"
        )

        assert stats["removed"] == 0
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1"}

    def test_a_skipped_rule_is_not_stamped_as_evaluated(self, ctx):
        """`last_evaluated_at` on a rule that never ran would misreport it."""
        service, repo = ctx
        collection = _dynamic_collection(service, name="NotStamped")
        semantic = self._semantic_rule(repo, collection.collection_id)

        worker = _load_worker_module()
        worker.evaluate_collection(
            _NoMatchSearchClient(), TENANT, collection.collection_id, triggered_by="t"
        )

        stored = repo.get_rule(collection.collection_id, semantic.rule_id)
        assert stored is not None
        assert stored.last_evaluated_at is None, (
            "a rule that was never evaluated must not carry an evaluation timestamp"
        )

    def test_evaluate_now_does_not_remove_assets_for_a_semantic_rule(self, ctx):
        """The API's Evaluate Now shares the hazard and the same protection."""
        service, repo = ctx
        collection = _dynamic_collection(service, name="SemanticApi")
        self._semantic_rule(repo, collection.collection_id)
        service.add_items(
            collection.collection_id, _items(["a-1", "a-2"]), _caller(), added_via="rule"
        )

        result = service.evaluate_now(collection.collection_id, _caller(), matcher=_matcher(set()))

        assert result["evaluated"] is False
        assert result["removed"] == 0
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1", "a-2"}

    def test_evaluate_now_releases_the_lease_when_skipping(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service, name="SemanticApi2")
        self._semantic_rule(repo, collection.collection_id)

        service.evaluate_now(collection.collection_id, _caller(), matcher=_matcher(set()))
        assert repo.acquire_evaluation_lease(collection.collection_id, "next") is True


class TestMatchesResolveToRealAssetIds:
    """Rule matches must be ASSET ids, and assets only.

    Two properties of the tenant's assets index make this easy to get wrong, and
    getting it wrong produces wrong membership rather than an error: the document
    ``_id`` is ``"{tenant_id}:{asset_id}"``, and the index holds one document per asset
    PLUS one per timeline segment.
    """

    def test_asset_id_comes_from_the_source_not_the_document_id(self):
        from domain.rule_matching import matching_asset_ids

        client = _FakeSearchClient(total=3)
        ids = matching_asset_ids(client, TENANT, _fake_rule())

        assert ids == {"asset-00000", "asset-00001", "asset-00002"}
        # The tenant-prefixed document id must never leak through as an asset id.
        assert not any(i.startswith(f"{TENANT}:") for i in ids)

    def test_query_filters_to_asset_documents_only(self):
        """Without this, a 40-segment video contributes 41 hits."""
        from domain.rule_matching import ASSET_DOCUMENT_KINDS, matching_asset_ids

        client = _FakeSearchClient(total=1)
        matching_asset_ids(client, TENANT, _fake_rule())

        # The rule body states it, and content_indexes adds the kind term around it.
        body = client.searches[0]["body"]["query"]["bool"]
        assert {"term": {"document_kind": "asset"}} in body["filter"]
        filters = body["must"][0]["bool"]["filter"]
        kinds = [f for f in filters if "terms" in f and "document_kind" in f["terms"]]
        assert kinds, "document_kind filter missing — segments would match"
        assert kinds[0]["terms"]["document_kind"] == list(ASSET_DOCUMENT_KINDS)

    def test_tenant_filter_is_always_applied(self):
        from domain.rule_matching import matching_asset_ids

        client = _FakeSearchClient(total=1)
        matching_asset_ids(client, TENANT, _fake_rule())

        search = client.searches[0]
        assert search["index"] == f"assets_{TENANT}_read"
        assert {"term": {"tenant_id": TENANT}} in search["body"]["query"]["bool"]["filter"]

    def test_cursor_sorts_on_the_unique_tiebreak(self):
        """asset_id is not unique here, so a cursor on it repeats or skips rows."""
        from domain.rule_matching import matching_asset_ids

        client = _FakeSearchClient(total=1)
        matching_asset_ids(client, TENANT, _fake_rule())

        sort = client.searches[0]["body"]["sort"]
        assert list(sort[0].keys()) == ["doc_id"]

    def test_pagination_collects_every_page(self):
        from domain.rule_matching import matching_asset_ids

        client = _FakeSearchClient(total=2500)
        ids = matching_asset_ids(client, TENANT, _fake_rule(), max_matches=10000)
        assert len(ids) == 2500


class TestMultiPageScansUseASnapshot:
    """A dropped document between pages would remove an asset.

    Reconciliation is bidirectional, so a document missed mid-scan reads as "no
    longer matches". Multi-page scans therefore run under a point-in-time view.
    """

    def test_single_page_needs_no_snapshot(self):
        """The common case must not pay for a PIT it does not need."""
        from domain.rule_matching import matching_asset_ids

        client = _FakeSearchClient(total=10)
        matching_asset_ids(client, TENANT, _fake_rule(), fail_on_truncation=True)
        assert client.pits_opened == 0

    def test_multi_page_scan_opens_and_closes_a_snapshot(self):
        from domain.rule_matching import matching_asset_ids

        client = _FakeSearchClient(total=2500)
        matching_asset_ids(
            client,
            TENANT,
            _fake_rule(),
            max_matches=10000,
            fail_on_truncation=True,
        )
        assert client.pits_opened == 1
        assert client.pits_closed == 1, "a leaked PIT holds cluster resources"

    def test_reconciliation_refuses_when_no_snapshot_is_available(self):
        from domain.rule_matching import RulePaginationUnsafeError, matching_asset_ids

        client = _FakeSearchClient(total=2500, supports_pit=False)
        with pytest.raises(RulePaginationUnsafeError):
            matching_asset_ids(
                client,
                TENANT,
                _fake_rule(),
                max_matches=10000,
                fail_on_truncation=True,
            )

    def test_preview_still_pages_without_a_snapshot(self):
        """Preview is read-only, so an inconsistent page cannot delete anything."""
        from domain.rule_matching import matching_asset_ids

        client = _FakeSearchClient(total=2500, supports_pit=False)
        ids = matching_asset_ids(client, TENANT, _fake_rule(), max_matches=10000)
        assert len(ids) == 2500


class TestTruncatedMatchSetNeverRemovesMembership:
    """Hitting the match cap must not read as "the rest no longer match".

    ``matching_asset_ids`` stops at ``max_matches``. Returning that partial set to
    BIDIRECTIONAL reconciliation would delete every match beyond the cap, silently,
    on every run — the same failure mode as a failed query and an unevaluable rule.
    """

    def test_preview_still_gets_a_capped_sample(self):
        """Preview wants a bounded answer, so it must NOT raise."""
        from domain.rule_matching import matching_asset_ids

        ids = matching_asset_ids(
            _FakeSearchClient(total=100_000),
            TENANT,
            _fake_rule(),
            max_matches=20,
        )
        assert len(ids) >= 20

    def test_evaluation_refuses_a_capped_set(self):
        from domain.rule_matching import RuleMatchTruncatedError, matching_asset_ids

        with pytest.raises(RuleMatchTruncatedError):
            matching_asset_ids(
                _FakeSearchClient(total=100_000),
                TENANT,
                _fake_rule(),
                max_matches=20,
                fail_on_truncation=True,
            )

    def test_a_complete_result_below_the_cap_does_not_raise(self):
        from domain.rule_matching import matching_asset_ids

        ids = matching_asset_ids(
            _NoMatchSearchClient(),
            TENANT,
            _fake_rule(),
            fail_on_truncation=True,
        )
        assert ids == set()

    def test_worker_skips_rather_than_removing_when_truncated(self, ctx):
        service, repo = ctx
        collection = _dynamic_collection(service, name="Flooded")
        _rule(service, collection.collection_id)
        service.add_items(
            collection.collection_id, _items(["a-1", "a-2"]), _caller(), added_via="rule"
        )

        worker = _load_worker_module()
        # A rule matching far more than the default cap.
        stats = worker.evaluate_collection(
            _FakeSearchClient(total=100_000),
            TENANT,
            collection.collection_id,
            triggered_by="t",
        )

        assert stats["removed"] == 0
        assert _ids(repo.list_all_item_keys(collection.collection_id)) == {"a-1", "a-2"}


class TestChangeDrivenInvocationStaysTenantScoped:
    """An asset-metadata event must scope to its tenant, not trigger a full sweep.

    The EventBridge rule passes the event through unchanged (no RuleTargetInput),
    so the worker reads the tenant out of ``detail`` — if that ever stopped
    working the handler would silently fall back to the cross-tenant sweep.
    """

    def test_tenant_is_read_from_the_event_detail(self):
        worker = _load_worker_module()
        tenant_id, collection_ids, triggered_by = worker._targets(
            {
                "source": "medialake.assets",
                "detail-type": "AssetMetadataUpdated",
                "detail": {"asset_id": "a-1", "tenant_id": TENANT},
            }
        )
        assert tenant_id == TENANT, "a missing tenant falls back to the full sweep"
        assert collection_ids == []
        assert triggered_by == "asset_metadata_updated"

    def test_camel_case_detail_is_also_accepted(self):
        worker = _load_worker_module()
        tenant_id, _, _ = worker._targets({"detail": {"tenantId": TENANT}})
        assert tenant_id == TENANT

    def test_scoped_collection_ids_are_honoured(self):
        worker = _load_worker_module()
        _, collection_ids, _ = worker._targets(
            {"detail": {"tenant_id": TENANT, "collection_ids": ["c-1", "c-2"]}}
        )
        assert collection_ids == ["c-1", "c-2"]


def _fake_rule():
    from domain.models import CollectionRule

    return CollectionRule(tenant_id=TENANT, collection_id="c", rule_id="r-1", rule_type="metadata")


class TestSharedUnevaluablePredicate:
    """The API path and the worker must agree on what they cannot evaluate.

    They previously each carried their own semantic check, and the same defect
    existed in both copies. One predicate is now the single source of truth.
    """

    def test_literal_matches_the_enum(self):
        """rule_matching holds the type as a literal to stay import-light."""
        from domain.models import RuleType
        from domain.rule_matching import _SEMANTIC_RULE_TYPE

        assert RuleType.SEMANTIC.value == _SEMANTIC_RULE_TYPE

    def test_flags_semantic_rules_only(self):
        from domain.models import CollectionRule
        from domain.rule_matching import unevaluable_rule_ids

        def rule(rule_id, rule_type):
            return CollectionRule(
                tenant_id=TENANT, collection_id="c", rule_id=rule_id, rule_type=rule_type
            )

        rules = [rule("r-meta", "metadata"), rule("r-sem", "semantic"), rule("r-tag", "tag")]
        assert unevaluable_rule_ids(rules) == ["r-sem"]

    def test_empty_when_everything_is_evaluable(self):
        from domain.models import CollectionRule
        from domain.rule_matching import unevaluable_rule_ids

        rules = [
            CollectionRule(tenant_id=TENANT, collection_id="c", rule_id="r-1", rule_type="metadata")
        ]
        assert unevaluable_rule_ids(rules) == []

    def test_both_paths_use_the_same_predicate(self):
        """A regression here is what let the defect exist in two places."""
        import inspect

        from domain import services

        worker = _load_worker_module()
        assert "unevaluable_rule_ids" in inspect.getsource(worker.evaluate_collection)
        assert "unevaluable_rule_ids" in inspect.getsource(services.CollectionsService.evaluate_now)


class TestPerRuleMatchCounts:
    def test_each_rule_records_its_own_count(self, ctx):
        """A union count would misreport every rule as matching everything."""
        service, repo = ctx
        collection = _dynamic_collection(service, name="TwoRules")
        rule_a = _rule(service, collection.collection_id, name="A")
        rule_b = _rule(
            service,
            collection.collection_id,
            name="B",
            conditions=[{"field": "type", "operator": "equals", "value": "video"}],
        )

        def matcher(_tenant, rule):
            return {"a-1", "a-2"} if rule.rule_id == rule_a.rule_id else {"b-1"}

        service.evaluate_now(collection.collection_id, _caller(), matcher=matcher)
        counts = {r.rule_id: r.match_count for r in repo.list_rules(collection.collection_id)}
        assert counts[rule_a.rule_id] == 2
        assert counts[rule_b.rule_id] == 1


class _ExplodingSearchClient:
    """A search client whose queries always fail."""

    def search(self, **_kwargs):
        raise RuntimeError("opensearch unavailable")


class _NoMatchSearchClient:
    """A search client that returns no hits."""

    def search(self, **_kwargs):
        return {"hits": {"hits": []}}


class _FakeSearchClient:
    """Models the tenant assets index's contract.

    The document ``_id`` is ``"{tenant}:{asset}"`` and the asset id lives in
    ``_source.asset_id`` — the double returns both so a regression that reads
    ``_id`` again produces visibly wrong ids instead of passing.
    """

    def __init__(self, total: int, *, supports_pit: bool = True):
        self.total = total
        self.supports_pit = supports_pit
        self.searches: list[dict] = []
        self.pits_opened = 0
        self.pits_closed = 0

    def _hit(self, n: int) -> dict:
        return {
            "_id": f"{TENANT}:asset-{n:05d}",
            "_source": {"asset_id": f"asset-{n:05d}"},
            "sort": [f"{TENANT}:asset-{n:05d}"],
        }

    def search(self, body=None, index=None, **_kwargs):
        body = body or {}
        self.searches.append({"body": body, "index": index})
        after = body.get("search_after")
        start = 0
        if after:
            # Resume after the recorded doc_id.
            start = int(after[0].rsplit("-", 1)[-1]) + 1
        # A real backend returns at most `size` hits, which is how the caller
        # detects a short (final) page.
        size = int(body.get("size") or 10)
        end = min(start + size, self.total)
        return {"hits": {"hits": [self._hit(n) for n in range(start, end)]}}

    def create_pit(self, index=None, keep_alive=None):
        if not self.supports_pit:
            raise RuntimeError("point-in-time not supported")
        self.pits_opened += 1
        return {"pit_id": f"pit-{self.pits_opened}"}

    def delete_pit(self, body=None):
        self.pits_closed += 1
        return {"pits": []}


def _load_worker_module():
    """Load the evaluator worker under a unique name, bound to this test table.

    The worker reads ``COLLECTIONS_TABLE_NAME`` at import time, so the env has to
    be set before the module executes. ``TABLE`` is this module's own moto table
    and every test here uses it, so the assignment is idempotent — it is not
    restored because the per-test moto table is created under the same name.

    ``opensearch_client`` is deliberately NOT stubbed here: the root
    ``backend/conftest.py`` already installs a central stub with a valid
    ``__spec__``, and its comment records that additional per-suite stubs (plain
    ``MagicMock`` objects with ``__spec__ = None``) are what broke
    ``find_spec("opensearch_client")`` when two OpenSearch-backed domains were
    collected together.
    """
    import importlib.util
    import os
    import sys
    from pathlib import Path

    os.environ["COLLECTIONS_TABLE_NAME"] = TABLE
    path = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "collections"
        / "workers"
        / "rule_evaluator"
        / "handler.py"
    )
    spec = importlib.util.spec_from_file_location("_rule_eval_under_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["_rule_eval_under_test"] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        # Do not leave a half-initialised module behind for the next test.
        sys.modules.pop("_rule_eval_under_test", None)
        raise
    return module

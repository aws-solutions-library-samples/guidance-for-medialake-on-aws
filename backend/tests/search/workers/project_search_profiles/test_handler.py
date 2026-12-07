"""Profile projection worker tests.

The worker is the seam that keeps Config off the search query path. Two properties
matter more than the happy path:

* **Idempotent** — EventBridge is at-least-once, so applying an event twice must
  be indistinguishable from applying it once.
* **Order-independent** — delivery order is not guaranteed, so a stale redelivery
  must not roll a newer publish backwards. That failure would be invisible: search
  would quietly serve an older profile.
"""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

TABLE = "search-config-test"


def _published_event(revision=2, status="published", profile_id="sp-1", tenant="t-1"):
    """A SearchProfilePublished detail, shaped as Config emits it."""
    return {
        "tenant_id": tenant,
        "profile_id": profile_id,
        "revision": revision,
        "status": status,
        "performed_by": "admin@example.com",
        "profile": {
            "profileId": profile_id,
            "revision": revision,
            "status": status,
            "display": {"name": f"Profile r{revision}", "allowUserSelection": True},
            "availability": {"selectionPermission": None, "allowUserDefault": True},
            "targets": ["assets"],
            "retrievalPolicy": {
                # No `searchMode` on the wire: it is derived from the channels
                # so a wire value would be a second authority for one fact.
                "showSemanticToggle": False,
                "keyword": {
                    "syntax": {"implicitOperator": "and", "maxTerms": 20, "maxOrGroups": 8},
                },
            },
            # Keyword fields live on the CHANNEL, because a field is bound in exactly
            # one projection.
            "channels": [
                {
                    "channelId": "assets",
                    "projection": "asset",
                    "kind": "lexical",
                    "keywordFields": [{"fieldId": "fld-a-title", "boost": 3.0}],
                }
            ],
            "facets": [{"fieldId": "fld-a-status", "control": "multiselect"}],
            "sorts": [{"fieldId": "fld-a-title", "defaultOrder": "asc"}],
            "inlineCommands": [],
            "rankingRules": [],
            "suggestFieldIds": [],
            "degradations": [],
        },
    }


@pytest.fixture
def worker(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("SEARCH_CONFIG_TABLE_NAME", TABLE)
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        from infra import profile_store
        from workers.project_search_profiles import handler as mod

        profile_store._dynamodb = None
        yield mod, profile_store
        profile_store._dynamodb = None


class TestProjection:
    def test_published_event_creates_the_local_row(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        action = mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event())
        assert action == "projected"

        projected = store.get_profile("t-1", "sp-1")
        assert projected is not None
        assert projected.revision == 2
        assert projected.status.value == "published"
        assert [b.field_id for b in projected.keyword_fields] == ["fld-a-title"]
        assert projected.keyword_fields[0].boost == 3.0

    def test_projection_is_idempotent(self, worker):
        """At-least-once delivery means the same event can arrive twice."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        assert len(store.list_profiles("t-1")) == 1

    def test_degraded_and_blocked_are_also_projected(self, worker):
        """Search must KNOW about a blocked profile so resolution can fall through
        to the tenant default instead of treating it as absent."""
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(
            EventTypes.SEARCH_PROFILE_BLOCKED,
            _published_event(revision=3, status="blocked"),
        )
        assert store.get_profile("t-1", "sp-1").status.value == "blocked"

    def test_archived_is_projected(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(
            EventTypes.SEARCH_PROFILE_ARCHIVED,
            _published_event(revision=4, status="archived"),
        )
        assert store.get_profile("t-1", "sp-1").status.value == "archived"


class TestOrderIndependence:
    def test_a_stale_redelivery_cannot_roll_back_a_newer_revision(self, worker):
        """The silent-failure case: without this guard, an out-of-order replay would
        quietly restore an older profile and search would serve it."""
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(revision=5))
        action = mod.process_event(
            EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(revision=2)
        )

        assert action == "stale"
        assert store.get_profile("t-1", "sp-1").revision == 5

    def test_a_newer_revision_wins(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(revision=2))
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(revision=6))
        assert store.get_profile("t-1", "sp-1").revision == 6

    def test_equal_revision_is_reapplied_not_rejected(self, worker):
        """Equal revision means a retry of the same event; converging on its content
        is correct and keeps the mirror self-healing."""
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(revision=2))
        action = mod.process_event(
            EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(revision=2)
        )
        assert action == "projected"


class TestLifecycleEvents:
    def test_delete_removes_the_local_row(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event())
        action = mod.process_event(
            EventTypes.SEARCH_PROFILE_DELETED, {"tenant_id": "t-1", "profile_id": "sp-1"}
        )
        assert action == "deleted"
        assert store.get_profile("t-1", "sp-1") is None

    def test_default_change_sets_the_pointer(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        action = mod.process_event(
            EventTypes.SEARCH_DEFAULT_PROFILE_CHANGED,
            {"tenant_id": "t-1", "profile_id": "sp-1"},
        )
        assert action == "default_set"
        assert store.get_default_profile_id("t-1") == "sp-1"

    def test_unrelated_detail_type_is_ignored(self, worker):
        """The queue may receive the whole media-lake.config source."""
        mod, _ = worker
        assert mod.process_event("SomethingElseEntirely", _published_event()) == "ignored"

    def test_malformed_event_is_skipped_not_retried_forever(self, worker):
        """A message with no addressable target can never succeed; retrying it
        until the DLQ only delays the inevitable and hides real failures."""
        mod, _ = worker
        assert mod.process_event("SearchProfilePublished", {}) == "skipped"


class TestTenantIsolation:
    def test_projection_is_tenant_scoped(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(tenant="t-1"))
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(tenant="t-2"))

        assert [p.tenant_id for p in store.list_profiles("t-1")] == ["t-1"]
        assert [p.tenant_id for p in store.list_profiles("t-2")] == ["t-2"]


class TestNoCrossDomainCall:
    def test_the_event_carries_the_whole_profile(self, worker):
        """If the event were id-only the worker would have to call Config back,
        reintroducing the dependency the event exists to remove."""
        mod, store = worker
        from shared_utilities import EventTypes

        # No network/table access to Config is configured in this test at all, so a
        # callback would fail outright.
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event())
        assert store.get_profile("t-1", "sp-1").name == "Profile r2"

    def test_worker_imports_no_config_module(self):
        import inspect

        from workers.project_search_profiles import handler as mod

        source = inspect.getsource(mod)
        assert "config.domain" not in source
        assert "search_profile_repository" not in source


class TestBlendedProfileFields:
    """The unified profile carries two things a per-kind one never had: BOTH targets
    and the per-kind score multipliers. Both cross the boundary in the event payload,
    so a projection that drops them leaves search executing a subtly different
    profile from the one an administrator published — with nothing anywhere to say so.
    """

    def test_both_targets_survive_the_projection(self, worker):
        """`targets` compiles into the `document_kind` filter, so losing `segments`
        here silently turns a blended profile back into an asset-only one."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["targets"] = ["assets", "segments"]
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)
        assert store.get_profile("t-1", "sp-1").targets == ("assets", "segments")

    def test_a_facet_label_survives_the_projection(self, worker):
        """The search route reads the label off the projected profile, so a label dropped
        here means the filter panel shows the field's wire name while the published profile
        says otherwise."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["facets"] = [
            {"fieldId": "fld-a-status", "control": "multiselect", "label": "  Status  "},
            {"fieldId": "fld-a-year", "control": "range"},
        ]
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        facets = store.get_profile("t-1", "sp-1").facets
        assert [(f.field_id, f.label) for f in facets] == [
            ("fld-a-status", "Status"),
            ("fld-a-year", None),
        ]

    def test_the_merge_policy_survives_the_projection(self, worker):
        """The route reads the span off the projected profile, so a policy dropped here
        means search merges on the default while the published profile says otherwise —
        and the two never disagree out loud."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["momentMerge"] = {"enabled": True, "maxSpanSeconds": 12.5}
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        projected = store.get_profile("t-1", "sp-1")
        assert projected.merge_moments is True
        assert projected.max_moment_span_seconds == 12.5

    def test_merging_switched_off_survives_the_projection(self, worker):
        """`bool(merge.get("enabled", True))` defaults to ON, so losing this would switch
        merging back on for every profile that disabled it."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["momentMerge"] = {"enabled": False, "maxSpanSeconds": 30.0}
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        assert store.get_profile("t-1", "sp-1").merge_moments is False

    def test_an_event_without_a_merge_block_projects_the_default_span(self, worker):
        """A profile published before the merge policy existed carries no `momentMerge`.
        Projecting ``0.0`` there would switch merging ON with a span that can never merge
        anything — the feature enabled and inert, reported nowhere."""
        mod, store = worker
        from domain.profile import DEFAULT_MAX_MOMENT_SPAN_SECONDS

        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event())

        projected = store.get_profile("t-1", "sp-1")
        assert projected.merge_moments is True
        assert projected.max_moment_span_seconds == DEFAULT_MAX_MOMENT_SPAN_SECONDS

    def test_a_zero_span_in_the_payload_is_not_honoured(self, worker):
        """``0`` cannot be published — the gate blocks it — so a ``0`` arriving here is a
        malformed or hand-edited payload. Falling back to the default keeps the merge
        working rather than silently inert."""
        mod, store = worker
        from domain.profile import DEFAULT_MAX_MOMENT_SPAN_SECONDS

        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["momentMerge"] = {"enabled": True, "maxSpanSeconds": 0}
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        span = store.get_profile("t-1", "sp-1").max_moment_span_seconds
        assert span == DEFAULT_MAX_MOMENT_SPAN_SECONDS


class TestTheFusionSettingsSurviveTheProjection:
    """The query path reads fusion off the PROJECTED profile, so a block dropped here
    means search fuses on defaults while the published profile shows the operator's tuned
    values — and relevance has no visible ground truth, so nothing ever disagrees out
    loud."""

    def test_the_whole_block_survives(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["fusion"] = {
            "strategy": "rrf",
            "rrfK": 12,
            "normalization": "l2",
            "combination": "harmonic",
            "channelWeights": {"segments": 2.5},
            "depth": 450,
        }
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        fusion = store.get_profile("t-1", "sp-1").fusion
        assert fusion.rrf_k == 12
        assert fusion.normalization.value == "l2"
        assert fusion.combination.value == "harmonic"
        assert fusion.channel_weights == {"segments": 2.5}
        assert fusion.depth == 450

    def test_a_payload_without_a_fusion_block_projects_the_defaults(self, worker):
        """A profile published before fusion existed carries no block. Projecting zeros
        there would materialize nothing and invert the ordering at once."""
        mod, store = worker
        from domain.profile import DEFAULT_FUSION_DEPTH, DEFAULT_RRF_K

        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event())

        fusion = store.get_profile("t-1", "sp-1").fusion
        assert fusion.rrf_k == DEFAULT_RRF_K
        assert fusion.depth == DEFAULT_FUSION_DEPTH

    def test_an_unknown_strategy_does_not_lose_the_profile(self, worker):
        """A payload from a newer publisher must not make a whole profile unprojectable —
        an unprojected profile takes every search it serves offline."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["fusion"] = {"strategy": "learned_to_rank", "rrfK": 30}
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        fusion = store.get_profile("t-1", "sp-1").fusion
        assert fusion.strategy.value == "rrf"
        # The rest of the block still lands: one unreadable value must not discard the
        # settings beside it.
        assert fusion.rrf_k == 30

    def test_one_unreadable_weight_drops_only_that_weight(self, worker):
        """The other channels were tuned deliberately; dropping them too would silently
        retune the profile."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["fusion"] = {"channelWeights": {"assets": "nonsense", "segments": 2.0}}
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        assert store.get_profile("t-1", "sp-1").fusion.channel_weights == {"segments": 2.0}

    def test_an_out_of_range_value_is_projected_as_authored_not_clamped(self, worker):
        """Clamping would invent a setting nobody chose and report nothing. The publish
        gate is what refuses a bad range, so this reader must not quietly make it valid."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["fusion"] = {"depth": 99999}
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        assert store.get_profile("t-1", "sp-1").fusion.depth == 99999


class TestEveryAuthoredFieldSurvivesTheProjection:
    """Raised in review: three fields the publisher emits were never read back.

    Each one is stored by `profile_to_item` and restored by `item_to_profile`, so the
    round-trip through DynamoDB was correct — the loss happened one step earlier, in
    `_profile_from_event`, which simply never looked at them. That shape of bug is
    invisible from either end: Config shows the authored value, the store shows a
    valid-looking row, and only the two together reveal the default substituted in
    between.
    """

    def test_an_inline_commands_kind_is_projected(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["inlineCommands"] = [
            {
                "commandId": "cmd-rights",
                "kind": "documentBoost",  # NOT the "searchFilter" default
                "label": "Rights",
                "fieldIds": ["fld-a-status"],
            }
        ]
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        projected = store.get_profile("t-1", "sp-1")
        assert projected.inline_commands[0].kind == "documentBoost"

    def test_a_ranking_rules_kind_is_projected(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["rankingRules"] = [
            {
                "ruleId": "rr-1",
                "kind": "searchFilter",  # NOT the "documentBoost" default
                "when": {"fieldId": "fld-a-status", "operator": "equals", "value": "active"},
                "boost": 2.5,
            }
        ]
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        projected = store.get_profile("t-1", "sp-1")
        assert projected.ranking_rules[0].kind == "searchFilter"
        assert projected.ranking_rules[0].boost == 2.5

    def test_degradations_are_projected_with_their_reasons(self, worker):
        """A mirrored `published_degraded` profile carried the STATUS but no reasons,
        so the surface that explains "why is this degraded?" had nothing to show."""
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event(revision=7, status="published_degraded")
        event["profile"]["degradations"] = [
            {
                "kind": "fieldNotProvisioned",
                "reason": "projectionBindingMissing",
                "fieldId": "fld-a-rights",
                "feature": "facet",
                "detail": "field not bound in revision 4",
                "userVisible": True,
            }
        ]
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        projected = store.get_profile("t-1", "sp-1")
        assert len(projected.degradations) == 1
        degradation = projected.degradations[0]
        assert degradation.kind.value == "fieldNotProvisioned"
        assert degradation.reason == "projectionBindingMissing"
        assert degradation.field_id == "fld-a-rights"
        assert degradation.feature == "facet"
        assert degradation.user_visible is True

    def test_the_pre_6_3_wire_value_is_still_accepted(self, worker):
        """Config and Search deploy INDEPENDENTLY.

        A Config Lambda still on the old build publishes ``fieldUnavailable`` while
        this worker is already on the new one. Without the alias that degradation fails
        the known-kinds filter and is SILENTLY DROPPED — projecting a
        `published_degraded` profile with an empty reasons list, which renders as a
        healthy profile. Tolerating an unknown kind from a *newer* publisher is a
        deliberate trade; dropping one we renamed ourselves is a blind spot we made.
        """
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event(revision=7, status="published_degraded")
        event["profile"]["degradations"] = [
            {
                "kind": "fieldUnavailable",
                "reason": "projectionBindingMissing",
                "fieldId": "fld-a-rights",
                "feature": "facet",
                "userVisible": True,
            }
        ]
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        projected = store.get_profile("t-1", "sp-1")
        assert len(projected.degradations) == 1, (
            "the legacy kind was dropped, so a degraded profile projects as healthy"
        )
        # Mapped to the provisioning kind, never the profile-decision one: guessing
        # `fieldNotEnabled` would tell an admin to edit a profile that is fine.
        assert projected.degradations[0].kind.value == "fieldNotProvisioned"
        assert projected.degradations[0].reason == "projectionBindingMissing"

    def test_an_unknown_degradation_kind_does_not_lose_the_profile(self, worker):
        """A newer publisher may name a kind this revision has never heard of.

        Dropping the one reason is recoverable; failing the projection would leave
        search without the profile at all, which is not.
        """
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["degradations"] = [
            {"kind": "somethingInventedLater", "reason": "whoKnows"},
            {"kind": "termsTruncated", "reason": "maxTerms"},
        ]
        action = mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        assert action == "projected"
        projected = store.get_profile("t-1", "sp-1")
        assert [d.kind.value for d in projected.degradations] == ["termsTruncated"]


class TestTheStaleGuardIsEnforcedByTheWrite:
    """The ordering rule has to be a condition on the PUT, not a preceding read.

    A read-then-write pair is not a guard: EventBridge is at-least-once and unordered
    and records can run concurrently across invocations, so two deliveries for one
    profile could both read the older row, both pass the check, and let the LOWER
    revision land last. The losing write logged success, so nothing showed the mirror
    had gone backwards.
    """

    def test_the_store_rejects_an_older_revision_without_being_asked(self, worker):
        """Called directly, bypassing the handler — the store itself must refuse."""
        _mod, store = worker
        from domain.profile import ProfileStatus, SearchProfile

        def _profile(revision):
            return SearchProfile(
                profile_id="sp-guard",
                tenant_id="t-1",
                name=f"r{revision}",
                status=ProfileStatus.PUBLISHED,
                revision=revision,
            )

        assert store.put_profile_projection(_profile(5)) is True
        # The stale writer never read the newer row, so no caller-side check could
        # have stopped it.
        assert store.put_profile_projection(_profile(2)) is False
        assert store.get_profile("t-1", "sp-guard").revision == 5
        # Equal revision still converges (at-least-once retry of the same event).
        assert store.put_profile_projection(_profile(5)) is True


class TestTheDefaultPointerCannotBeOverwrittenByAProfile:
    """`SEARCHPROFILE#DEFAULT` is the tenant-default POINTER row's sort key.

    A profile whose id is literally `DEFAULT` would write that same SK, overwriting the
    pointer — and `list_profiles` filters that SK out as the pointer, so the profile
    would be invisible in the listing too. The tenant default would be lost with no
    error raised anywhere.
    """

    def test_the_key_builder_refuses_the_colliding_id(self, worker):
        _mod, store = worker

        with pytest.raises(ValueError, match="collides with the tenant-default pointer"):
            store._sk("DEFAULT")

    def test_a_normal_id_is_unaffected(self, worker):
        _mod, store = worker
        assert store._sk("sp-1") == "SEARCHPROFILE#sp-1"
        assert store._sk("default") == "SEARCHPROFILE#default"

    def test_the_pointer_survives_a_projection_attempt(self, worker):
        _mod, store = worker
        from shared_utilities import EventTypes

        store.set_default_profile("t-1", "sp-real")
        with pytest.raises(ValueError):
            _mod.process_event(
                EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event(profile_id="DEFAULT")
            )
        assert store.get_default_profile_id("t-1") == "sp-real"


class TestAVectorChannelSurvivesProjection:
    """The projector is the FOURTH place a vector channel's route has to be carried.

    The field crosses four boundaries between an operator's edit and a query:

      1. the config authoring endpoint parses ``routeAlias`` from the request
      2. the published EVENT carries it (the same wire serializer)
      3. this projector rebuilds the channel from that event
      4. the search profile store persists it

    Dropping it at step 3 was silent and total, and it is worth recording exactly how
    it presented: the profile projected with ``searchMode: hybrid`` and the Semantic
    toggle available — both correctly derived, because a vector channel WAS declared —
    while every vector channel arrived with no address. So
    ``vector_channels_are_executable`` said no and the capabilities endpoint reported
    ``semanticRetrievalUnavailable`` on a profile that had just been authored
    correctly and published successfully. Every layer looked right on its own.
    """

    def _event_with_vector_channel(self, **channel_overrides):
        event = _published_event()
        channel = {
            "channelId": "video-text",
            "projection": "asset",
            "kind": "vector",
            "keywordFields": [],
            "routeAlias": "video-text-segment",
            "modelId": "twelvelabs.marengo-embed-3-0-v1:0",
            "modelVersion": "3.0",
            "dimensions": 512,
            "retrieveDepth": 50,
            "modalities": ["video"],
        }
        channel.update(channel_overrides)
        event["profile"]["channels"] = [event["profile"]["channels"][0], channel]
        return event

    def test_the_route_alias_is_projected(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, self._event_with_vector_channel())

        projected = store.get_profile("t-1", "sp-1")
        vector = next(c for c in projected.channels if c.is_vector)
        assert vector.route_alias == "video-text-segment"

    def test_the_encoder_is_projected_with_it(self, worker):
        """Useless without each other: the route says WHERE to search, the model says
        in WHICH space. A channel with one and not the other is unrunnable, and
        ``vector_channels_are_executable`` requires all three."""
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, self._event_with_vector_channel())

        vector = next(c for c in store.get_profile("t-1", "sp-1").channels if c.is_vector)
        assert vector.model_id == "twelvelabs.marengo-embed-3-0-v1:0"
        assert vector.model_version == "3.0"
        assert vector.dimensions == 512

    def test_the_projected_profile_is_actually_executable(self, worker):
        """The end-to-end assertion, and the one that would have caught the drop.

        Asserting the field survived is necessary but not sufficient — what the query
        path asks is whether the channel can RUN. This checks the same predicate the
        capabilities endpoint reports.
        """
        mod, store = worker
        from domain.profile import SearchMode, semantic_is_executable

        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, self._event_with_vector_channel())

        projected = store.get_profile("t-1", "sp-1")
        assert projected.search_mode is SearchMode.HYBRID
        assert semantic_is_executable(projected) is True

    def test_a_vector_channel_with_no_route_projects_as_unexecutable(self, worker):
        """The degradation stays honest rather than becoming a crash: the profile is
        still readable and still hybrid, but the semantic half reports unavailable."""
        mod, store = worker
        from domain.profile import semantic_is_executable

        from shared_utilities import EventTypes

        event = self._event_with_vector_channel(routeAlias=None)
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)

        projected = store.get_profile("t-1", "sp-1")
        assert next(c for c in projected.channels if c.is_vector).route_alias is None
        assert semantic_is_executable(projected) is False


class TestChannelSyntaxIsProjected:
    """The entity lane's grammar override crosses the same four boundaries a
    vector route does, and dropping it anywhere silently reverts the lane to implicit AND."""

    def _event(self, syntax):
        event = _published_event()
        channel = dict(event["profile"]["channels"][0])
        channel.update({"channelId": "entity", "projection": "entity"})
        if syntax is not None:
            channel["syntax"] = syntax
        event["profile"]["channels"] = [event["profile"]["channels"][0], channel]
        return event

    def _projected(self, worker, event):
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)
        return store.get_profile("t-1", "sp-1")

    def test_an_override_is_projected_and_stored(self, worker):
        profile = self._projected(worker, self._event({"implicitOperator": "or"}))
        entity = profile.channel("entity")
        assert entity.syntax is not None
        assert entity.syntax.implicit_operator == "or"
        # And through the store's own write/read, which is the fourth boundary.
        from infra.profile_store import item_to_profile, profile_to_item

        stored = item_to_profile(profile_to_item(profile))
        assert stored.channel("entity").syntax == entity.syntax

    def test_no_override_projects_as_none(self, worker):
        profile = self._projected(worker, self._event(None))
        assert profile.channel("entity").syntax is None
        assert profile.syntax_for(profile.channel("entity")) is profile.syntax


class TestScopeIsProjected:
    """The scope policy crosses the projector and the store intact."""

    def test_scope_is_projected_and_stored(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        event = _published_event()
        event["profile"]["scope"] = {"defaultScope": "assets", "userSelectable": False}
        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, event)
        profile = store.get_profile("t-1", "sp-1")
        assert profile.scope.as_dict() == {"defaultScope": "assets", "userSelectable": False}

        from infra.profile_store import item_to_profile, profile_to_item

        assert item_to_profile(profile_to_item(profile)).scope == profile.scope

    def test_absent_scope_is_all_and_selectable(self, worker):
        mod, store = worker
        from shared_utilities import EventTypes

        mod.process_event(EventTypes.SEARCH_PROFILE_PUBLISHED, _published_event())
        assert store.get_profile("t-1", "sp-1").scope.as_dict() == {
            "defaultScope": "all",
            "userSelectable": True,
        }

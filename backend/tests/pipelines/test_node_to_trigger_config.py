"""Tests for _node_to_trigger_config — trigger node -> TriggerConfig mapping.

Regression coverage for the bug where connector/service/pipeline event triggers
deployed with an empty EventBridge pattern (PutRule ValidationException) because
only manual-trigger nodes had a pattern built. Each trigger node type must now
yield a valid event pattern (or a schedule expression for schedule triggers).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

# Ensure backend/src/pipelines is importable (bare domain.* / workers.* imports)
_src = str(Path(__file__).resolve().parents[2] / "src" / "pipelines")
if _src not in sys.path:
    sys.path.insert(0, _src)

from pipelines.workers.deploy_pipeline.handler import _node_to_trigger_config

TENANT = "t-123"
PIPELINE = "pipe-abc"


def _node(node_type: str, configuration: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(node_type=node_type, configuration=configuration or {})


class TestConnectorEventTrigger:
    def test_builds_pattern_from_event_types(self):
        tc = _node_to_trigger_config(
            _node("connector-event-trigger", {"event_types": ["ObjectIngested"]}),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert tc.event_pattern is not None, "connector-event-trigger must get an event pattern"
        assert tc.event_pattern["source"] == ["media-lake.connectors"]
        assert tc.event_pattern["detail-type"] == ["ObjectIngested"]
        assert tc.event_pattern["detail"]["tenant_id"] == [TENANT]

    def test_includes_connector_filter(self):
        tc = _node_to_trigger_config(
            _node(
                "connector-event-trigger",
                {"event_types": ["ObjectIngested"], "connectors": ["conn-1"]},
            ),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert tc.event_pattern["detail"]["connector_id"] == ["conn-1"]


class TestOtherTriggerTypes:
    def test_manual_trigger_pattern(self):
        tc = _node_to_trigger_config(
            _node("manual-trigger"), pipeline_id=PIPELINE, tenant_id=TENANT
        )
        assert tc.event_pattern["detail-type"] == ["PipelineTriggerRequested"]
        assert tc.event_pattern["detail"]["pipeline_id"] == [PIPELINE]
        assert tc.event_pattern["detail"]["tenant_id"] == [TENANT]

    def test_connector_ingest_trigger_pattern(self):
        tc = _node_to_trigger_config(
            _node("connector-ingest-trigger"), pipeline_id=PIPELINE, tenant_id=TENANT
        )
        assert tc.event_pattern["source"] == ["media-lake.connectors"]
        assert tc.event_pattern["detail-type"] == ["ObjectIngested"]

    def test_service_event_trigger_pattern(self):
        tc = _node_to_trigger_config(
            _node(
                "service-event-trigger",
                {"service": "media-lake.assets", "event_types": ["AssetCreated"]},
            ),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert tc.event_pattern["source"] == ["media-lake.assets"]
        assert tc.event_pattern["detail-type"] == ["AssetCreated"]

    def test_pipeline_event_trigger_pattern(self):
        tc = _node_to_trigger_config(
            _node(
                "pipeline-event-trigger",
                {"source_pipeline_id": "pipe-up", "event_type": "PipelineCompleted"},
            ),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert tc.event_pattern["detail"]["pipeline_id"] == ["pipe-up"]
        assert tc.event_pattern["detail-type"] == ["PipelineCompleted"]


class TestScheduleAndExplicit:
    def test_schedule_trigger_has_no_event_pattern(self):
        tc = _node_to_trigger_config(
            _node("schedule-trigger", {"schedule_expression": "rate(1 hour)"}),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert tc.event_pattern is None
        assert tc.schedule_expression == "rate(1 hour)"

    def test_explicit_event_pattern_is_respected(self):
        explicit = {"source": ["custom"], "detail-type": ["X"], "detail": {"tenant_id": [TENANT]}}
        tc = _node_to_trigger_config(
            _node("connector-event-trigger", {"event_pattern": explicit}),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert tc.event_pattern == explicit


# ---------------------------------------------------------------------------
# Deploy-time trigger correctness (story A1-3)
# ---------------------------------------------------------------------------

from pipelines.workers.deploy_pipeline.handler import (  # noqa: E402
    _SUBJECT_BEARING_TRIGGERS,
    _trigger_can_supply_subject,
    _validate_trigger_patterns,
)


def _trigger(
    node_type: str, configuration: dict | None = None, alias: str = "t"
) -> SimpleNamespace:
    return SimpleNamespace(
        node_type=node_type,
        configuration=configuration or {},
        alias=alias,
        instance_id=f"n_{alias}",
    )


class TestSubjectBearingTriggers:
    def test_representation_registered_trigger_supplies_a_subject(self):
        """Its event names asset_id and the worker synthesises the subject from it.

        It was missing from the set, so a pipeline whose only trigger was this node
        was refused at deploy for a subject it would in fact receive.
        """
        assert "representation-registered-trigger" in _SUBJECT_BEARING_TRIGGERS
        assert _trigger_can_supply_subject([_trigger("representation-registered-trigger")])

    def test_pipeline_event_trigger_supplies_a_subject(self):
        """Backed by ExecutionCompleted/Failed carrying asset_ids (story A1-2)."""
        assert _trigger_can_supply_subject([_trigger("pipeline-event-trigger")])

    def test_schedule_trigger_supplies_no_subject(self):
        assert not _trigger_can_supply_subject([_trigger("schedule-trigger")])


class TestValidateTriggerPatternsAtDeploy:
    def test_valid_patterns_pass(self):
        nodes = [
            _trigger("connector-ingest-trigger", {"asset_types": ["video"]}, alias="ingest"),
            _trigger(
                "service-event-trigger",
                {
                    "service": "media-lake.assets",
                    "event_types": ["AssetMetadataUpdated"],
                    "detail_filter": {"namespace": ["speech.diarization"], "grain": ["whole"]},
                },
                alias="meta",
            ),
        ]
        assert _validate_trigger_patterns(nodes, pipeline_id=PIPELINE, tenant_id=TENANT) is None

    def test_schedule_trigger_is_skipped(self):
        nodes = [_trigger("schedule-trigger", {"schedule_expression": "rate(1 hour)"})]
        assert _validate_trigger_patterns(nodes, pipeline_id=PIPELINE, tenant_id=TENANT) is None

    def test_scalar_detail_filter_value_fails_in_validate_not_putrule(self):
        """EventBridge wants arrays; a bare string used to surface only at PutRule."""
        nodes = [
            _trigger(
                "service-event-trigger",
                {
                    "service": "media-lake.assets",
                    "event_types": ["AssetMetadataUpdated"],
                    "detail_filter": {"namespace": "speech.diarization"},
                },
                alias="meta",
            )
        ]
        err = _validate_trigger_patterns(nodes, pipeline_id=PIPELINE, tenant_id=TENANT)
        assert err is not None
        assert err.code == "PIPE_008"
        assert err.stage == "validate"
        assert "meta" in err.message

    def test_explicit_event_pattern_with_unknown_top_level_key_fails(self):
        nodes = [
            _trigger(
                "service-event-trigger",
                {"event_pattern": {"source": ["media-lake.assets"], "bogus": ["x"]}},
                alias="raw",
            )
        ]
        err = _validate_trigger_patterns(nodes, pipeline_id=PIPELINE, tenant_id=TENANT)
        assert err is not None
        assert err.code == "PIPE_008"
        assert "bogus" in err.message

    def test_tenant_id_override_in_detail_filter_is_dropped_and_pattern_still_valid(self):
        """The builder ignores a caller-supplied tenant_id (tenant isolation); validation passes."""
        node = _trigger(
            "service-event-trigger",
            {
                "service": "media-lake.assets",
                "event_types": ["AssetMetadataUpdated"],
                "detail_filter": {"tenant_id": ["other-tenant"], "grain": ["whole"]},
            },
            alias="scoped",
        )
        assert _validate_trigger_patterns([node], pipeline_id=PIPELINE, tenant_id=TENANT) is None
        tc = _node_to_trigger_config(node, pipeline_id=PIPELINE, tenant_id=TENANT)
        assert tc.event_pattern["detail"]["tenant_id"] == [TENANT]


# ---------------------------------------------------------------------------
# asset-conditions-trigger at deploy (story A1-5; per-condition rules are A2-2)
# ---------------------------------------------------------------------------

from pipelines.workers.deploy_pipeline.handler import (  # noqa: E402
    DeployError,
    _compound_trigger_conditions_env,
    _subject_expansion_env,
    _subject_kinds_env,
)

COMPOUND_CFG = {
    "conditions": [
        {
            "id": "proxy",
            "kind": "representation",
            "purposes": ["proxy/viewing"],
            "componentKinds": ["video"],
        },
        {"id": "diarization", "kind": "metadata", "namespace": "speech.diarization"},
    ],
    "pairing": {"requireSharedSource": True},
}


class TestAssetConditionsTriggerAtDeploy:
    def test_one_rule_per_condition_named_by_condition_id(self):
        """Story A2-2: no union rule. Each condition compiles to its own rule."""
        tc = _node_to_trigger_config(
            _trigger("asset-conditions-trigger", COMPOUND_CFG, alias="join"),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert tc.event_pattern is None
        specs = tc.rule_specs()
        assert [s.rule_id for s in specs] == ["proxy", "diarization"]
        proxy, meta = specs
        assert set(proxy.event_pattern["detail-type"]) == {
            "RepresentationRegistered",
            "RepresentationSuperseded",
        }
        assert proxy.event_pattern["detail"]["purposes"] == ["proxy/viewing"]
        assert proxy.event_pattern["detail"]["components"] == {"kind": ["video"]}
        assert set(meta.event_pattern["detail-type"]) == {
            "AssetMetadataUpdated",
            "MetadataAliasUpdated",
        }
        assert meta.event_pattern["detail"]["namespace"] == ["speech.diarization"]
        assert meta.event_pattern["detail"]["tenant_id"] == [TENANT]

    def test_single_event_trigger_compiles_to_one_unnamed_rule(self):
        tc = _node_to_trigger_config(
            _trigger("connector-ingest-trigger", {"asset_types": ["video"]}),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        specs = tc.rule_specs()
        assert len(specs) == 1 and specs[0].rule_id == ""
        assert specs[0].event_pattern == tc.event_pattern

    def test_env_carries_the_compiled_conditions(self):
        env = _compound_trigger_conditions_env([_trigger("asset-conditions-trigger", COMPOUND_CFG)])
        import json

        assert json.loads(env) == {
            "conditions": COMPOUND_CFG["conditions"],
            "pairing": {"requireSharedSource": True},
        }

    def test_env_is_empty_for_single_event_triggers(self):
        assert _compound_trigger_conditions_env([_trigger("connector-ingest-trigger")]) == ""

    def test_bad_condition_config_fails_in_validate(self):
        bad = {"conditions": [{"id": "only", "kind": "metadata", "namespace": "x"}]}
        err = _validate_trigger_patterns(
            [_trigger("asset-conditions-trigger", bad, alias="join")],
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert err is not None and err.code == "PIPE_008" and "join" in err.message

    def test_compound_trigger_must_be_the_only_trigger(self):
        nodes = [
            _trigger("connector-ingest-trigger", alias="ingest"),
            _trigger("asset-conditions-trigger", COMPOUND_CFG, alias="join"),
        ]
        err = _validate_trigger_patterns(nodes, pipeline_id=PIPELINE, tenant_id=TENANT)
        assert err is not None and err.stage == "validate"
        assert "only trigger" in err.message

    def test_compound_trigger_is_subject_bearing(self):
        assert _trigger_can_supply_subject([_trigger("asset-conditions-trigger", COMPOUND_CFG)])


# ---------------------------------------------------------------------------
# metadata-trigger at deploy (content routing: run downstream on label values)
# ---------------------------------------------------------------------------

METADATA_CFG = {
    "namespace": "blk-routing",
    "where": [{"field": "editorialDomain", "op": "in", "values": ["news"]}],
    "watchFields": ["editorialDomain", "programForm"],
    "rerun": "once",
}


class TestMetadataTriggerAtDeploy:
    def test_one_named_rule_on_production_alias_moves(self):
        tc = _node_to_trigger_config(
            _trigger("metadata-trigger", METADATA_CFG, alias="routed"),
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert tc.event_pattern is None
        (spec,) = tc.rule_specs()
        assert spec.rule_id == "metadata"
        assert spec.event_pattern["detail-type"] == ["MetadataAliasUpdated"]
        assert spec.event_pattern["detail"] == {
            "tenant_id": [TENANT],
            "namespace": ["blk-routing"],
            "grain": ["whole"],
            "alias": ["production"],
        }

    def test_env_carries_the_compiled_metadata_value_spec(self):
        import json

        env = json.loads(
            _compound_trigger_conditions_env([_trigger("metadata-trigger", METADATA_CFG)])
        )
        assert env["mode"] == "metadata_value" and env["rerun"] == "once"
        (cond,) = env["conditions"]
        assert cond["id"] == "metadata" and cond["namespace"] == "blk-routing"
        assert cond["where"] == METADATA_CFG["where"] and cond["watchFields"] == [
            "editorialDomain",
            "programForm",
        ]

    def test_bad_predicate_fails_in_validate(self):
        bad = dict(METADATA_CFG, where=[{"field": "x", "op": "like", "value": 1}])
        err = _validate_trigger_patterns(
            [_trigger("metadata-trigger", bad, alias="routed")],
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert err is not None and err.code == "PIPE_008" and "op" in err.message

    def test_needs_where_or_watch_fields(self):
        err = _validate_trigger_patterns(
            [_trigger("metadata-trigger", {"namespace": "blk-routing"}, alias="routed")],
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert err is not None and "where" in err.message

    def test_at_most_one_stateful_trigger(self):
        nodes = [
            _trigger("metadata-trigger", METADATA_CFG, alias="a"),
            _trigger("asset-conditions-trigger", COMPOUND_CFG, alias="b"),
        ]
        err = _validate_trigger_patterns(nodes, pipeline_id=PIPELINE, tenant_id=TENANT)
        assert err is not None and "at most one" in err.message

    def test_is_subject_bearing(self):
        assert _trigger_can_supply_subject([_trigger("metadata-trigger", METADATA_CFG)])


class TestMetadataTriggerLoopDetection:
    def test_listens_to_its_namespace(self):
        from domain.trigger_loops import FACT_NAMESPACE, Fact, listened_facts

        facts = listened_facts([_trigger("metadata-trigger", METADATA_CFG, alias="routed")])
        assert Fact(FACT_NAMESPACE, "blk-routing") in facts.facts


# ---------------------------------------------------------------------------
# Rules-per-bus quota (story A2-2, finding N4)
# ---------------------------------------------------------------------------

from unittest.mock import MagicMock  # noqa: E402

from pipelines.workers.deploy_pipeline.handler import _validate_rule_quota  # noqa: E402


def _events_with(rule_count: int) -> MagicMock:
    """A fake EventBridge client whose bus already holds ``rule_count`` rules, paged."""
    client = MagicMock()
    pages = []
    remaining = rule_count
    while remaining > 0:
        n = min(100, remaining)
        pages.append({"Rules": [{"Name": f"r{i}"} for i in range(n)]})
        remaining -= n
    if not pages:
        pages.append({"Rules": []})
    for i, page in enumerate(pages[:-1]):
        page["NextToken"] = f"t{i}"
    client.list_rules.side_effect = pages
    return client


class TestRuleQuota:
    def test_under_ceiling_passes(self):
        err = _validate_rule_quota(
            _events_with(100),
            event_bus_name="bus",
            trigger_nodes=[_trigger("asset-conditions-trigger", COMPOUND_CFG)],
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert err is None

    def test_compound_trigger_counts_one_rule_per_condition(self):
        # 239 + 2 = 241 > 240 (80% of 300) → refused; a single-event trigger fits.
        err = _validate_rule_quota(
            _events_with(239),
            event_bus_name="bus",
            trigger_nodes=[_trigger("asset-conditions-trigger", COMPOUND_CFG)],
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert err is not None and err.code == "PIPE_RULE_QUOTA" and err.stage == "validate"
        ok = _validate_rule_quota(
            _events_with(239),
            event_bus_name="bus",
            trigger_nodes=[_trigger("connector-ingest-trigger")],
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert ok is None

    def test_redeploy_nets_out_its_own_existing_rules(self):
        err = _validate_rule_quota(
            _events_with(240),
            event_bus_name="bus",
            trigger_nodes=[_trigger("asset-conditions-trigger", COMPOUND_CFG)],
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
            existing_rule_count=2,
        )
        assert err is None

    def test_pagination_is_followed(self):
        client = _events_with(250)
        err = _validate_rule_quota(
            client,
            event_bus_name="bus",
            trigger_nodes=[_trigger("connector-ingest-trigger")],
            pipeline_id=PIPELINE,
            tenant_id=TENANT,
        )
        assert err is not None
        assert client.list_rules.call_count == 3

    def test_quota_read_failure_does_not_block_deploy(self):
        client = MagicMock()
        client.list_rules.side_effect = RuntimeError("events down")
        assert (
            _validate_rule_quota(
                client,
                event_bus_name="bus",
                trigger_nodes=[_trigger("connector-ingest-trigger")],
                pipeline_id=PIPELINE,
                tenant_id=TENANT,
            )
            is None
        )


# ---------------------------------------------------------------------------
# Governed-namespace advice at deploy (story A2-6, finding N3)
# ---------------------------------------------------------------------------

from unittest.mock import patch  # noqa: E402

from pipelines.workers.deploy_pipeline.handler import _warn_governed_namespaces  # noqa: E402


class TestWarnGovernedNamespacesAtDeploy:
    _COMPOUND = {
        "conditions": [
            {"id": "proxy", "kind": "representation", "purposes": ["proxy/viewing"]},
            {"id": "diar", "kind": "metadata", "namespace": "speech.diarization"},
        ]
    }

    def test_no_listened_namespace_makes_no_lookup(self):
        with patch(
            "infra.namespace_governance.namespace_write_mode",
            side_effect=AssertionError("must not be called"),
        ):
            assert (
                _warn_governed_namespaces(
                    [_trigger("representation-registered-trigger", {})],
                    tenant_id=TENANT,
                    pipeline_id=PIPELINE,
                )
                == []
            )

    def test_governed_namespace_is_warned_not_refused(self):
        with patch("infra.namespace_governance.namespace_write_mode", return_value="gated") as m:
            warnings = _warn_governed_namespaces(
                [_trigger("asset-conditions-trigger", self._COMPOUND, alias="ready")],
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
            )
        m.assert_called_once_with(TENANT, "speech.diarization")
        assert len(warnings) == 1
        assert "speech.diarization" in warnings[0] and "gated" in warnings[0]

    def test_ungoverned_or_unknown_is_silent(self):
        for answer in ("direct", None):
            with patch("infra.namespace_governance.namespace_write_mode", return_value=answer):
                assert (
                    _warn_governed_namespaces(
                        [_trigger("asset-conditions-trigger", self._COMPOUND)],
                        tenant_id=TENANT,
                        pipeline_id=PIPELINE,
                    )
                    == []
                )


import pytest  # noqa: E402


class TestSubjectExpansionEnv:
    """``subjectExpansion`` on the first trigger node → worker env."""

    def test_absent_or_none_is_no_expansion(self):
        assert _subject_expansion_env([]) == ""
        assert _subject_expansion_env([_trigger("service-event-trigger")]) == ""
        assert (
            _subject_expansion_env(
                [_trigger("service-event-trigger", {"subjectExpansion": "none"})]
            )
            == ""
        )

    def test_segment_rows_on_a_service_event_trigger_is_forwarded(self):
        node = _trigger("service-event-trigger", {"subjectExpansion": "segment_rows"})
        assert _subject_expansion_env([node]) == "segment_rows"

    def test_segment_rows_on_another_trigger_type_is_refused_at_validate(self):
        node = _trigger("connector-ingest-trigger", {"subjectExpansion": "segment_rows"})
        with pytest.raises(DeployError) as excinfo:
            _subject_expansion_env([node])
        assert excinfo.value.stage == "validate"
        assert "only honoured on" in str(excinfo.value)

    def test_an_unknown_expansion_is_refused_at_validate(self):
        node = _trigger("service-event-trigger", {"subjectExpansion": "every_frame"})
        with pytest.raises(DeployError) as excinfo:
            _subject_expansion_env([node])
        assert "every_frame" in str(excinfo.value)


class TestSubjectKindsEnv:
    """The trigger worker learns from the deploy which reference kinds the pipeline runs on,
    so a domain event naming a segment starts a run on the segment only where accepted."""

    def test_default_is_whole_assets(self):
        assert _subject_kinds_env([]) == ""
        assert _subject_kinds_env([_trigger("service-event-trigger")]) == "asset"

    def test_declared_subjects_are_forwarded_in_order(self):
        node = _trigger(
            "service-event-trigger",
            {
                "accepts_subjects": [
                    {"kind": "asset", "types": ["video"]},
                    {"kind": "asset_segment"},
                ]
            },
        )
        assert _subject_kinds_env([node]) == "asset,asset_segment"

    def test_legacy_subject_kinds_are_honoured(self):
        node = _trigger("manual-trigger", {"subjectKinds": ["asset", "entity"]})
        assert _subject_kinds_env([node]) == "asset,entity"

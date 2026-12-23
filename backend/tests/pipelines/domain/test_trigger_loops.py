"""Self-loop detection and governed-namespace advice."""

from __future__ import annotations

from types import SimpleNamespace

from domain.trigger_loops import (
    ANY,
    GOVERNED_NAMESPACE_CODE,
    SELF_LOOP_CODE,
    SELF_REVIEW_CODE,
    Fact,
    governed_namespace_warnings,
    listened_facts,
    listened_namespaces,
    self_review_warnings,
    split_triggers,
    validate_no_self_loop,
    written_facts,
)


def _node(node_type: str, configuration: dict | None = None, *, alias: str = "", category=""):
    return SimpleNamespace(
        node_type=node_type,
        configuration=configuration or {},
        alias=alias or node_type,
        instance_id=f"n_{alias or node_type}",
        category=category or ("trigger" if node_type.endswith("-trigger") else "flow"),
    )


def _compound(*conditions: dict) -> SimpleNamespace:
    return _node("asset-conditions-trigger", {"conditions": list(conditions)}, alias="ready")


PROXY = {"id": "proxy", "kind": "representation", "purposes": ["proxy/viewing"]}
DIARIZATION = {"id": "diar", "kind": "metadata", "namespace": "speech.diarization"}


# ---------------------------------------------------------------------------
# Written facts
# ---------------------------------------------------------------------------


class TestWrittenFacts:
    def test_update_asset_metadata_writes_both_grains(self):
        facts = written_facts(
            [
                _node(
                    "update-asset-metadata",
                    {"namespace": "speech.diarization", "segmentsNamespace": "audio.speaker-turns"},
                )
            ]
        )
        assert set(facts.facts) == {
            Fact("namespace", "speech.diarization"),
            Fact("namespace", "audio.speaker-turns"),
        }

    def test_representation_register_writes_added_and_output_purposes(self):
        facts = written_facts(
            [
                _node(
                    "representation-register",
                    {"addPurposes": ["proxy/viewing"], "outputPurposes": "analysis/speech"},
                )
            ]
        )
        assert set(facts.facts) == {
            Fact("purpose", "proxy/viewing"),
            Fact("purpose", "analysis/speech"),
        }

    def test_templated_values_cannot_be_compared_and_are_skipped(self):
        facts = written_facts(
            [_node("update-asset-metadata", {"namespace": "{{nodes.pick.output.namespace}}"})]
        )
        assert not facts

    def test_other_nodes_write_nothing_the_check_knows(self):
        assert not written_facts([_node("audio-normalize", {"namespace": "x"})])


# ---------------------------------------------------------------------------
# Listened facts
# ---------------------------------------------------------------------------


class TestListenedFacts:
    def test_compound_trigger_lists_each_condition(self):
        facts = listened_facts([_compound(PROXY, DIARIZATION)])
        assert set(facts.facts) == {
            Fact("purpose", "proxy/viewing"),
            Fact("namespace", "speech.diarization"),
        }

    def test_compound_representation_condition_without_purposes_is_any(self):
        facts = listened_facts([_compound({"id": "r", "kind": "representation"}, DIARIZATION)])
        assert Fact("purpose", ANY) in facts.facts

    def test_representation_registered_trigger_purposes(self):
        facts = listened_facts(
            [
                _node(
                    "representation-registered-trigger", {"representation_types": ["proxy/viewing"]}
                )
            ]
        )
        assert set(facts.facts) == {Fact("purpose", "proxy/viewing")}

    def test_representation_registered_trigger_empty_is_any(self):
        facts = listened_facts([_node("representation-registered-trigger", {})])
        assert set(facts.facts) == {Fact("purpose", ANY)}

    def test_service_event_trigger_metadata_with_namespace_filter(self):
        facts = listened_facts(
            [
                _node(
                    "service-event-trigger",
                    {
                        "service": "media-lake.assets",
                        "event_types": ["AssetMetadataUpdated"],
                        "detail_filter": {"namespace": ["diarization"]},
                    },
                )
            ]
        )
        assert set(facts.facts) == {Fact("namespace", "diarization")}

    def test_service_event_trigger_metadata_without_filter_is_any_namespace(self):
        facts = listened_facts(
            [
                _node(
                    "service-event-trigger",
                    {"service": "media-lake.assets", "event_types": ["MetadataAliasUpdated"]},
                )
            ]
        )
        assert set(facts.facts) == {Fact("namespace", ANY)}

    def test_service_event_trigger_representation_with_purpose_filter(self):
        facts = listened_facts(
            [
                _node(
                    "service-event-trigger",
                    {
                        "service": "media-lake.assets",
                        "event_types": ["RepresentationRegistered"],
                        "detail_filter": {"purposes": ["proxy/viewing"]},
                    },
                )
            ]
        )
        assert set(facts.facts) == {Fact("purpose", "proxy/viewing")}

    def test_unevaluable_content_filter_is_unknowable_not_any(self):
        """A prefix matcher narrows the trigger; the check must not treat it as 'any'."""
        facts = listened_facts(
            [
                _node(
                    "service-event-trigger",
                    {
                        "service": "media-lake.assets",
                        "event_types": ["AssetMetadataUpdated"],
                        "detail_filter": {"namespace": [{"prefix": "speech."}]},
                    },
                )
            ]
        )
        assert not facts

    def test_other_service_events_are_not_facts(self):
        facts = listened_facts(
            [
                _node(
                    "service-event-trigger",
                    {"service": "media-lake.entities", "event_types": ["EntityCreated"]},
                )
            ]
        )
        assert not facts


# ---------------------------------------------------------------------------
# The self-loop check
# ---------------------------------------------------------------------------


class TestValidateNoSelfLoop:
    def test_producer_consumer_split_is_clean(self):
        """The decomposition itself: consumer listens on speech.diarization + proxy,
        writes editorial namespaces. No overlap."""
        triggers = [_compound(PROXY, DIARIZATION)]
        body = [
            _node("update-asset-metadata", {"segmentsNamespace": "editorial.interviews"}),
            _node("update-asset-metadata", {"namespace": "editorial.lower-thirds"}),
        ]
        assert validate_no_self_loop(triggers, body).is_valid

    def test_writing_the_listened_namespace_is_a_loop(self):
        triggers = [_compound(PROXY, DIARIZATION)]
        body = [_node("update-asset-metadata", {"namespace": "speech.diarization"}, alias="write")]
        result = validate_no_self_loop(triggers, body)
        assert [e.code for e in result.errors] == [SELF_LOOP_CODE]
        msg = result.errors[0].message
        assert "'ready'" in msg and "'write'" in msg and "speech.diarization" in msg

    def test_registering_the_listened_purpose_is_a_loop(self):
        triggers = [
            _node("representation-registered-trigger", {"representation_types": ["proxy/viewing"]})
        ]
        body = [_node("representation-register", {"outputPurposes": ["proxy/viewing"]})]
        assert not validate_no_self_loop(triggers, body).is_valid

    def test_filterless_listener_loops_with_any_writer_of_that_kind(self):
        triggers = [_node("representation-registered-trigger", {})]
        body = [_node("representation-register", {"outputPurposes": ["analysis/speech"]})]
        result = validate_no_self_loop(triggers, body)
        assert not result.is_valid
        assert "any purpose" in result.errors[0].message

    def test_kinds_do_not_cross(self):
        """Listening on a purpose and writing a namespace is not a loop."""
        triggers = [
            _node("representation-registered-trigger", {"representation_types": ["proxy/viewing"]})
        ]
        body = [_node("update-asset-metadata", {"namespace": "proxy/viewing"})]
        assert validate_no_self_loop(triggers, body).is_valid

    def test_legacy_lower_third_template_shape_is_clean(self):
        """news-persona 1.14.0: triggers on proxy/viewing registration, writes
        diarization + segment namespaces, registers nothing."""
        triggers = [
            _node(
                "service-event-trigger",
                {
                    "service": "media-lake.assets",
                    "event_types": ["RepresentationRegistered"],
                    "detail_filter": {
                        "purposes": ["proxy/viewing"],
                        "components": {"kind": ["video"]},
                    },
                },
            )
        ]
        body = [
            _node("update-asset-metadata", {"namespace": "diarization"}),
            _node("update-asset-metadata", {"segmentsNamespace": "audio.speaker-turns"}),
            _node("update-asset-metadata", {"segmentsNamespace": "editorial.interviews"}),
        ]
        assert validate_no_self_loop(triggers, body).is_valid

    def test_one_error_per_overlapping_pair(self):
        triggers = [_compound(PROXY, DIARIZATION)]
        body = [
            _node("update-asset-metadata", {"namespace": "speech.diarization"}, alias="a"),
            _node("representation-register", {"addPurposes": ["proxy/viewing"]}, alias="b"),
        ]
        assert len(validate_no_self_loop(triggers, body).errors) == 2


class TestSplitTriggers:
    def test_splits_by_category_string_or_enum(self):
        from domain.models import NodeCategory

        t = _node("manual-trigger", category=NodeCategory.TRIGGER)
        f = _node("audio-normalize", category="media_processing")
        assert split_triggers([f, t]) == ([t], [f])


# ---------------------------------------------------------------------------
# Governed-namespace advice
# ---------------------------------------------------------------------------


class TestGovernedNamespaceWarnings:
    def test_listened_namespaces_are_concrete_only(self):
        triggers = [
            _compound(PROXY, DIARIZATION),
            _node(
                "service-event-trigger",
                {"service": "media-lake.assets", "event_types": ["AssetMetadataUpdated"]},
            ),
        ]
        assert listened_namespaces(triggers) == {
            "speech.diarization": ["'ready' (asset-conditions-trigger)"]
        }

    def test_governed_namespace_warns_and_names_the_mode(self):
        result = governed_namespace_warnings([_compound(PROXY, DIARIZATION)], lambda ns: "review")
        assert [e.code for e in result.errors] == [GOVERNED_NAMESPACE_CODE]
        assert "writeMode 'review'" in result.errors[0].message
        assert "speech.diarization" in result.errors[0].message

    def test_direct_and_unknown_do_not_warn(self):
        triggers = [_compound(PROXY, DIARIZATION)]
        assert governed_namespace_warnings(triggers, lambda ns: "direct").is_valid
        assert governed_namespace_warnings(triggers, lambda ns: None).is_valid

    def test_lookup_is_made_once_per_namespace(self):
        seen: list[str] = []

        def lookup(ns: str) -> str:
            seen.append(ns)
            return "gated"

        triggers = [
            _compound(PROXY, DIARIZATION),
            _node(
                "service-event-trigger",
                {
                    "service": "media-lake.assets",
                    "event_types": ["AssetMetadataUpdated"],
                    "detail_filter": {"namespace": ["speech.diarization"]},
                },
                alias="svc",
            ),
        ]
        result = governed_namespace_warnings(triggers, lookup)
        assert seen == ["speech.diarization"]
        assert len(result.errors) == 1
        assert "'ready'" in result.errors[0].message and "'svc'" in result.errors[0].message


# ---------------------------------------------------------------------------
# Connector sync self-loop (Q27 C)
# ---------------------------------------------------------------------------


def _ingest(connectors=None, *, alias="ingest"):
    cfg = {"ingest_events": ["ObjectIngested"]}
    if connectors is not None:
        cfg["connectors"] = connectors
    return _node("connector-ingest-trigger", cfg, alias=alias)


def _sync(connector_id="conn-x", mode="copy", *, alias="sync"):
    return _node("start-connector-sync", {"connector_id": connector_id, "mode": mode}, alias=alias)


class TestConnectorSyncSelfLoop:
    def test_ingest_on_x_and_copy_sync_of_x_is_a_loop(self):
        result = validate_no_self_loop([_ingest(["conn-x"])], [_sync("conn-x")])
        assert [e.code for e in result.errors] == [SELF_LOOP_CODE]
        message = result.errors[0].message
        assert "connector 'conn-x'" in message
        assert "'ingest'" in message and "'sync'" in message

    def test_ingest_on_x_and_sync_of_y_is_clean(self):
        assert validate_no_self_loop([_ingest(["conn-x"])], [_sync("conn-y")]).is_valid

    def test_templated_sync_connector_id_is_skipped(self):
        body = [_sync("{{trigger.params.connectorId}}")]
        assert not written_facts(body)
        assert validate_no_self_loop([_ingest(["conn-x"])], body).is_valid
        assert validate_no_self_loop([_ingest()], body).is_valid

    def test_filterless_ingest_and_copy_sync_of_x_is_a_loop(self):
        for triggers in ([_ingest()], [_ingest([])]):
            result = validate_no_self_loop(triggers, [_sync("conn-x")])
            assert [e.code for e in result.errors] == [SELF_LOOP_CODE]
            assert "any connector" in result.errors[0].message

    def test_count_sync_of_x_is_not_a_loop(self):
        assert validate_no_self_loop([_ingest(["conn-x"])], [_sync("conn-x", "count")]).is_valid
        assert validate_no_self_loop([_ingest()], [_sync("conn-x", "count")]).is_valid

    def test_sync_without_mode_writes_nothing(self):
        node = _node("start-connector-sync", {"connector_id": "conn-x"})
        assert not written_facts([node])

    def test_templated_trigger_connector_is_unknowable_not_any(self):
        triggers = [_ingest(["{{params.connector}}"])]
        assert not listened_facts(triggers)
        assert validate_no_self_loop(triggers, [_sync("conn-x")]).is_valid

    def test_connector_event_trigger_on_ingest_events_listens(self):
        trigger = _node(
            "connector-event-trigger",
            {"event_types": ["ObjectIngested"], "connectors": ["conn-x"]},
            alias="evt",
        )
        result = validate_no_self_loop([trigger], [_sync("conn-x")])
        assert [e.code for e in result.errors] == [SELF_LOOP_CODE]

    def test_connector_event_trigger_without_connectors_is_any(self):
        trigger = _node("connector-event-trigger", {"event_types": ["ObjectIngestCompleted"]})
        assert set(listened_facts([trigger]).facts) == {Fact("connector_sync", ANY)}

    def test_connector_event_trigger_on_other_events_is_not_a_listener(self):
        trigger = _node(
            "connector-event-trigger",
            {"event_types": ["ConnectorEnabled", "ObjectDeleted"], "connectors": ["conn-x"]},
        )
        assert not listened_facts([trigger])

    def test_connector_kind_does_not_cross_namespace_or_purpose(self):
        triggers = [_ingest()]
        body = [
            _node("update-asset-metadata", {"namespace": "speech.diarization"}),
            _node("representation-register", {"addPurposes": ["proxy/viewing"]}),
        ]
        assert validate_no_self_loop(triggers, body).is_valid
        assert validate_no_self_loop([_compound(DIARIZATION, PROXY)], [_sync("conn-x")]).is_valid


# ---------------------------------------------------------------------------
# Review self-trigger warning (Q28)
# ---------------------------------------------------------------------------


def _review_trigger(event_types=None, *, service="media-lake.reviews", alias="reviews"):
    cfg = {"service": service}
    if event_types is not None:
        cfg["event_types"] = event_types
    return _node("service-event-trigger", cfg, alias=alias)


class TestSelfReviewWarning:
    def test_review_trigger_plus_human_review_warns(self):
        triggers = [_review_trigger(["ReviewCreated", "ReviewChangesRequested"])]
        body = [_node("human-review", {"reviewType": "qc"}, alias="qc")]
        result = self_review_warnings(triggers, body)
        assert [w.code for w in result.errors] == [SELF_REVIEW_CODE]
        message = result.errors[0].message
        assert "this pipeline's own reviews never start it" in message
        assert "'reviews'" in message and "'qc'" in message

    def test_identity_review_also_warns(self):
        result = self_review_warnings([_review_trigger()], [_node("identity-review")])
        assert [w.code for w in result.errors] == [SELF_REVIEW_CODE]

    def test_warning_is_not_a_self_loop_error(self):
        triggers = [_review_trigger(["ReviewCreated"])]
        body = [_node("human-review")]
        assert validate_no_self_loop(triggers, body).is_valid

    def test_review_trigger_without_review_nodes_is_clean(self):
        body = [_node("update-asset-metadata", {"namespace": "qc.notes"})]
        assert self_review_warnings([_review_trigger()], body).is_valid

    def test_review_nodes_without_review_trigger_are_clean(self):
        triggers = [_review_trigger(service="media-lake.assets"), _ingest()]
        assert self_review_warnings(triggers, [_node("human-review")]).is_valid

    def test_one_warning_for_many_review_nodes(self):
        body = [_node("human-review", alias="a"), _node("identity-review", alias="b")]
        result = self_review_warnings([_review_trigger()], body)
        assert len(result.errors) == 1
        assert "'a'" in result.errors[0].message and "'b'" in result.errors[0].message

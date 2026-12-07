"""Tests for produced-asset ingest — typed refs + order-independent merge.

Covers the three catalog artifact kinds a run can produce, the merge that makes
the outcome independent of SQS delivery order, and the node-run -> step-name
resolution that lets a produced chip link to the step that made it.
"""

from __future__ import annotations

import json

import pytest

try:
    import boto3
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:  # pragma: no cover
    HAS_MOTO = False

EXECUTIONS_TABLE = "test-executions"
TENANT = "tenant-a"
EXEC = "run-1"


def _create_executions_table() -> None:
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=EXECUTIONS_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
        ],
        # The sparse node-run join index — produced refs resolve their step name
        # through it, so the tests exercise the real query rather than the
        # best-effort fallback.
        GlobalSecondaryIndexes=[
            {
                "IndexName": "GSI1",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _seed_execution(repo):
    from domain.models import Execution, ExecutionStatus

    repo.create_execution(
        TENANT,
        Execution(
            execution_id=EXEC,
            tenant_id=TENANT,
            pipeline_id="p1",
            pipeline_name="P",
            status=ExecutionStatus.RUNNING,
            input_subjects=[{"assetId": "a-in"}],
            involved_assets=["a-in"],
        ),
    )


def _seed_step_row(repo, *, node_run_id="nr-9", step_name="GenerateProxy"):
    """Write the step row that owns ``node_run_id`` (the GSI1 join target)."""
    repo.write_step_io(
        TENANT,
        EXEC,
        step_name,
        0,
        node_run_id=node_run_id,
    )


def _record(detail_type: str, detail: dict) -> dict:
    # snake_case detail — Assets events are published via asdict() (never the
    # HTTP-envelope camelCaser), so this is the real wire shape.
    return {
        "body": json.dumps(
            {"detail-type": detail_type, "source": "media-lake.assets", "detail": detail}
        )
    }


def _rep_registered_record(
    rep_id="r1", asset_id="a-out", execution_id=EXEC, version_id="01VER1", **extra
) -> dict:
    return _record(
        "RepresentationRegistered",
        {
            "tenant_id": TENANT,
            "asset_id": asset_id,
            "representation_id": rep_id,
            "purposes": ["viewing_proxy"],
            "structure": "single_file",
            "version_id": version_id,
            "components": [{"component_id": "comp-1", "kind": "video", "format": "mp4"}],
            "produced_by": {"kind": "node_run", "pipeline_run_id": execution_id},
            **extra,
        },
    )


def _asset_created_record(
    asset_id="a-new", rep_id="r-mint", execution_id=EXEC, version_id="01VER1", **extra
) -> dict:
    """A NET-NEW asset produced by a pipeline node-run.

    AssetCreated names the representation the mint created and its first version,
    the same version its RepresentationRegistered names.
    """
    detail = {
        "tenant_id": TENANT,
        "asset_id": asset_id,
        "produced_by": {"kind": "node_run", "pipeline_run_id": execution_id},
        **extra,
    }
    if rep_id is not None:
        detail["representation_id"] = rep_id
        detail["version_id"] = version_id
    return _record("AssetCreated", detail)


def _rep_superseded_record(
    rep_id="r1",
    asset_id="a-out",
    version_id="01VER4",
    previous_version_id="01VER3",
    execution_id=EXEC,
) -> dict:
    """A run re-ingested changed bytes → new VERSION of an existing rep (CD-8)."""
    return _record(
        "RepresentationSuperseded",
        {
            "tenant_id": TENANT,
            "asset_id": asset_id,
            "representation_id": rep_id,
            "version_id": version_id,
            "previous_version_id": previous_version_id,
            "purposes": ["viewing_proxy"],
            "structure": "single_file",
            "produced_by": {
                "kind": "node_run",
                "pipeline_run_id": execution_id,
                "node_run_id": "nr-9",
            },
        },
    )


class TestParse:
    def test_non_pipeline_representation_ignored(self) -> None:
        from pipelines.workers.produced_asset_ingest.handler import (
            parse_representation_registered,
        )

        # No produced_by.pipeline_run_id → not attributable to an execution.
        assert parse_representation_registered({"asset_id": "a", "tenant_id": TENANT}) is None

    def test_asset_created_parsed_as_net_new_asset(self) -> None:
        from domain.produced_ref import ProducedKind

        from pipelines.workers.produced_asset_ingest.handler import parse_produced_asset

        parsed = parse_produced_asset(
            {
                "tenant_id": TENANT,
                "asset_id": "a-new",
                "produced_by": {"kind": "node_run", "pipeline_run_id": EXEC},
            },
            kind=ProducedKind.ASSET,
        )
        assert parsed is not None
        assert (parsed["tenant_id"], parsed["execution_id"]) == (TENANT, EXEC)
        ref = parsed["asset_ref"]
        assert ref.asset_id == "a-new"
        assert ref.kind is ProducedKind.ASSET

    def test_asset_created_without_a_rep_keys_on_the_asset_alone(self) -> None:
        """No representation → no version normalisation, and no rep pill to render."""
        from domain.produced_ref import ProducedKind

        from pipelines.workers.produced_asset_ingest.handler import parse_produced_asset

        parsed = parse_produced_asset(
            {
                "tenant_id": TENANT,
                "asset_id": "a-new",
                "produced_by": {"kind": "node_run", "pipeline_run_id": EXEC},
            },
            kind=ProducedKind.ASSET,
        )
        assert parsed is not None
        assert parsed["asset_ref"].identity() == ("a-new", None, None)

    def test_camel_case_detail_still_parses(self) -> None:
        """A camelCase producer is accepted too (both spellings are read)."""
        from pipelines.workers.produced_asset_ingest.handler import parse_produced_asset

        parsed = parse_produced_asset(
            {
                "tenantId": TENANT,
                "assetId": "a-out",
                "representationId": "r1",
                "sizeBytes": 1234,
                "producedBy": {"kind": "node_run", "pipelineRunId": EXEC},
            }
        )
        assert parsed is not None
        ref = parsed["asset_ref"]
        assert (ref.asset_id, ref.representation_id, ref.size_bytes) == ("a-out", "r1", 1234)

    def test_classification_and_components_captured(self) -> None:
        """purposes/structure/components ride the event so a chip can self-label."""
        from pipelines.workers.produced_asset_ingest.handler import parse_produced_asset

        parsed = parse_produced_asset(
            {
                "tenant_id": TENANT,
                "asset_id": "a-out",
                "representation_id": "r1",
                "purposes": ["viewing_proxy"],
                "structure": "single_file",
                "size_bytes": 4096,
                "components": [
                    {"component_id": "comp-v", "kind": "video", "format": "mp4"},
                    {"component_id": "comp-a", "kind": "audio", "format": "m4a"},
                ],
                "produced_by": {
                    "kind": "node_run",
                    "pipeline_run_id": EXEC,
                    "node_run_id": "nr-9",
                },
            }
        )
        assert parsed is not None
        ref = parsed["asset_ref"]
        assert ref.purposes == ["viewing_proxy"]
        assert ref.structure == "single_file"
        assert ref.node_run_id == "nr-9"
        assert [(c.component_id, c.kind, c.format) for c in ref.components] == [
            ("comp-v", "video", "mp4"),
            ("comp-a", "audio", "m4a"),
        ]

    def test_component_records_without_an_id_are_skipped(self) -> None:
        """A component with no id cannot be linked, so it is dropped not defaulted."""
        from pipelines.workers.produced_asset_ingest.handler import parse_produced_asset

        parsed = parse_produced_asset(
            {
                "tenant_id": TENANT,
                "asset_id": "a-out",
                "representation_id": "r1",
                "components": [{"kind": "video"}, {"component_id": "comp-v"}],
                "produced_by": {"kind": "node_run", "pipeline_run_id": EXEC},
            }
        )
        assert parsed is not None
        assert [c.component_id for c in parsed["asset_ref"].components] == ["comp-v"]


class TestMergeSemantics:
    """Merge is what makes the result independent of SQS delivery order."""

    def _ref(self, **overrides):
        from domain.produced_ref import ProducedAssetRef, ProducedKind

        base = {
            "asset_id": "a-out",
            "kind": ProducedKind.REPRESENTATION,
            "representation_id": "r1",
        }
        return ProducedAssetRef(**{**base, **overrides})

    def test_identity_distinguishes_versions_of_one_rep(self) -> None:
        from domain.produced_ref import ProducedKind

        def v(vid):
            return self._ref(kind=ProducedKind.VERSION, version_id=vid)

        assert v("01VER3").identity() != v("01VER4").identity()
        assert v("01VER4").identity() == v("01VER4").identity()

    def test_mint_events_merge_on_the_first_version(self) -> None:
        """A mint's two events both name its first version, so they are one artifact."""
        from domain.produced_ref import ProducedKind

        mint = self._ref(kind=ProducedKind.ASSET, version_id="01VER1")
        registered = self._ref(kind=ProducedKind.REPRESENTATION, version_id="01VER1")
        assert mint.identity() == registered.identity()
        # ...and a real version bump is still distinct.
        bump = self._ref(kind=ProducedKind.VERSION, version_id="01VER4")
        assert mint.identity() != bump.identity()

    def test_merge_fills_absent_fields_without_unsetting_present_ones(self) -> None:
        from domain.produced_ref import ProducedComponentRef, merge_refs

        registered = self._ref(
            purposes=["viewing_proxy"],
            components=[ProducedComponentRef(component_id="comp-v", kind="video")],
        )
        # A supersede event omits components on purpose — merging must not erase
        # them, or a version chip would lose its file list to event ordering.
        superseded = self._ref(step_name="GenerateProxy")
        merged = merge_refs(registered, superseded)
        assert [c.component_id for c in merged.components] == ["comp-v"]
        assert merged.purposes == ["viewing_proxy"]
        assert merged.step_name == "GenerateProxy"

    def test_net_new_asset_kind_is_never_downgraded(self) -> None:
        """The mint path publishes both events; ordering must not change the kind."""
        from domain.produced_ref import ProducedKind, merge_refs

        as_asset = self._ref(kind=ProducedKind.ASSET)
        as_rep = self._ref(kind=ProducedKind.REPRESENTATION)
        assert merge_refs(as_asset, as_rep).kind is ProducedKind.ASSET
        assert merge_refs(as_rep, as_asset).kind is ProducedKind.ASSET

    def test_upsert_reports_no_change_for_a_pure_redelivery(self) -> None:
        from domain.produced_ref import upsert_ref

        ref = self._ref(purposes=["viewing_proxy"])
        refs, changed = upsert_ref([ref], ref)
        assert (len(refs), changed) == (1, False)

    def test_unusable_persisted_rows_are_dropped(self) -> None:
        """A row with no asset id cannot be rendered, so it is not resurrected."""
        from domain.produced_ref import refs_from_items

        refs = refs_from_items(
            [
                {"asset_id": "a-out", "kind": "representation"},
                {"kind": "representation"},  # no asset id
                "not-a-dict",
            ]
        )
        assert [r.asset_id for r in refs] == ["a-out"]


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestProducedAssetIngest:
    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def _handler(self, monkeypatch):
        import pipelines.workers.produced_asset_ingest.handler as h

        monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
        return h

    def test_adds_produced_asset_and_involved(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())

            assert h.process_records([_rep_registered_record()]) == 1

            execution = self._repo().get_execution(TENANT, EXEC)
            [ref] = execution.produced_assets
            assert (ref.asset_id, ref.representation_id) == ("a-out", "r1")
            assert ref.purposes == ["viewing_proxy"]
            assert [c.component_id for c in ref.components] == ["comp-1"]
            # involved_assets is the union of input + produced.
            assert set(execution.involved_assets) == {"a-in", "a-out"}

    def test_duplicate_delivery_is_idempotent(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())

            record = _rep_registered_record()
            assert h.process_records([record]) == 1
            assert h.process_records([record]) == 0  # deduped, no double-count
            assert len(self._repo().get_execution(TENANT, EXEC).produced_assets) == 1

    def test_reaffirmed_representation_is_attributed_like_a_registration(self, monkeypatch) -> None:
        """A re-run that re-registers identical bytes still PRODUCED the artifact.

        The catalog emits ``RepresentationReaffirmed`` (not ``Registered``) so
        triggers do not re-fire, but for attribution the run did touch the rep —
        its produced-asset chip must not go blank on a re-run.
        """
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())

            record = _rep_registered_record()
            body = json.loads(record["body"])
            body["detail-type"] = "RepresentationReaffirmed"
            reaffirmed = {"body": json.dumps(body)}

            assert h.process_records([reaffirmed]) == 1
            execution = self._repo().get_execution(TENANT, EXEC)
            [ref] = execution.produced_assets
            assert (ref.asset_id, ref.representation_id) == ("a-out", "r1")
            assert ref.kind.value == "representation"
            # Registered then Reaffirmed for the same rep is ONE artifact.
            assert h.process_records([record]) == 0
            assert len(self._repo().get_execution(TENANT, EXEC).produced_assets) == 1

    def test_multiple_distinct_representations_accumulate(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())

            h.process_records(
                [_rep_registered_record(rep_id="r1"), _rep_registered_record(rep_id="r2")]
            )
            execution = self._repo().get_execution(TENANT, EXEC)
            assert {r.representation_id for r in execution.produced_assets} == {"r1", "r2"}

    def test_net_new_asset_created_is_captured(self, monkeypatch) -> None:
        """A net-new AssetCreated is attributed to its run.

        This path was previously unreachable: AssetCreated carried no produced_by
        at all, so the branch could never fire.
        """
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())

            assert h.process_records([_asset_created_record(asset_id="a-new")]) == 1
            execution = self._repo().get_execution(TENANT, EXEC)
            [ref] = execution.produced_assets
            assert ref.asset_id == "a-new"
            assert ref.kind.value == "asset"
            assert "a-new" in execution.involved_assets

    def test_mint_pair_converges_regardless_of_order(self, monkeypatch) -> None:
        """AssetCreated + RepresentationRegistered describe ONE artifact.

        Whichever arrives first, the row must end up with a single ref that is
        both a net-new asset AND carries the representation's detail.
        """
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)

            # Both events describe the SAME minted artifact.
            created = _asset_created_record(asset_id="a-new", rep_id="r-mint")
            registered = _rep_registered_record(asset_id="a-new", rep_id="r-mint")

            for order in ([created, registered], [registered, created]):
                self._repo()._table.delete_item(
                    Key={"PK": f"TENANT#{TENANT}", "SK": f"EXEC#{EXEC}"}
                )
                _seed_execution(self._repo())
                h.process_records(order)

                refs = self._repo().get_execution(TENANT, EXEC).produced_assets
                # AssetCreated names the same representation the mint registered,
                # so both events key on one artifact.
                assert len(refs) == 1, [r.model_dump() for r in refs]
                assert refs[0].kind.value == "asset"
                assert refs[0].purposes == ["viewing_proxy"]

    def test_step_name_resolved_from_node_run(self, monkeypatch) -> None:
        """The produced ref learns which STEP made it, via the node-run index."""
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())
            _seed_step_row(self._repo(), node_run_id="nr-9", step_name="GenerateProxy")

            h.process_records([_rep_superseded_record(rep_id="r1", version_id="01VER4")])
            [ref] = self._repo().get_execution(TENANT, EXEC).produced_assets
            assert ref.step_name == "GenerateProxy"

    def test_missing_step_row_still_records_the_ref(self, monkeypatch) -> None:
        """Step-name resolution is enrichment: a miss must not drop the artifact.

        Both writers are async consumers, so the step row legitimately may not
        have landed yet.
        """
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())  # no step row

            assert (
                h.process_records([_rep_superseded_record(rep_id="r1", version_id="01VER4")]) == 1
            )
            [ref] = self._repo().get_execution(TENANT, EXEC).produced_assets
            assert ref.step_name is None
            assert ref.version_id == "01VER4"

    def test_missing_execution_is_noop(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            # no execution seeded
            assert h.process_records([_rep_registered_record(execution_id="ghost")]) == 0


@pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
class TestSupersededVersions:
    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def _handler(self, monkeypatch):
        import pipelines.workers.produced_asset_ingest.handler as h

        monkeypatch.setattr(h, "_get_execution_repository", lambda: self._repo())
        return h

    def test_superseded_version_attributed(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())

            assert (
                h.process_records([_rep_superseded_record(rep_id="r1", version_id="01VER4")]) == 1
            )
            [ref] = self._repo().get_execution(TENANT, EXEC).produced_assets
            assert (ref.asset_id, ref.representation_id, ref.version_id) == (
                "a-out",
                "r1",
                "01VER4",
            )
            assert ref.kind.value == "version"
            assert ref.node_run_id == "nr-9"

    def test_two_versions_of_same_rep_are_distinct_artifacts(self, monkeypatch) -> None:
        """Identity is (asset, rep, version_id) — two version ids are separate artifacts."""
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())

            first = h.process_records([_rep_superseded_record(rep_id="r1", version_id="01VER3")])
            second = h.process_records([_rep_superseded_record(rep_id="r1", version_id="01VER4")])
            duplicate = h.process_records(
                [_rep_superseded_record(rep_id="r1", version_id="01VER4")]
            )
            assert (first, second, duplicate) == (1, 1, 0)

            refs = self._repo().get_execution(TENANT, EXEC).produced_assets
            assert sorted(r.version_id for r in refs) == ["01VER3", "01VER4"]

    def test_version_inherits_components_from_the_registration(self, monkeypatch) -> None:
        """A supersede omits components; the merge must not lose them.

        Without this, whether a version chip could list its files would depend on
        SQS delivery order.
        """
        with mock_aws():
            _create_executions_table()
            h = self._handler(monkeypatch)
            _seed_execution(self._repo())

            # Register a version, then supersede to it: same artifact identity.
            h.process_records([_rep_registered_record(rep_id="r1", version_id="01VER4")])
            h.process_records([_rep_superseded_record(rep_id="r1", version_id="01VER4")])

            [ref] = self._repo().get_execution(TENANT, EXEC).produced_assets
            assert [c.component_id for c in ref.components] == ["comp-1"]
            assert ref.node_run_id == "nr-9"


# ---------------------------------------------------------------------------
# Playback — produced_at rides the ref, earliest observation wins
# ---------------------------------------------------------------------------


class TestProducedAtProvenance:
    def _repo(self):
        from infra.repositories import ExecutionRepository

        return ExecutionRepository(EXECUTIONS_TABLE)

    def test_detail_timestamp_wins_over_envelope_time(self) -> None:
        from pipelines.workers.produced_asset_ingest.handler import parse_produced_asset

        parsed = parse_produced_asset(
            {
                "tenant_id": TENANT,
                "asset_id": "a-1",
                "representation_id": "r-1",
                "version_id": "01VER1",
                "produced_at": "2026-08-08T22:03:12.921Z",
                "produced_by": {"kind": "node_run", "pipeline_run_id": EXEC},
            },
            event_time="2026-08-08T22:03:15Z",
        )
        assert parsed["asset_ref"].produced_at == "2026-08-08T22:03:12.921Z"

    def test_envelope_time_is_the_fallback(self) -> None:
        from pipelines.workers.produced_asset_ingest.handler import parse_produced_asset

        parsed = parse_produced_asset(
            {
                "tenant_id": TENANT,
                "asset_id": "a-1",
                "representation_id": "r-1",
                "version_id": "01VER1",
                "produced_by": {"kind": "node_run", "pipeline_run_id": EXEC},
            },
            event_time="2026-08-08T22:03:15Z",
        )
        assert parsed["asset_ref"].produced_at == "2026-08-08T22:03:15Z"

    def test_merge_keeps_the_earliest_attested_moment(self) -> None:
        """One artifact, two sibling events: the artifact was produced ONCE —
        the earlier attestation holds regardless of delivery order."""
        from domain.produced_ref import ProducedAssetRef, ProducedKind, upsert_ref

        early = ProducedAssetRef(
            asset_id="a-1",
            kind=ProducedKind.REPRESENTATION,
            representation_id="r-1",
            version_id="01VER1",
            produced_at="2026-08-08T22:03:12.921Z",
        )
        late = ProducedAssetRef(
            asset_id="a-1",
            kind=ProducedKind.ASSET,
            representation_id="r-1",
            version_id="01VER1",
            produced_at="2026-08-08T22:03:15.000Z",
        )
        # early first, late second
        merged, _ = upsert_ref([early], late)
        assert merged[0].produced_at == "2026-08-08T22:03:12.921Z"
        # late first, early second — same outcome (order-independent)
        merged, _ = upsert_ref([late], early)
        assert merged[0].produced_at == "2026-08-08T22:03:12.921Z"
        # kind still resolves by rank (net-new asset never downgraded)
        assert merged[0].kind == ProducedKind.ASSET

    @pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")
    def test_produced_at_persists_through_ingest(self, monkeypatch) -> None:
        with mock_aws():
            _create_executions_table()
            repo = self._repo()
            _seed_execution(repo)
            import pipelines.workers.produced_asset_ingest.handler as h

            monkeypatch.setattr(h, "_get_execution_repository", lambda: repo)
            record = _rep_registered_record()
            body = json.loads(record["body"])
            body["time"] = "2026-08-08T22:03:15Z"
            record = {"body": json.dumps(body)}
            assert h.process_records([record]) == 1

            execution = repo.get_execution(TENANT, EXEC)
            assert execution.produced_assets[0].produced_at == "2026-08-08T22:03:15Z"

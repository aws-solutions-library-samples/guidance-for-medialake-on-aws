"""The content-index reconcile worker: routing, one run, erasure and the baseline (design 7.4-7.9)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

# Imported as a package, never by putting the worker directory on ``sys.path``: it holds
# a ``handler.py``, which would shadow the API handler for every later test in the process.
from infra import content_index_baselines as baselines
from workers.content_index_reconcile import deploy_handler, logic, router, wiring

from shared_utilities.content_indexes import DocumentKind
from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import (
    BackfilledScope,
    ContentIndexRow,
    EnsureOutcome,
    EnsureResult,
    EraseResult,
    IndexState,
    ReconcileMessage,
    ReconcileResult,
)

pytest_plugins = ["tests._support.document_events"]

TENANT = "tnt_0123456789abcdef"
_REPO = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def _family(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTENT_INDEX_FAMILY", "assets")
    monkeypatch.setenv("CONFIG_TABLE_NAME", "test-config-table")
    monkeypatch.setenv("RECONCILE_QUEUE_URL", "https://sqs.test/queue.fifo")
    wiring.reset()
    router.reset()
    yield
    wiring.reset()
    router.reset()


def _publish(scope: str, plane: str, tenant: str = TENANT) -> dict[str, Any]:
    return {
        "id": "evt-1",
        "source": "media-lake.schema",
        "detail-type": "BlockVersionPublished",
        "detail": {"tenant_id": tenant, "scope": scope, "plane": plane, "namespace": "x.y"},
    }


def _settings(scope: str, tenant: str = TENANT) -> dict[str, Any]:
    return {
        "id": "evt-2",
        "source": "media-lake.schema",
        "detail-type": "BlockSettingsUpdated",
        "detail": {
            "tenant_id": tenant,
            "scope": scope,
            "namespace": "x.y",
            "publish_seq": 5,
            "changed": ["indexing"],
        },
    }


class TestRouter:
    def test_tenant_created_creates_the_row(self) -> None:
        event = {"id": "e", "detail-type": "TenantCreated", "detail": {"tenant_id": TENANT}}
        [message] = router.messages_for(event, tenants=[])
        assert message.creates_row
        assert message.trigger == "lifecycle"
        assert message.group_id == f"assets#{TENANT}"
        assert message.dedupe_id == f"e#{TENANT}"

    def test_deletion_tombstones(self) -> None:
        event = {
            "id": "e",
            "detail-type": "TenantDeletionRequested",
            "detail": {"tenant_id": TENANT},
        }
        [message] = router.messages_for(event, tenants=[])
        assert message.tombstones

    def _ack(self, source: str, domain: str) -> dict[str, Any]:
        return {
            "id": "ack-1",
            "source": source,
            "detail-type": "TenantDataErased",
            "detail": {"tenant_id": TENANT, "domain": domain},
        }

    @pytest.mark.parametrize(
        ("family", "source", "domain"),
        [
            ("assets", "media-lake.assets", "assets"),
            ("entities", "media-lake.entities", "entities"),
        ],
    )
    def test_the_owners_ack_routes_the_index_deletion(
        self, monkeypatch: pytest.MonkeyPatch, family: str, source: str, domain: str
    ) -> None:
        monkeypatch.setenv("CONTENT_INDEX_FAMILY", family)
        [message] = router.messages_for(self._ack(source, domain), tenants=[])
        assert message.tombstones
        assert message.detail_type == "TenantDataErased"
        assert message.dedupe_id == f"ack-1#{TENANT}"

    @pytest.mark.parametrize(
        ("source", "domain"),
        [
            ("media-lake.indexes", "indexes"),  # this plane's own ack
            ("media-lake.audit", "audit"),
            ("media-lake.entities", "entities"),  # the other family's owner
            ("media-lake.assets", "audit"),  # right source, wrong domain
        ],
    )
    def test_another_acknowledgement_routes_nothing(self, source: str, domain: str) -> None:
        assert router.messages_for(self._ack(source, domain), tenants=[]) == []

    def test_vectors_have_no_owner_so_no_ack_routes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CONTENT_INDEX_FAMILY", "vectors")
        assert router.messages_for(self._ack("media-lake.assets", "assets"), tenants=[]) == []

    def test_a_tenant_publish_routes_to_that_tenant(self) -> None:
        [message] = router.messages_for(_publish("asset", "asset"), tenants=["default"])
        assert message.tenant == TENANT
        assert not message.creates_row
        assert message.trigger == "publish"

    def test_a_system_publish_fans_out_over_the_rows(self) -> None:
        messages = router.messages_for(
            _publish("asset", "segment", "SYSTEM"), tenants=["default", TENANT]
        )
        assert [m.tenant for m in messages] == ["default", TENANT]
        assert {m.trigger for m in messages} == {"platform-publish"}

    def test_a_settings_change_routes_like_a_publish(self) -> None:
        [message] = router.messages_for(_settings("asset"), tenants=["default"])
        assert message.tenant == TENANT and not message.creates_row
        assert message.trigger == "publish"

    def test_a_system_settings_change_fans_out_as_a_platform_publish(self) -> None:
        messages = router.messages_for(_settings("asset", "SYSTEM"), tenants=["default", TENANT])
        assert [m.tenant for m in messages] == ["default", TENANT]
        assert {m.trigger for m in messages} == {"platform-publish"}

    def test_a_settings_change_of_a_block_the_family_does_not_map_is_dropped(self) -> None:
        for scope in ("representation", "collection", "relationship", "entity"):
            assert router.messages_for(_settings(scope), tenants=[TENANT]) == []

    def test_the_entities_family_takes_entity_settings(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CONTENT_INDEX_FAMILY", "entities")
        assert len(router.messages_for(_settings("entity"), tenants=[])) == 1
        assert router.messages_for(_settings("asset"), tenants=[]) == []

    @pytest.mark.parametrize("scope", ["representation", "collection", "relationship", "entity"])
    def test_a_block_the_family_does_not_map_is_dropped(self, scope: str) -> None:
        assert router.messages_for(_publish(scope, "asset"), tenants=[TENANT]) == []

    def test_the_entities_family_takes_entity_blocks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CONTENT_INDEX_FAMILY", "entities")
        assert len(router.messages_for(_publish("entity", "asset"), tenants=[])) == 1
        assert router.messages_for(_publish("asset", "asset"), tenants=[]) == []

    def test_vectors_ignore_every_publish(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CONTENT_INDEX_FAMILY", "vectors")
        assert router.messages_for(_publish("asset", "asset"), tenants=[TENANT]) == []

    def test_a_sweep_fans_out(self) -> None:
        messages = router.messages_for({"mode": "sweep", "time": "t"}, tenants=["default"])
        assert [(m.tenant, m.trigger) for m in messages] == [("default", "sweep")]

    def test_each_message_keeps_its_group_ids_and_is_stamped_with_its_tenant(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        batches: list[dict[str, Any]] = []

        class _Sqs:
            def send_message_batch(self, **kwargs: Any) -> dict[str, Any]:
                batches.append(kwargs)
                return {}

        monkeypatch.setattr(router, "_client", lambda: _Sqs())
        monkeypatch.setenv("RECONCILE_QUEUE_URL", "https://sqs/reconcile.fifo")
        messages = [
            ReconcileMessage(family="assets", tenant="default"),
            ReconcileMessage(family="assets", tenant=TENANT),
        ]

        assert router.send(messages) == 2

        by_tenant = {
            entry["MessageAttributes"]["tenant_id"]["StringValue"]: entry
            for batch in batches
            for entry in batch["Entries"]
        }
        assert set(by_tenant) == {"default", TENANT}
        for message in messages:
            entry = by_tenant[message.tenant]
            assert entry["MessageGroupId"] == message.group_id
            assert entry["MessageDeduplicationId"] == message.dedupe_id

    def test_a_refused_entry_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class _Sqs:
            def send_message_batch(self, **_: Any) -> dict[str, Any]:
                return {"Failed": [{"Id": "0", "Code": "Throttled"}]}

        monkeypatch.setattr(router, "_client", lambda: _Sqs())
        with pytest.raises(RuntimeError, match="refused"):
            router.send([ReconcileMessage(family="assets", tenant=TENANT)])


@dataclass
class _Published:
    events: list[Any] = field(default_factory=list)
    accept: bool = True

    def __call__(self, event: Any) -> str | None:
        self.events.append(event)
        return "id" if self.accept else None


def _row(state: IndexState = IndexState.ACTIVE) -> ContentIndexRow:
    return ContentIndexRow(tenant=TENANT, state=state, revision=3)


class TestRun:
    def _wire(self, monkeypatch: pytest.MonkeyPatch, result: ReconcileResult) -> _Published:
        published = _Published()
        monkeypatch.setattr(logic, "reconcile", lambda *a, **k: result)
        monkeypatch.setattr(logic, "publish_event", published)
        self.deleted: list[str] = []
        store = SimpleNamespace(delete=self.deleted.append)
        monkeypatch.setattr(wiring, "row_store", lambda fam=None: store)
        monkeypatch.setattr(wiring, "schema_client", lambda: object())
        return published

    def test_a_completed_run_announces_the_index(self, monkeypatch: pytest.MonkeyPatch) -> None:
        result = ReconcileResult(
            row=_row(),
            created=True,
            added_paths=("metadata.x.y.a",),
            flagged_paths={"x.y.a": {"kind": "asset", "filterable": True}},
            mapped_fields=140,
        )
        published = self._wire(monkeypatch, result)
        out = logic.process_message({"family": "assets", "tenant_id": TENANT}, client=object())
        [event] = published.events
        assert event.detail_type == "ContentIndexReconciled"
        assert event.source == "media-lake.indexes"
        assert (event.family, event.state, event.revision) == ("assets", "active", 3)
        assert event.paths_added == ["metadata.x.y.a"]
        assert event.mapped_fields == 140
        assert out["created"] is True

    @pytest.mark.parametrize(
        "trigger", ["publish", "platform-publish", "lifecycle", "sweep", "deploy"]
    )
    def test_the_announcement_says_why_the_run_happened(
        self, monkeypatch: pytest.MonkeyPatch, trigger: str
    ) -> None:
        published = self._wire(monkeypatch, ReconcileResult(row=_row()))
        logic.process_message(
            {"family": "assets", "tenant_id": TENANT, "trigger": trigger}, client=object()
        )
        [event] = published.events
        assert event.trigger == trigger

    def test_a_message_that_names_no_trigger_announces_a_lifecycle_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Never ``platform-publish``: a missing cause must not trigger the read-plane sweeps."""
        published = self._wire(monkeypatch, ReconcileResult(row=_row()))
        logic.process_message({"family": "assets", "tenant_id": TENANT}, client=object())
        assert published.events[0].trigger == "lifecycle"

    def test_a_finished_backfill_announces_each_document_it_covered(
        self, monkeypatch: pytest.MonkeyPatch, published: list[dict[str, Any]]
    ) -> None:
        scope = BackfilledScope("descriptive.base", DocumentKind.ASSET, "2026-11-10T12:00:00Z")
        self._wire(monkeypatch, ReconcileResult(row=_row(), backfilled=(scope,)))
        monkeypatch.setattr(
            logic, "backfilled_documents", lambda *a, **k: iter([("a1", 3), ("a2", 9)])
        )
        out = logic.process_message({"family": "assets", "tenant_id": TENANT}, client=object())
        assert out["tenant_id"] == TENANT
        assert [(e["source"], e["detail-type"]) for e in published] == [
            ("media-lake.assets", "DocumentIndexed")
        ] * 2
        assert [(e["detail"]["id"], e["detail"]["docSeq"]) for e in published] == [
            ("a1", 3),
            ("a2", 9),
        ]
        assert {e["detail"]["tenant_id"] for e in published} == {TENANT}

    def test_a_segment_backfill_announces_nothing(
        self, monkeypatch: pytest.MonkeyPatch, published: list[dict[str, Any]]
    ) -> None:
        scope = BackfilledScope("audio.transcript", DocumentKind.SEGMENT, "2026-11-10T12:00:00Z")
        self._wire(monkeypatch, ReconcileResult(row=_row(), backfilled=(scope,)))

        def fail(*a: Any, **k: Any) -> Any:  # a segment scope must not even be read back
            raise AssertionError("segment documents carry no document events")

        monkeypatch.setattr(logic, "backfilled_documents", fail)
        logic.process_message({"family": "assets", "tenant_id": TENANT}, client=object())
        assert published == []

    def test_an_unpublished_announcement_fails_the_run(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        published = self._wire(monkeypatch, ReconcileResult(row=_row()))
        published.accept = False
        with pytest.raises(logic.MediaLakeError, match="not published"):
            logic.process_message({"tenant_id": TENANT}, client=object())

    def test_an_unreadable_catalog_is_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        published = self._wire(
            monkeypatch,
            ReconcileResult(row=_row(IndexState.PENDING_SCHEMAS), pending_schemas=True),
        )
        with pytest.raises(logic.PendingSchemasError):
            logic.process_message({"tenant_id": TENANT}, client=object())
        assert published.events == []

    def test_a_capacity_refusal_announces_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        published = self._wire(
            monkeypatch,
            ReconcileResult(
                row=_row(IndexState.REFUSED_CAPACITY), refused_capacity=True, refused_creation=True
            ),
        )
        out = logic.process_message({"tenant_id": TENANT}, client=object())
        assert out["refused_capacity"] is True
        assert published.events == []

    def test_a_message_for_another_family_is_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self._wire(monkeypatch, ReconcileResult(row=_row()))
        with pytest.raises(logic.MediaLakeError, match="reached the assets reconciler"):
            logic.process_message({"family": "entities", "tenant_id": TENANT}, client=object())

    def _no_index_deletion(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        tombstoned: list[str] = []

        def refuse(*a: Any, **k: Any) -> Any:
            raise AssertionError("an index was deleted before the owner acknowledged")

        monkeypatch.setattr(logic, "erase_tenant", refuse)
        monkeypatch.setattr(
            logic, "tombstone_tenant", lambda fam, tenant, **k: tombstoned.append(tenant)
        )
        return tombstoned

    @pytest.mark.parametrize("family", ["assets", "entities"])
    def test_the_request_only_tombstones_while_an_owner_has_not_acknowledged(
        self, monkeypatch: pytest.MonkeyPatch, family: str
    ) -> None:
        # The race: the indexes used to go with the request, before the owner's erasure had
        # recorded that the tenant is being erased, so a write in flight met a missing index.
        monkeypatch.setenv("CONTENT_INDEX_FAMILY", family)
        published = self._wire(monkeypatch, ReconcileResult(row=_row()))
        tombstoned = self._no_index_deletion(monkeypatch)
        out = logic.process_message(
            {"tenant_id": TENANT, "detail_type": "TenantDeletionRequested"}, client=object()
        )
        assert tombstoned == [TENANT]
        assert out["indexes_deleted"] == []
        assert published.events == []  # no ack: the indexes are still there
        assert self.deleted == []  # the row stays tombstoned until the indexes go

    def test_vectors_erase_on_the_request_there_is_no_owner_to_wait_for(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("CONTENT_INDEX_FAMILY", "vectors")
        published = self._wire(monkeypatch, ReconcileResult(row=_row()))
        monkeypatch.setattr(
            logic,
            "erase_tenant",
            lambda *a, **k: EraseResult(row=_row(IndexState.TOMBSTONED), deleted=("vectors_x",)),
        )
        logic.process_message(
            {"tenant_id": TENANT, "detail_type": "TenantDeletionRequested"}, client=object()
        )
        [ack] = published.events
        assert ack.family == "vectors"
        assert self.deleted == [TENANT]

    def test_the_owners_ack_erases_and_acknowledges(self, monkeypatch: pytest.MonkeyPatch) -> None:
        published = self._wire(monkeypatch, ReconcileResult(row=_row()))
        monkeypatch.setattr(
            logic,
            "erase_tenant",
            lambda *a, **k: EraseResult(
                row=_row(IndexState.TOMBSTONED), deleted=(f"assets_{TENANT}_r001",)
            ),
        )
        out = logic.process_message(
            {"tenant_id": TENANT, "detail_type": "TenantDataErased"}, client=object()
        )
        [ack] = published.events
        assert (ack.detail_type, ack.domain, ack.family) == (
            "TenantDataErased",
            "indexes",
            "assets",
        )
        assert ack.erased == [f"assets_{TENANT}_r001"]
        assert out["tombstoned"] is True
        # The tombstone is removed once the indexes are gone: no row outlives the tenant.
        assert self.deleted == [TENANT]

    def test_vectors_read_no_catalog(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("CONTENT_INDEX_FAMILY", "vectors")
        assert wiring.kinds() == {}
        assert wiring.catalog_reader(TENANT)(True).items == ()


class TestBaselines:
    @pytest.mark.parametrize("family", ["assets", "entities", "vectors"])
    def test_the_bundled_copy_equals_the_contract(self, family: str) -> None:
        bundled = (baselines.BASELINE_DIR / f"{family}.baseline.json").read_text()
        contract = (_REPO / "contracts" / "indexes" / f"{family}.baseline.json").read_text()
        assert json.loads(bundled) == json.loads(contract)

    @pytest.mark.parametrize("family", ["assets", "entities", "vectors"])
    def test_the_body_owns_capacity_settings(self, family: str) -> None:
        settings = baselines.index_body(family)["settings"]
        assert settings["auto_expand_replicas"] == "0-1"
        assert settings["number_of_shards"] == 1
        assert settings["index.mapping.total_fields.limit"] == 12000
        assert "number_of_replicas" not in settings

    def test_the_assets_body_unions_both_kinds(self) -> None:
        properties = baselines.index_body("assets")["mappings"]["properties"]
        assert {"asset_id", "segment_id", "tenant_id", "document_kind", "metadata"} <= set(
            properties
        )

    def test_vector_documents_carry_no_kind(self) -> None:
        properties = baselines.index_body(Family.VECTORS)["mappings"]["properties"]
        assert "document_kind" not in properties
        assert {"tenant_id", "vector_field"} <= set(properties)

    @pytest.mark.parametrize(("family", "reserve"), [("assets", 300), ("entities", 300)])
    def test_the_baseline_fits_its_reserve(self, family: str, reserve: int) -> None:
        assert baselines.baseline_field_count(family) <= reserve


class _Rows:
    def __init__(self, tenants: list[str]) -> None:
        self.rows = {t: ContentIndexRow(tenant=t) for t in tenants}

    def get(self, tenant: str) -> ContentIndexRow | None:
        return self.rows.get(tenant)

    def put(self, row: ContentIndexRow) -> ContentIndexRow:
        self.rows[row.tenant] = row
        return row

    def tenants(self) -> list[str]:
        return sorted(self.rows)


class TestDeployHandler:
    def test_creates_default_applies_and_enqueues(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rows = _Rows([TENANT])
        put: list[str] = []
        sent: list[ReconcileMessage] = []

        def put_mapping(_client: Any, _family: Any, tenant: str, _body: Any) -> None:
            if tenant == TENANT:
                raise RuntimeError("index_not_found_exception")
            put.append(tenant)

        monkeypatch.setattr(deploy_handler.content_indexes, "put_mapping", put_mapping)
        monkeypatch.setattr(
            deploy_handler, "ensure_index", lambda *a, **k: EnsureResult(EnsureOutcome.CREATED)
        )
        monkeypatch.setattr(wiring, "hold_mapping_token", _null_token)
        monkeypatch.setattr(router, "send", lambda messages: sent.extend(messages) or len(messages))

        data = deploy_handler.apply_baseline(client=object(), store=rows)

        assert data["defaultRowCreated"] is True
        assert put == ["default"]
        assert data["baselineSkippedNoIndex"] == 1
        assert sorted(m.tenant for m in sent) == ["default", TENANT]

    def test_a_failed_mapping_fails_the_resource(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def put_mapping(*_: Any) -> None:
            raise RuntimeError("security_exception: no permissions")

        monkeypatch.setattr(deploy_handler.content_indexes, "put_mapping", put_mapping)
        monkeypatch.setattr(
            deploy_handler, "ensure_index", lambda *a, **k: EnsureResult(EnsureOutcome.EXISTS)
        )
        monkeypatch.setattr(wiring, "hold_mapping_token", _null_token)
        with pytest.raises(RuntimeError, match="security_exception"):
            deploy_handler.apply_baseline(client=object(), store=_Rows(["default"]))

    def test_a_failed_enqueue_fails_the_resource(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(deploy_handler.content_indexes, "put_mapping", lambda *a: None)
        monkeypatch.setattr(
            deploy_handler, "ensure_index", lambda *a, **k: EnsureResult(EnsureOutcome.EXISTS)
        )
        monkeypatch.setattr(wiring, "hold_mapping_token", _null_token)

        def refuse(_: Any) -> int:
            raise RuntimeError("1 reconcile messages were refused by the queue")

        monkeypatch.setattr(router, "send", refuse)
        with pytest.raises(RuntimeError, match="refused"):
            deploy_handler.apply_baseline(client=object(), store=_Rows(["default"]))

    def test_delete_is_a_no_op(self) -> None:
        out = deploy_handler.handler({"RequestType": "Delete"}, None)
        assert out == {"PhysicalResourceId": "assets-content-index-baseline"}


class _NullToken:
    def __enter__(self) -> int:
        return 0

    def __exit__(self, *_: Any) -> None:
        return None


def _null_token() -> _NullToken:
    return _NullToken()

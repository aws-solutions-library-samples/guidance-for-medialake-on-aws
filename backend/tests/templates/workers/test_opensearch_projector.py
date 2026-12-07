"""Unit tests for the OpenSearch projector worker.

Root records project to the right browse doc; non-projectable entities are
skipped; internal-template soft-delete removes the doc; REMOVE deletes.

Since the tenant re-key the sort key is **not** the gate — ``META`` is a
suffix of ``PACKAGE#<id>#META``, which no event filter can match — so
``entity_type`` decides projectability, and an internal template's owner comes
from the partition rather than a stored field.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from boto3.dynamodb.types import TypeSerializer

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

import templates.workers.opensearch_projector.handler as projector
from templates.workers.opensearch_projector.handler import (
    _process_record,
    reproject_all,
    to_browse_doc,
)

_ser = TypeSerializer()


class FakeGateway:
    def __init__(self) -> None:
        self.upserts: list[dict] = []
        self.deletes: list[str] = []

    def upsert(self, doc: dict) -> None:
        self.upserts.append(doc)

    def delete(self, document_id: str) -> None:
        self.deletes.append(document_id)


def _record(
    event_name: str,
    item: dict,
    *,
    pk: str = "TENANT#SYSTEM",
    sk: str = "PACKAGE#sports-review-suite#META",
    old: dict | None = None,
) -> dict:
    """Build a stream record. Stream images carry the key attributes too."""
    keys = {"PK": {"S": pk}, "SK": {"S": sk}}
    rec: dict = {"eventName": event_name, "dynamodb": {"Keys": keys}}
    keyed = {"PK": pk, "SK": sk, **item}
    if event_name in ("INSERT", "MODIFY"):
        rec["dynamodb"]["NewImage"] = {k: _ser.serialize(v) for k, v in keyed.items()}
    if event_name == "REMOVE":
        src = {"PK": pk, "SK": sk, **(old if old is not None else item)}
        rec["dynamodb"]["OldImage"] = {k: _ser.serialize(v) for k, v in src.items()}
    return rec


_PACKAGE = {
    "entity_type": "Package",
    "package_id": "sports-review-suite",
    "name": "Sports Review Suite",
    "description": "review package",
    "category": "workflow-suite",
    "tags": ["sports"],
    "resource_counts": {"pipeline": 1, "prompt": 1, "schema": 1},
    "required_integrations": ["slack"],
    "tenant_availability": {"mode": "deny_tenants", "tenant_ids": ["t-9"]},
}
_RESOURCE = {
    "entity_type": "StandaloneResourceRoot",
    "standalone_resource_id": "review-system-prompt",
    "name": "Review System Prompt",
    "kind": "prompt",
}
# No ``scope`` / ``owner_tenant_id``: neither is persisted, so the stream image
# does not carry them and the projector must derive both from ``PK``.
_INTERNAL = {
    "entity_type": "InternalTemplate",
    "template_id": "tpl-1",
    "name": "Acme Ingest",
    "domain": "pipeline",
    "current_version": "2.1.0",
}
_INTERNAL_PK = "TENANT#tenant-123"
_INTERNAL_SK = "TEMPLATE#tpl-1#META"


class TestToBrowseDoc:
    def test_package(self) -> None:
        doc = to_browse_doc(_PACKAGE)
        assert doc["doc_type"] == "package"
        assert doc["resource_kinds"] == ["pipeline", "prompt", "schema"]
        assert doc["tenant_availability_mode"] == "deny_tenants"
        assert doc["deny_tenant_ids"] == ["t-9"]
        assert doc["allow_tenant_ids"] == []

    def test_resource(self) -> None:
        doc = to_browse_doc(_RESOURCE)
        assert doc["doc_type"] == "resource"
        assert doc["resource_kind"] == "prompt"

    def test_internal_template_owner_and_scope_come_from_the_partition(self) -> None:
        doc = to_browse_doc({**_INTERNAL, "PK": _INTERNAL_PK})
        assert doc["doc_type"] == "internal_template"
        assert doc["tenant_id"] == "tenant-123"
        assert doc["scope"] == "tenant"
        assert doc["domain"] == "pipeline"

    def test_shipped_template_derives_platform_scope(self) -> None:
        doc = to_browse_doc({**_INTERNAL, "PK": "TENANT#SYSTEM"})
        assert doc["tenant_id"] == "SYSTEM"
        assert doc["scope"] == "platform"

    def test_non_projectable_returns_none(self) -> None:
        assert to_browse_doc({"entity_type": "PackageRelease"}) is None

    def test_version_sort_shadow_field_is_stamped_per_doc_type(self) -> None:
        """The `version` column sort reads `version_sort`, so every doc type must
        carry it — packages/resources from the release version, internal
        templates from `current_version`, and absent versions as None."""
        package = to_browse_doc({**_PACKAGE, "latest_release_version": "1.10.0"})
        assert package["version_sort"] == "00001.00010.00000"

        internal = to_browse_doc({**_INTERNAL, "PK": _INTERNAL_PK})
        assert internal["version_sort"] == "00002.00001.00000"

        unversioned = to_browse_doc(_RESOURCE)
        assert unversioned["version_sort"] is None

    def test_version_sort_key_orders_semver_not_lexicographically(self) -> None:
        from templates.infra.browse_docs import version_sort_key

        # The exact failure a raw keyword sort has: 1.10.0 before 1.9.0.
        assert version_sort_key("1.10.0") > version_sort_key("1.9.0")
        # Strict versions ride the canonical domain.semver parser, so this
        # encoding cannot disagree with the platform's SemVer ordering.
        assert version_sort_key("1.2.4") == "00001.00002.00004"
        # A segment beyond the padded range clamps to the ceiling instead of
        # wrapping below smaller values.
        assert version_sort_key("123456.0.0") == "99999.00000.00000"
        # Legacy/non-core strings (the publish gate rejects these) degrade to a
        # digits-only reading rather than throwing the doc out of browse.
        assert version_sort_key("2.0.rc1") == "00002.00000.00001"
        assert version_sort_key(None) is None
        assert version_sort_key("") is None

    def test_released_at_projects_from_the_root_latest_publish_stamp(self) -> None:
        """The `recent` sort and the Published column read `released_at`.

        The root's `latest_released_at` (stamped by the publisher at publish)
        is the source; roots written before the field existed project None,
        which the sort clause's `missing: _last` sends to the end and the
        catalog cell renders as the em-dash.
        """
        stamped = to_browse_doc({**_PACKAGE, "latest_released_at": "2026-08-15T01:00:00Z"})
        assert stamped["released_at"] == "2026-08-15T01:00:00Z"

        resource = to_browse_doc({**_RESOURCE, "latest_released_at": "2026-08-15T02:00:00Z"})
        assert resource["released_at"] == "2026-08-15T02:00:00Z"

        legacy = to_browse_doc(_PACKAGE)
        assert legacy["released_at"] is None


class TestProcessRecord:
    def test_insert_package_upserts(self) -> None:
        gw = FakeGateway()
        _process_record(_record("INSERT", _PACKAGE), gw)
        assert len(gw.upserts) == 1
        assert gw.upserts[0]["package_id"] == "sports-review-suite"

    def test_remove_deletes_by_doc_id(self) -> None:
        gw = FakeGateway()
        _process_record(_record("REMOVE", _PACKAGE), gw)
        assert gw.deletes == ["package:sports-review-suite"]

    def test_soft_deleted_internal_template_is_deleted(self) -> None:
        gw = FakeGateway()
        _process_record(
            _record(
                "MODIFY",
                {**_INTERNAL, "is_deleted": True},
                pk=_INTERNAL_PK,
                sk=_INTERNAL_SK,
            ),
            gw,
        )
        assert gw.upserts == []
        assert gw.deletes == ["internal_template:tenant-123:tpl-1"]

    def test_nested_child_records_are_skipped_by_entity_type(self) -> None:
        """The SK is no longer the gate — a release lives under the root's own prefix."""
        gw = FakeGateway()
        _process_record(
            _record(
                "INSERT",
                {"entity_type": "PackageRelease", "package_id": "sports-review-suite"},
                sk="PACKAGE#sports-review-suite#RELEASE#1.2.0",
            ),
            gw,
        )
        _process_record(
            _record(
                "INSERT",
                {"entity_type": "PackageResourceRef"},
                sk="PACKAGE#sports-review-suite#RELEASE#1.2.0#RESOURCE#schema.x",
            ),
            gw,
        )
        _process_record(
            _record(
                "INSERT",
                {"entity_type": "PackageLatest", "package_id": "sports-review-suite"},
                sk="PACKAGE#sports-review-suite#RELEASE#LATEST",
            ),
            gw,
        )
        assert gw.upserts == []
        assert gw.deletes == []

    def test_root_projects_at_its_nested_sort_key(self) -> None:
        gw = FakeGateway()
        _process_record(_record("INSERT", _RESOURCE, sk="RESOURCE#review-system-prompt#META"), gw)
        assert [d["doc_type"] for d in gw.upserts] == ["resource"]

    def test_non_projectable_entity_skipped(self) -> None:
        gw = FakeGateway()
        _process_record(_record("INSERT", {"entity_type": "PackageRelease"}), gw)
        assert gw.upserts == []


class FakeTable:
    """Minimal DynamoDB ``Table`` stand-in that pages a canned item list."""

    def __init__(self, items: list[dict], *, page_size: int = 100) -> None:
        self._items = items
        self._page_size = page_size
        self.scans: list[dict] = []

    def scan(self, **kwargs) -> dict:
        self.scans.append(kwargs)
        start = 0
        if "ExclusiveStartKey" in kwargs:
            start = int(kwargs["ExclusiveStartKey"]["_offset"])
        page = self._items[start : start + self._page_size]
        end = start + len(page)
        result: dict = {"Items": page}
        if end < len(self._items):
            result["LastEvaluatedKey"] = {"_offset": end}
        return result


class DropTrackingGateway(FakeGateway):
    def __init__(self, *, index_exists: bool = True) -> None:
        super().__init__()
        self._index_exists = index_exists
        self.calls: list[str] = []

    def drop_index(self) -> bool:
        self.calls.append("drop")
        return self._index_exists

    def ensure_index(self) -> bool:
        self.calls.append("ensure")
        return True

    def upsert(self, doc: dict) -> None:
        self.calls.append("upsert")
        super().upsert(doc)


class TestBrowseDocCarriesEveryGateField:
    """Every browse-gate ``doc_field`` must exist on every EXTERNAL browse doc.

    The availability corpus proves the compiled clauses match a doc that
    carries the gate fields — it says nothing about whether the projection
    PUTS them there. The resource branch omitted ``publication_state`` and
    ``availability_state``, so the compiled ``term`` clauses matched nothing
    and every resource-plane doc vanished from the primary listing — found
    live, masked in dev by the degraded fallback (which evaluates the same
    gates in Python over the full records).
    """

    def _gate_doc_fields(self) -> set[str]:
        from templates.domain.availability import gates_for

        return {gate.doc_field for gate in gates_for("browse") if gate.doc_field}

    def test_package_docs_carry_every_browse_gate_field(self) -> None:
        doc = to_browse_doc(_PACKAGE)
        assert doc is not None
        missing = self._gate_doc_fields() - set(doc)
        # ``min_platform_version`` / ``required_capabilities`` gates compile to
        # None for a doc that does not declare them — absence means ungated.
        allowed_absent = {"min_platform_version", "required_capabilities"}
        assert missing - allowed_absent == set(), (
            f"package browse doc omits gate fields {sorted(missing - allowed_absent)} — "
            "the compiled browse filter will exclude every such doc"
        )

    def test_resource_docs_carry_every_browse_gate_field(self) -> None:
        doc = to_browse_doc(_RESOURCE)
        assert doc is not None
        missing = self._gate_doc_fields() - set(doc)
        allowed_absent = {"min_platform_version", "required_capabilities"}
        assert missing - allowed_absent == set(), (
            f"resource browse doc omits gate fields {sorted(missing - allowed_absent)} — "
            "the compiled browse filter will exclude every such doc"
        )

    def test_resource_governance_states_project_verbatim(self) -> None:
        doc = to_browse_doc({**_RESOURCE, "publication_state": "deprecated"})
        assert doc is not None
        assert doc["publication_state"] == "deprecated"
        assert doc["availability_state"] == "active"


class TestReprojectAll:
    """The read model is dropped and rebuilt, not converged."""

    def _items(self) -> list[dict]:
        return [
            {"PK": "TENANT#SYSTEM", "SK": "PACKAGE#sports-review-suite#META", **_PACKAGE},
            {"PK": "TENANT#SYSTEM", "SK": "RESOURCE#review-system-prompt#META", **_RESOURCE},
            {"PK": "TENANT#SYSTEM", "SK": "TEMPLATE#default-video-pipeline#META", **_INTERNAL},
            {"PK": "TENANT#t-1", "SK": "TEMPLATE#tpl-1#META", **_INTERNAL},
        ]

    def test_rebuilds_every_projectable_root(self) -> None:
        gw = DropTrackingGateway()
        table = FakeTable(self._items())
        result = reproject_all(gw, table)
        assert result == {
            "dropped_existing_index": True,
            "projected": 4,
            "skipped_deleted": 0,
        }
        assert len(gw.upserts) == 4

    def test_drops_then_recreates_before_it_writes(self) -> None:
        """A drop after the first upsert would erase the rebuild it just made —
        and an upsert before the recreate would auto-create the index with
        dynamic (text) mappings, the exact state a reprojection repairs."""
        gw = DropTrackingGateway()
        reproject_all(gw, FakeTable(self._items()))
        assert gw.calls[0] == "drop"
        assert gw.calls[1] == "ensure"
        assert gw.calls.count("drop") == 1
        assert gw.calls.count("ensure") == 1

    def test_owner_comes_from_the_partition_so_no_stale_id_survives(self) -> None:
        gw = DropTrackingGateway()
        reproject_all(gw, FakeTable(self._items()))
        internal = [d for d in gw.upserts if d["doc_type"] == "internal_template"]
        assert {d["tenant_id"] for d in internal} == {"SYSTEM", "t-1"}
        # The retired ``default`` owner cannot be produced: it is not a partition.
        assert all(d["tenant_id"] != "default" for d in gw.upserts if "tenant_id" in d)

    def test_soft_deleted_internal_templates_stay_out_of_browse(self) -> None:
        gw = DropTrackingGateway()
        items = [
            {"PK": "TENANT#t-1", "SK": "TEMPLATE#tpl-1#META", **_INTERNAL, "is_deleted": True},
            {"PK": "TENANT#t-1", "SK": "TEMPLATE#tpl-2#META", **_INTERNAL},
        ]
        result = reproject_all(gw, FakeTable(items))
        assert result["projected"] == 1
        assert result["skipped_deleted"] == 1

    def test_drains_every_page(self) -> None:
        gw = DropTrackingGateway()
        table = FakeTable(self._items(), page_size=1)
        result = reproject_all(gw, table)
        assert result["projected"] == 4
        assert len(table.scans) == 4

    def test_scan_filters_to_projectable_entities(self) -> None:
        gw = DropTrackingGateway()
        table = FakeTable(self._items())
        reproject_all(gw, table)
        values = table.scans[0]["ExpressionAttributeValues"]
        assert set(values.values()) == {"Package", "StandaloneResourceRoot", "InternalTemplate"}

    def test_absent_index_is_not_an_error(self) -> None:
        gw = DropTrackingGateway(index_exists=False)
        result = reproject_all(gw, FakeTable(self._items()))
        assert result["dropped_existing_index"] is False
        assert result["projected"] == 4

    def test_missing_table_name_fails_loudly(self, monkeypatch) -> None:
        monkeypatch.delenv("TEMPLATES_TABLE_NAME", raising=False)
        with pytest.raises(RuntimeError, match="TEMPLATES_TABLE_NAME"):
            reproject_all(DropTrackingGateway())


@pytest.fixture
def lambda_context():
    ctx = MagicMock()
    ctx.function_name = "ml2-dev-templates-os-projector"
    ctx.memory_limit_in_mb = 1024
    ctx.invoked_function_arn = (
        "arn:aws:lambda:us-east-1:123456789012:function:ml2-dev-templates-os-projector"
    )
    ctx.aws_request_id = "test-request-id"
    return ctx


class TestHandlerDispatch:
    def test_reproject_action_bypasses_the_stream_path(self, monkeypatch, lambda_context) -> None:
        gw = DropTrackingGateway()
        monkeypatch.setattr(projector, "_get_gateway", lambda: gw)
        monkeypatch.setattr(
            projector, "reproject_all", lambda gateway: {"projected": 0, "gateway": gateway is gw}
        )
        assert projector.handler({"action": "reproject"}, lambda_context) == {
            "projected": 0,
            "gateway": True,
        }

    def test_stream_records_do_not_trigger_a_drop(self, monkeypatch, lambda_context) -> None:
        gw = DropTrackingGateway()
        monkeypatch.setattr(projector, "_get_gateway", lambda: gw)
        projector.handler({"Records": [_record("INSERT", _PACKAGE)]}, lambda_context)
        assert "drop" not in gw.calls
        assert len(gw.upserts) == 1

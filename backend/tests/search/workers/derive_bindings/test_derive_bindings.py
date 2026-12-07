"""Search binds the block paths a content-index reconcile reports and the index maps.

The indexes service maps the tenant's index and reports every flagged path with its catalog
``field_id``; this worker reads the field mappings from search's own read alias, derives the
per-operation targets from what is really mapped, and mints a binding revision only when
something changed (a reconcile also runs every 15 minutes with nothing new).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from workers.derive_bindings import handler, logic

_T = "tnt_0000000000000001"
_TITLE = "fld-00000000-0000-4000-8000-000000000001"
_RATING = "fld-00000000-0000-4000-8000-000000000002"
_SHOT = "fld-00000000-0000-4000-8000-000000000003"


def _detail(flagged: dict, *, state: str = "active", family: str = "assets") -> dict:
    return {
        "tenant_id": _T,
        "family": family,
        "state": state,
        "revision": 7,
        "paths_added": [],
        "paths_ready": [],
        "flagged_paths": flagged,
    }


def _entry(field_id: str, kind: str = "asset", **flags) -> dict:
    return {"field_id": field_id, "kind": kind, "type": "string", **flags}


def _leaf(path: str, spec: dict) -> dict:
    return {path: {path.rsplit(".", 1)[-1]: spec}}


_TEXT = {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 256}}}


# ---------------------------------------------------------------------------
# logic: operations from the mapping
# ---------------------------------------------------------------------------


class TestOperationsComeFromTheMapping:
    def test_text_with_a_keyword_subfield_serves_everything(self):
        ops = logic.operations_for("metadata.custom.film.title", _TEXT)
        assert ops[Operation.KEYWORD] == "metadata.custom.film.title"
        assert ops[Operation.FILTER] == "metadata.custom.film.title.keyword"
        assert ops[Operation.SORT] == "metadata.custom.film.title.keyword"
        assert ops[Operation.SUGGEST] == "metadata.custom.film.title.keyword"

    def test_bare_text_serves_no_exact_operation(self):
        ops = logic.operations_for("p", {"type": "text"})
        assert set(ops) == {Operation.KEYWORD, Operation.HIGHLIGHT}

    def test_a_number_filters_and_sorts_but_suggests_nothing(self):
        ops = logic.operations_for("p", {"type": "long"})
        assert Operation.SORT in ops and Operation.SUGGEST not in ops

    @pytest.mark.parametrize("mapping_type", ["flat_object", "object"])
    def test_a_container_serves_nothing(self, mapping_type):
        assert logic.operations_for("p", {"type": mapping_type}) == {}


class TestBindingsForKind:
    def test_only_mapped_paths_are_bound(self):
        flagged = {
            "custom.film.title": _entry(_TITLE),
            "custom.film.rating": _entry(_RATING),
        }
        mapped = _leaf("metadata.custom.film.title", _TEXT)
        (binding,) = logic.bindings_for_kind(flagged, mapped, projection="asset", revision=3)
        assert binding.field_id == _TITLE
        assert binding.projection == "asset"
        assert binding.projection_revision == 3
        assert binding.mapping_type == "text"
        assert binding.source_path == "metadata.custom.film.title"
        assert binding.logical_name == "title"
        assert binding.sort_mapping_type == "keyword"

    def test_a_path_without_a_field_id_is_never_bound(self):
        grouped = logic.flagged_by_kind({"custom.film.title": {"kind": "asset", "type": "string"}})
        assert grouped == {}

    def test_paths_are_grouped_by_kind(self):
        grouped = logic.flagged_by_kind(
            {
                "custom.film.title": _entry(_TITLE),
                "custom.shots.type": _entry(_SHOT, kind="segment"),
            }
        )
        assert set(grouped) == {"asset", "segment"}


# ---------------------------------------------------------------------------
# handler: one reconcile run
# ---------------------------------------------------------------------------


@pytest.fixture
def wired():
    store = MagicMock()
    store.latest_binding_projection.return_value = None
    client = MagicMock()
    with (
        patch.object(handler, "profile_store", store),
        patch.object(handler, "_client", return_value=client),
        patch.object(handler, "publish_event") as publish,
    ):
        yield store, client, publish


def _field_mapping(client, mapping_by_index: dict[str, dict]) -> None:
    def get_field_mapping(*, fields, index):
        mapped = mapping_by_index.get(index, {})
        return {
            index: {
                "mappings": {
                    path: {"full_name": path, "mapping": leaf}
                    for path, leaf in mapped.items()
                    if path in fields.split(",")
                }
            }
        }

    client.indices.get_field_mapping.side_effect = get_field_mapping


class TestOneReconcileRun:
    def test_binds_each_kind_from_its_own_read_alias(self, wired):
        store, client, publish = wired
        _field_mapping(
            client,
            {
                f"assets_{_T}_read": _leaf("metadata.custom.film.title", _TEXT),
                f"segments_{_T}_read": _leaf("metadata.custom.shots.type", {"type": "keyword"}),
            },
        )
        result = handler.process_event(
            "ContentIndexReconciled",
            _detail(
                {
                    "custom.film.title": _entry(_TITLE),
                    "custom.shots.type": _entry(_SHOT, kind="segment"),
                }
            ),
        )
        assert result == {"asset": 1, "segment": 1}
        written = {
            c.args[1].projection: c.args[1] for c in store.put_binding_projection.call_args_list
        }
        assert set(written["asset"].bindings) == {_TITLE}
        assert set(written["segment"].bindings) == {_SHOT}
        events = [c.args[0] for c in publish.call_args_list]
        assert {e.projection for e in events} == {"asset", "segment"}
        asset_event = next(e for e in events if e.projection == "asset")
        assert asset_event.tenant_id == _T and asset_event.revision == 1
        assert asset_event.bindings[0]["operations"]["keyword"] == "metadata.custom.film.title"

    def test_an_unchanged_run_mints_no_revision(self, wired):
        store, client, publish = wired
        _field_mapping(client, {f"assets_{_T}_read": _leaf("metadata.custom.film.title", _TEXT)})
        first = logic.bindings_for_kind(
            {"custom.film.title": _entry(_TITLE)},
            _leaf("metadata.custom.film.title", _TEXT),
            projection="asset",
            revision=4,
        )
        store.latest_binding_projection.return_value = BindingProjection(
            projection="asset",
            revision=4,
            manifest_hash="x",
            bindings={b.field_id: b for b in first},
        )
        assert (
            handler.process_event(
                "ContentIndexReconciled", _detail({"custom.film.title": _entry(_TITLE)})
            )
            == {}
        )
        store.put_binding_projection.assert_not_called()
        publish.assert_not_called()

    def test_a_new_field_carries_the_existing_bindings_forward(self, wired):
        store, client, publish = wired
        seeded = FieldBinding(
            field_id="fld-system-asset-title",
            projection="asset",
            projection_revision=1,
            mapping_type="text",
            operation_fields={Operation.KEYWORD: "title"},
        )
        store.latest_binding_projection.return_value = BindingProjection(
            projection="asset",
            revision=1,
            manifest_hash="seed",
            bindings={seeded.field_id: seeded},
        )
        _field_mapping(
            client, {f"assets_{_T}_read": _leaf("metadata.custom.film.rating", {"type": "long"})}
        )
        handler.process_event(
            "ContentIndexReconciled", _detail({"custom.film.rating": _entry(_RATING)})
        )
        written = store.put_binding_projection.call_args.args[1]
        assert written.revision == 2
        assert set(written.bindings) == {"fld-system-asset-title", _RATING}
        # The carried-forward binding keeps the revision that recorded it.
        assert written.bindings["fld-system-asset-title"].projection_revision == 1

    @pytest.mark.parametrize(
        "detail",
        [
            _detail({"custom.film.title": _entry(_TITLE)}, state="pending-schemas"),
            _detail({"custom.film.title": _entry(_TITLE)}, family="vectors"),
        ],
        ids=["not-active", "vectors"],
    )
    def test_a_run_that_mapped_nothing_binds_nothing(self, wired, detail):
        store, client, _publish = wired
        assert handler.process_event("ContentIndexReconciled", detail) == {}
        client.indices.get_field_mapping.assert_not_called()
        store.put_binding_projection.assert_not_called()

    def test_a_failed_mapping_read_fails_the_record(self, wired):
        _store, client, _publish = wired
        client.indices.get_field_mapping.side_effect = RuntimeError("timeout")
        with pytest.raises(RuntimeError):
            handler.process_event(
                "ContentIndexReconciled", _detail({"custom.film.title": _entry(_TITLE)})
            )

    def test_an_unaddressable_event_fails_the_record(self, wired):
        with pytest.raises(ValueError):
            handler.process_event("ContentIndexReconciled", {"family": "assets"})

    def test_other_detail_types_are_ignored(self, wired):
        store, _client, _publish = wired
        assert handler.process_event("BlockVersionPublished", {}) == {}
        store.latest_binding_projection.assert_not_called()

    def test_a_kind_outside_the_family_is_skipped(self, wired):
        store, client, _publish = wired
        assert (
            handler.process_event(
                "ContentIndexReconciled",
                _detail({"custom.people.role": _entry(_TITLE, kind="entity")}),
            )
            == {}
        )
        client.indices.get_field_mapping.assert_not_called()
        store.put_binding_projection.assert_not_called()

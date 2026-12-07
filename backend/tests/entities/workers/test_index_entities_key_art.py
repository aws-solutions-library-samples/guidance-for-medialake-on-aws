"""The indexer pre-resolves explicit key art into ``key_art_thumbnail``.

The read-time resolver walks the type's Presentation ``thumbnail_field`` binding against
the entity's ``metadata``. An entities-index document deliberately does NOT carry
``metadata`` — indexing author-defined tenant keys invites a dynamic-mapping explosion —
so in search mode (``?q=``) that arm could never hit, and the same entity showed a
curator's chosen key art while browsing and the primary asset's thumbnail while
searching. The indexer resolves it once, at write time, into a single bounded field.

Also covers the per-invocation memo: the handler is an SQS ``BatchProcessor``, so without
it every record in a batch paid its own catalog Query for an identical answer.

"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def logic_mod():
    from workers.index_entities import logic

    logic.reset_caches()
    yield logic
    logic.reset_caches()


def _person(**overrides) -> dict:
    base = {
        "entity_id": "e-1",
        "tenant_id": "t-1",
        "entity_type_id": "person",
        "name": "Ada",
        "metadata": {"sch-person": {"portrait": "/media/thumb/t/curated/320.webp"}},
    }
    base.update(overrides)
    return base


class TestKeyArtIsResolvedAtIndexTime:
    def test_the_binding_is_walked_and_stored(self, logic_mod):
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [
                {"entity_type_id": "person", "thumbnail_field": "portrait"}
            ]

            doc = logic_mod._build_doc(_person())

        assert doc["key_art_thumbnail"] == "/media/thumb/t/curated/320.webp"

    def test_absent_when_the_type_authors_no_thumbnail_field(self, logic_mod):
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [
                {"entity_type_id": "person", "thumbnail_field": None}
            ]

            doc = logic_mod._build_doc(_person())

        assert doc["key_art_thumbnail"] is None

    def test_absent_when_the_binding_misses(self, logic_mod):
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [
                {"entity_type_id": "person", "thumbnail_field": "portrait"}
            ]

            doc = logic_mod._build_doc(_person(metadata={}))

        assert doc["key_art_thumbnail"] is None

    def test_a_catalog_failure_never_fails_key_art_resolution(self, logic_mod):
        """A missing key art degrades to the primary asset and then a monogram, so key art
        itself swallows and logs.

        The same catalog read also gives the type's namespace for `metadata_fields`, and
        there a failure DOES fail the record (it is retried): empty field rows would give
        wrong filter answers with nothing to say so. See
        test_index_entities_metadata_fields.py.
        """
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.side_effect = RuntimeError("throttled")

            assert logic_mod._key_art_thumbnail(_person()) is None

    def test_tenant_rows_win_over_system_on_a_slug_collision(self, logic_mod):
        """The same partition precedence the read-time resolver uses."""
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.side_effect = lambda partition: (
                [{"entity_type_id": "person", "thumbnail_field": "portrait"}]
                if partition == "t-1"
                else [{"entity_type_id": "person", "thumbnail_field": "system_portrait"}]
            )

            doc = logic_mod._build_doc(_person())

        # The TENANT's binding, not SYSTEM's.
        assert doc["key_art_thumbnail"] == "/media/thumb/t/curated/320.webp"


class TestThePerInvocationMemo:
    def test_many_documents_for_one_tenant_read_the_catalog_once(self, logic_mod):
        """The multiplier this exists to remove: a batch of N events, one catalog read."""
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [
                {"entity_type_id": "person", "thumbnail_field": "portrait"}
            ]

            for index in range(5):
                logic_mod._build_doc(_person(entity_id=f"e-{index}"))

            # One partition read for `t-1` — not five.
            assert repo.list_entity_types.call_count == 1

    def test_reset_caches_forces_a_re_read(self, logic_mod):
        """A warm container must not serve a stale `thumbnail_field` across invocations.

        `thumbnail_field` changes on a schema publish; a cache living as long as a warm
        container would serve stale key art for an unbounded, invisible period.
        """
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.return_value = [
                {"entity_type_id": "person", "thumbnail_field": "portrait"}
            ]

            logic_mod._build_doc(_person())
            logic_mod.reset_caches()
            logic_mod._build_doc(_person())

            assert repo.list_entity_types.call_count == 2

    def test_distinct_tenants_do_not_share_a_memo_entry(self, logic_mod):
        """Tenant isolation: one tenant's binding must never answer another's lookup."""
        with patch.object(logic_mod, "_repository") as repo:
            repo.list_entity_types.side_effect = lambda partition: (
                [{"entity_type_id": "person", "thumbnail_field": "portrait"}]
                if partition == "t-1"
                else []
            )

            a = logic_mod._build_doc(_person(tenant_id="t-1"))
            b = logic_mod._build_doc(_person(tenant_id="t-2"))

        assert a["key_art_thumbnail"] == "/media/thumb/t/curated/320.webp"
        # t-2 authors no such type, so no key art leaks from t-1's catalog.
        assert b["key_art_thumbnail"] is None


class TestTheHandlerClearsTheMemo:
    def test_handler_calls_reset_caches(self):
        """Wiring assertion: the memo is per-INVOCATION only because the handler says so."""
        from workers.index_entities import handler as handler_mod

        with (
            patch.object(handler_mod.logic, "reset_caches") as reset,
            patch.object(handler_mod, "process_partial_response", return_value={}),
        ):
            handler_mod.handler({"Records": []}, MagicMock())

        reset.assert_called_once()

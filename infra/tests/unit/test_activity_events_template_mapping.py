"""The activity-events index mapping must cover every field that is written to it.

This index replaced the former ``audit-logs`` + ``activity-logs`` pair, and it
inherits the regressions both of those indexes shipped with — asserted here so
neither can come back:

1. **A written field the strict mapping omits rejects the whole document.** The
   index worker flattens the emitter-declared ``detail.activity`` block onto
   top-level keyword fields; the mapping is ``dynamic: strict``, so a field the
   worker writes but the mapping does not declare 400s the entire event. The
   original form of this bug lost precisely the security-relevant events (every
   ``AuthorizationDecision`` carried the undeclared fields).

2. **``detail`` must not be mapped field by field.** It is every event type's
   raw payload, and dynamically mapped the index's field count became the union
   of every detail shape ever published — it crossed OpenSearch's 1,000-field
   limit on a test deployment once schema ``BlockVersionPublished`` events (249
   distinct paths each) arrived, after which every event carrying an unmapped
   path was rejected with 400 and cycled through the retry queue.
   ``dynamic: False`` keeps the payload in ``_source`` without mapping it.

3. **A ``.keyword`` suffix on an already-keyword field matches nothing.** The
   read gateway terms on bare fields; these tests pin that no filtered field
   declares a multi-field, so the bare-field terms stay the correct form.

4. **Every rollover-minted index must inherit the READ alias** (and never the
   write alias — ISM owns that via ``rollover_alias``). Without the aliases
   block, a rollover left the read alias on the old index and every event
   written afterwards was invisible to the read-alias-only query gateway.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from constants import OpenSearch as OsConst

#: Top-level fields the index worker writes.
#: backend/src/audit/workers/index_audit_events/search_gateway.py::index_activity_event
#: (envelope fields always; the flattened activity fields when the emitter declared them).
WORKER_WRITES = frozenset(
    {
        "event_id",
        "tenant_id",
        "source",
        "detail_type",
        "detail",
        "timestamp",
        "ingested_at",
        "source_region",
        "source_account_id",
        # Flattened out of `detail.activity` for filterability and facets.
        "actor_id",
        "actor_type",
        "actor_label",
        "action_type",
        "resource_type",
        "resource_id",
        "resource_label",
        "severity",
    }
)

#: Fields the read gateway builds `term`/`terms` clauses (and facet aggregations) on.
#: backend/src/audit/api/search_gateway.py
GATEWAY_TERMS_ON = frozenset(
    {
        "tenant_id",
        "detail_type",
        "source",
        "actor_id",
        "actor_type",
        "action_type",
        "resource_type",
        "resource_id",
        "severity",
    }
)


@pytest.fixture(scope="module")
def mappings() -> dict:
    return OsConst.ACTIVITY_EVENTS_TEMPLATE_BODY["template"]["mappings"]


@pytest.fixture(scope="module")
def properties(mappings) -> dict:
    return mappings["properties"]


class TestStrictMappingCoversEveryWrittenField:
    def test_the_mapping_is_strict(self, mappings):
        """If this ever loosens, the rejection risk goes away but so does the guarantee.

        Asserted so the test below cannot be trivially satisfied by making the
        mapping dynamic — that would be a different (and much looser) decision.
        """
        assert mappings["dynamic"] == "strict"

    @pytest.mark.parametrize("field", sorted(WORKER_WRITES))
    def test_every_written_field_is_declared(self, properties, field):
        """A strict mapping rejects the whole document over one undeclared field."""
        assert field in properties, (
            f"the index worker writes top-level '{field}' but the mapping does not "
            "declare it; `dynamic: strict` rejects the entire document with 400"
        )

    def test_summary_is_the_only_text_field(self, properties):
        """Free text goes through `summary` alone; everything filterable is keyword."""
        text_fields = {f for f, m in properties.items() if m.get("type") == "text"}
        assert text_fields == {"summary"}


class TestDetailDoesNotGrowTheMapping:
    def test_detail_is_not_dynamically_mapped(self, properties):
        assert properties["detail"] == {"type": "object", "dynamic": False}

    def test_no_gateway_filters_on_a_detail_path(self):
        """Why ``dynamic: False`` loses nothing: every filtered field is top level."""
        assert not any(f == "detail" or f.startswith("detail.") for f in GATEWAY_TERMS_ON)

    def test_the_live_index_is_converged_with_the_same_mapping(self):
        """A template governs index CREATION only; the live write index gets this via
        the provisioner's put_mapping, so the rollover spec must carry these mappings."""
        source = (
            Path(__file__).resolve().parents[2] / "constructs" / "data" / "search_platform.py"
        ).read_text(encoding="utf-8")
        assert 'OsConst.ACTIVITY_EVENTS_TEMPLATE_BODY["template"]["mappings"]' in source


class TestQueryableFieldsHaveNoKeywordSubfield:
    @pytest.mark.parametrize("field", sorted(GATEWAY_TERMS_ON))
    def test_the_field_is_declared(self, properties, field):
        assert field in properties, f"the gateway filters on '{field}' but it is not mapped"

    @pytest.mark.parametrize("field", sorted(GATEWAY_TERMS_ON))
    def test_it_is_keyword_typed(self, properties, field):
        """`keyword` is already exact-match, so the gateway must term on the bare field."""
        assert properties[field]["type"] == "keyword", (
            f"'{field}' is filtered with a `term`, which does not analyze — a "
            "non-keyword mapping would make exact match unreliable"
        )

    @pytest.mark.parametrize("field", sorted(GATEWAY_TERMS_ON))
    def test_it_declares_no_multifield(self, properties, field):
        """The absence of `fields` is WHY `<field>.keyword` matches nothing.

        Pinned rather than left implicit: if someone later adds a multi-field here,
        the bare-field terms in the gateway stay correct, but the reasoning in
        its comments would no longer be, and that is worth a failing test.
        """
        assert "fields" not in properties[field], (
            f"'{field}' now declares a multi-field; re-check the gateway comments "
            "that explain why they term on the bare field"
        )


class TestRolloverCarriesTheReadAlias:
    """Every rollover-minted index MUST inherit the READ alias, and the template
    MUST NOT declare the WRITE alias.

    Root cause of a live regression on the predecessor indexes: the template
    declared no ``aliases`` block, so a rollover (manual or ISM-driven) moved
    only the write alias to the new index and left the read alias on the OLD
    one. The query gateway searches the READ alias only, so every event written
    after a rollover went invisible even though nothing was lost.

    The write alias is deliberately absent: ISM owns it through the
    ``rollover_alias`` setting, and a template that stamped
    ``{"is_write_index": True}`` onto every new index would give the stream two
    write indices and break rollover outright.
    """

    def test_template_declares_the_read_alias(self):
        aliases = OsConst.ACTIVITY_EVENTS_TEMPLATE_BODY["template"].get("aliases", {})
        assert OsConst.ACTIVITY_EVENTS_READ_ALIAS in aliases, (
            f"the template must declare read alias '{OsConst.ACTIVITY_EVENTS_READ_ALIAS}' "
            "so a rollover-minted index inherits it; without it, post-rollover events "
            "are invisible to the read-alias-only query gateway"
        )

    def test_read_alias_is_plain_not_a_write_index(self):
        """A plain alias fans out across every generation; a write index would not."""
        entry = OsConst.ACTIVITY_EVENTS_TEMPLATE_BODY["template"]["aliases"][
            OsConst.ACTIVITY_EVENTS_READ_ALIAS
        ]
        assert entry.get("is_write_index") is not True

    def test_template_does_not_declare_the_write_alias(self):
        """ISM owns the write alias; a template-stamped write index breaks rollover."""
        aliases = OsConst.ACTIVITY_EVENTS_TEMPLATE_BODY["template"].get("aliases", {})
        assert OsConst.ACTIVITY_EVENTS_WRITE_ALIAS not in aliases, (
            "the template must NOT declare the write alias: ISM moves it on rollover "
            "via rollover_alias, and stamping is_write_index onto every new index "
            "would give the stream two write indices"
        )

    def test_rollover_alias_setting_names_the_write_alias(self):
        """The ISM rollover_alias setting must name the write alias, not the read."""
        setting = OsConst.ACTIVITY_EVENTS_TEMPLATE_BODY["template"]["settings"][
            "index.plugins.index_state_management.rollover_alias"
        ]
        assert setting == OsConst.ACTIVITY_EVENTS_WRITE_ALIAS

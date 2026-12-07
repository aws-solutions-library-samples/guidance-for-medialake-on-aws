"""The audit-logs index mapping must cover every field that is written to it.

Two independent defects met on this index, and both were invisible to the suites
that existed:

1. The index worker promotes ``performed_by`` and ``severity`` out of ``detail`` to
   the top level so the query gateway can filter on them. The mapping is
   ``dynamic: strict`` and declared neither, so OpenSearch rejected the WHOLE
   document with 400 — losing precisely the events that carry an actor, which is
   every security-relevant one. Observed live on a dev environment: every
   ``AuthorizationDecision`` 400'd while ``NotificationRequested`` (which carries
   neither field) indexed fine.

2. The query gateway termed on ``tenant_id.keyword`` etc. Those fields are mapped
   as ``keyword``, which is ALREADY exact-match and carries no sub-field, so the
   term addressed nothing. It does not error — it matches nothing — and because the
   tenant term is mandatory for a tenant-scoped caller, every audit query returned
   zero results.

The pairing is what matters: a field the worker writes but the mapping omits is a
rejected document, and a field the gateway terms on with a ``.keyword`` suffix it
does not have is an empty result. So this asserts the mapping against both sides
rather than asserting the mapping alone.
"""

from __future__ import annotations

import pytest

from constants import OpenSearch as OsConst

#: Top-level fields the index worker writes.
#: backend/src/audit/workers/index_audit_events/search_gateway.py::index_audit_event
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
        # Promoted out of `detail` for filterability.
        "performed_by",
        "severity",
    }
)

#: Fields the read gateways build `term` clauses on.
#: backend/src/audit/api/search_gateway.py + backend/src/audit/infra/search_gateway.py
GATEWAY_TERMS_ON = frozenset({"tenant_id", "detail_type", "performed_by", "severity"})


@pytest.fixture(scope="module")
def mappings() -> dict:
    return OsConst.AUDIT_LOGS_TEMPLATE_BODY["template"]["mappings"]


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

    def test_promoted_filter_fields_are_declared(self, properties):
        """Named explicitly — these two are the regression."""
        assert properties["performed_by"] == {"type": "keyword"}
        assert properties["severity"] == {"type": "keyword"}


class TestDetailDoesNotGrowTheMapping:
    """``detail`` is every event type's raw payload; it must not be mapped field by field.

    Dynamically mapped, the index's field count became the union of every detail shape
    ever published, and it crossed OpenSearch's 1,000-field limit on a test deployment once schema
    ``BlockVersionPublished`` events (249 distinct paths each) arrived — after which every
    event carrying an unmapped path was rejected with 400 and cycled through the retry
    queue. ``dynamic: False`` keeps the payload in ``_source`` without mapping it.
    """

    def test_detail_is_not_dynamically_mapped(self, properties):
        assert properties["detail"] == {"type": "object", "dynamic": False}

    def test_no_gateway_filters_on_a_detail_path(self):
        """Why ``dynamic: False`` loses nothing: every filtered field is top level."""
        assert not any(f == "detail" or f.startswith("detail.") for f in GATEWAY_TERMS_ON)

    def test_the_live_index_is_converged_with_the_same_mapping(self):
        """A template governs index CREATION only; the live write index gets this via
        the provisioner's put_mapping, so the rollover spec must carry these mappings."""
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[2] / "constructs" / "data" / "search_platform.py"
        ).read_text(encoding="utf-8")
        assert 'OsConst.AUDIT_LOGS_TEMPLATE_BODY["template"]["mappings"]' in source


class TestQueryableFieldsHaveNoKeywordSubfield:
    @pytest.mark.parametrize("field", sorted(GATEWAY_TERMS_ON))
    def test_the_field_is_declared(self, properties, field):
        assert field in properties, f"gateways filter on '{field}' but it is not mapped"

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
        the bare-field terms in the gateways stay correct, but the reasoning in
        their comments would no longer be, and that is worth a failing test.
        """
        assert "fields" not in properties[field], (
            f"'{field}' now declares a multi-field; re-check the gateway comments "
            "that explain why they term on the bare field"
        )


class TestRolloverCarriesTheReadAlias:
    """Every rollover-minted index MUST inherit the READ alias, and the template
    MUST NOT declare the WRITE alias.

    Root cause of a live regression: neither audit-domain template declared an
    ``aliases`` block, so a rollover (manual or ISM-driven) moved only the write
    alias to the new index and left the read alias on the OLD one. The audit
    query gateway searches the READ alias only (``backend/src/audit/api/
    search_gateway.py``), so every event written after a rollover went invisible
    to the audit UI even though nothing was lost. Pinned so a future edit that
    drops the block fails here rather than silently at the next rollover.

    The write alias is deliberately absent: ISM owns it through the
    ``rollover_alias`` setting, and a template that stamped
    ``{"is_write_index": True}`` onto every new index would give the stream two
    write indices and break rollover outright.
    """

    #: (index label, template body, read alias, write alias).
    STREAMS = [
        (
            "audit-logs",
            OsConst.AUDIT_LOGS_TEMPLATE_BODY,
            OsConst.AUDIT_LOGS_READ_ALIAS,
            OsConst.AUDIT_LOGS_WRITE_ALIAS,
        ),
        (
            "activity-logs",
            OsConst.ACTIVITY_LOGS_TEMPLATE_BODY,
            OsConst.ACTIVITY_LOGS_READ_ALIAS,
            OsConst.ACTIVITY_LOGS_WRITE_ALIAS,
        ),
    ]

    @pytest.mark.parametrize(
        ("label", "body", "read_alias", "write_alias"),
        STREAMS,
        ids=[s[0] for s in STREAMS],
    )
    def test_template_declares_the_read_alias(self, label, body, read_alias, write_alias):
        aliases = body["template"].get("aliases", {})
        assert read_alias in aliases, (
            f"{label}'s template must declare read alias '{read_alias}' so a "
            "rollover-minted index inherits it; without it, post-rollover events are "
            "invisible to the read-alias-only audit gateway"
        )

    @pytest.mark.parametrize(
        ("label", "body", "read_alias", "write_alias"),
        STREAMS,
        ids=[s[0] for s in STREAMS],
    )
    def test_read_alias_is_plain_not_a_write_index(self, label, body, read_alias, write_alias):
        """A plain alias fans out across every generation; a write index would not."""
        entry = body["template"]["aliases"][read_alias]
        assert entry.get("is_write_index") is not True, (
            f"{label}'s read alias must stay a plain alias so it spans every "
            "generation; marking it the write index defeats the point"
        )

    @pytest.mark.parametrize(
        ("label", "body", "read_alias", "write_alias"),
        STREAMS,
        ids=[s[0] for s in STREAMS],
    )
    def test_template_does_not_declare_the_write_alias(self, label, body, read_alias, write_alias):
        """ISM owns the write alias; a template-stamped write index breaks rollover."""
        aliases = body["template"].get("aliases", {})
        assert write_alias not in aliases, (
            f"{label}'s template must NOT declare write alias '{write_alias}': ISM moves "
            "it on rollover via rollover_alias, and stamping is_write_index onto every "
            "new index would give the stream two write indices"
        )

    @pytest.mark.parametrize(
        ("label", "body", "read_alias", "write_alias"),
        STREAMS,
        ids=[s[0] for s in STREAMS],
    )
    def test_rollover_alias_setting_names_the_write_alias(
        self, label, body, read_alias, write_alias
    ):
        """The ISM rollover_alias setting must name the write alias, not the read."""
        setting = body["template"]["settings"][
            "index.plugins.index_state_management.rollover_alias"
        ]
        assert setting == write_alias, (
            f"{label}'s rollover_alias must be the write alias '{write_alias}', got '{setting}'"
        )

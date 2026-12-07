"""The materialized result set and its key.

The key is a safety mechanism, so the tests are written in two directions and the two are
not symmetric:

* **Must differ** — anything that changes the ordering or the membership. A shared key here
  serves one query's ordering for another, which is a wrong answer that looks entirely
  normal. Every one of these is a disclosure or a corruption.
* **Must match** — only where sharing is provably safe. Getting one of these wrong costs a
  cache MISS, which re-runs the pipeline. A latency event, never a wrong answer.

That asymmetry is why the "must differ" set is exhaustive and the "must match" set is
deliberately small.

"""

from __future__ import annotations

import json

import pytest
from domain.result_set import (
    BOUNDED_BY_FUSION_DEPTH,
    RESULT_SET_TTL_SECONDS,
    TENANT_UNIFORM_ACCESS_SCOPE,
    MaterializedResultSet,
    ResultRow,
    ResultSetTenantMismatch,
    normalize_query_text,
    page_of,
    result_set_key,
)

_BASE = {
    "tenant_id": "t-1",
    "profile_id": "sp-1",
    "profile_revision": 3,
    "query_text": "concert",
    "syntax": {"implicitOperator": "and", "maxTerms": 20},
    "filters": {"values": {"fld-tags": ["live"]}},
    "sort": "relevance",
    "order": "desc",
    "targets": ("assets", "segments"),
    "channels": ("assets", "segments"),
    "namespaces": {"segments": ("audio.transcript",)},
    "fusion": {"strategy": "rrf", "rrfK": 60, "depth": 300},
}


def _key(**overrides) -> str:
    return result_set_key(**{**_BASE, **overrides})


def _rows(count: int, *, asset_id: str = "a1") -> tuple[ResultRow, ...]:
    return tuple(
        ResultRow(doc_id=f"d{i}", document_kind="segment", asset_id=asset_id) for i in range(count)
    )


def _set(rows, *, bounded_at: int = 0, tenant_id: str = "t-1") -> MaterializedResultSet:
    return MaterializedResultSet(
        key="k",
        tenant_id=tenant_id,
        profile_id="sp-1",
        profile_revision=3,
        rows=tuple(rows),
        bounded_at=bounded_at,
    )


class TestTheKeyIsDeterministic:
    def test_the_same_inputs_give_the_same_key(self):
        assert _key() == _key()

    def test_the_key_does_not_depend_on_dict_insertion_order(self):
        """Two requests that built the same filters in a different order are the same
        query. Without a canonical serialization they would miss the cache forever — and
        worse, would each materialize their own set, so paging one would never see the
        other's rows."""
        a = _key(filters={"values": {"x": ["1"]}, "ranges": {"y": {"gte": 1}}})
        b = _key(filters={"ranges": {"y": {"gte": 1}}, "values": {"x": ["1"]}})
        assert a == b

    def test_namespace_order_does_not_matter(self):
        """The compiled clause sorts them, so two orders produce one query."""
        a = _key(namespaces={"segments": ("b", "a")})
        b = _key(namespaces={"segments": ("a", "b")})
        assert a == b

    def test_target_order_does_not_matter(self):
        assert _key(targets=("segments", "assets")) == _key(targets=("assets", "segments"))

    def test_it_is_a_hex_digest(self):
        key = _key()
        assert len(key) == 64
        assert all(c in "0123456789abcdef" for c in key)


class TestTheKeyMustDifferOnAnythingThatChangesTheOrdering:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("tenant_id", "t-2"),
            ("profile_id", "sp-2"),
            ("profile_revision", 4),
            ("query_text", "festival"),
            ("syntax", {"implicitOperator": "or", "maxTerms": 20}),
            ("filters", {"values": {"fld-tags": ["studio"]}}),
            ("sort", "createdAt"),
            ("order", "asc"),
            ("targets", ("assets",)),
            ("namespaces", {"segments": ("audio.speaker-turns",)}),
            ("scope_filters", ({"fieldId": "f", "operator": "equals", "value": "x"},)),
            ("fusion", {"strategy": "rrf", "rrfK": 10, "depth": 300}),
            ("rerank", {"enabled": True, "depth": 100}),
            ("merge_moments", True),
            ("semantic", True),
            ("include_deleted", True),
            ("access_scope", "principal:abc"),
        ],
    )
    def test_changing_it_changes_the_key(self, field, value):
        assert _key(**{field: value}) != _key()

    def test_channel_ORDER_changes_the_key(self):
        """Fusion tie-breaks on channel order, so the same channels fused in a different
        order are a different ordering. Sorting them here would let two genuinely different
        orderings share one materialized set."""
        assert _key(channels=("segments", "assets")) != _key(channels=("assets", "segments"))

    def test_a_republish_invalidates_by_key(self):
        """No eviction pass, and no window in which the previous revision's ordering can be
        served by a profile that would not produce it."""
        assert _key(profile_revision=4) != _key(profile_revision=3)

    def test_two_tenants_can_never_share_a_key(self):
        assert _key(tenant_id="t-1") != _key(tenant_id="t-2")


class TestTheKeyIgnoresPresentationOnlyInputs:
    def test_page_size_is_not_part_of_the_key(self):
        """Paging within one materialized set is the entire point. Keying on page size would
        re-materialize the whole ordering the moment a client changed it."""
        import inspect

        assert "page_size" not in inspect.signature(result_set_key).parameters
        assert "offset" not in inspect.signature(result_set_key).parameters


class TestTheAccessScopeIsDesignedIn:
    def test_it_defaults_to_the_tenant_uniform_sentinel(self):
        """Present from the start with a constant value, so enabling principal-dependent
        authorization is a change of VALUE, not of shape. A component added later is a
        component someone has to remember to add — and forgetting it here is a
        cross-principal disclosure."""
        assert _key() == _key(access_scope=TENANT_UNIFORM_ACCESS_SCOPE)

    def test_a_principal_scope_changes_every_key(self):
        assert _key(access_scope="principal:reader") != _key()

    def test_two_principals_get_different_keys(self):
        assert _key(access_scope="principal:a") != _key(access_scope="principal:b")


class TestQueryNormalization:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("  concert  ", "concert"),
            ("live    concert", "live concert"),
            ("Concert", "concert"),
            ("LIVE Concert", "live concert"),
            ("live\tconcert\n", "live concert"),
        ],
    )
    def test_whitespace_and_case_are_normalized(self, raw, expected):
        """Both are provably irrelevant: the analyzers lowercase, and repeated whitespace
        produces the same token stream."""
        assert normalize_query_text(raw) == expected

    def test_normalized_variants_share_a_key(self):
        assert _key(query_text="  Concert ") == _key(query_text="concert")

    def test_punctuation_is_not_normalized(self):
        """A quoted phrase is a different query. Normalizing punctuation would risk serving
        one query's ordering for another, and the asymmetry says never take that risk to
        save a cache miss."""
        assert _key(query_text='"live concert"') != _key(query_text="live concert")

    def test_operators_are_not_normalized(self):
        assert _key(query_text="live AND concert") != _key(query_text="live concert")


class TestPaging:
    def test_the_first_page_starts_at_zero(self):
        page = page_of(_set(_rows(10)), page_size=4)
        assert [r.doc_id for r in page.rows] == ["d0", "d1", "d2", "d3"]
        assert page.next_offset == 4
        assert page.has_more is True

    def test_a_middle_page_resumes_at_the_offset(self):
        page = page_of(_set(_rows(10)), offset=4, page_size=4)
        assert [r.doc_id for r in page.rows] == ["d4", "d5", "d6", "d7"]
        assert page.next_offset == 8

    def test_the_last_page_reports_no_more(self):
        page = page_of(_set(_rows(10)), offset=8, page_size=4)
        assert [r.doc_id for r in page.rows] == ["d8", "d9"]
        assert page.next_offset is None
        assert page.has_more is False

    def test_paging_to_the_end_never_repeats_or_skips_a_row(self):
        """Acceptance criterion 3. Walked exhaustively rather than spot-checked, because a
        repeat or a skip is invisible on any single page."""
        rows = _rows(23)
        seen: list[str] = []
        offset: int | None = 0
        while offset is not None:
            page = page_of(_set(rows), offset=offset, page_size=5)
            seen.extend(r.doc_id for r in page.rows)
            offset = page.next_offset
        assert seen == [r.doc_id for r in rows]

    def test_an_empty_set_is_one_empty_page_with_no_next(self):
        page = page_of(_set(()), page_size=5)
        assert page.rows == ()
        assert page.next_offset is None

    def test_a_negative_offset_serves_page_one(self):
        """A bookmarked or hand-edited cursor must not 500, and page 1 is the honest
        interpretation of a nonsensical offset."""
        page = page_of(_set(_rows(5)), offset=-10, page_size=2)
        assert [r.doc_id for r in page.rows] == ["d0", "d1"]

    def test_an_offset_past_the_end_is_empty_but_not_an_error(self):
        page = page_of(_set(_rows(5)), offset=500, page_size=2)
        assert page.rows == ()
        assert page.next_offset is None

    def test_a_page_size_below_one_raises(self):
        with pytest.raises(ValueError, match="at least 1"):
            page_of(_set(_rows(5)), page_size=0)


class TestTheBoundIsNamedNeverSilent:
    def test_reaching_the_bound_names_the_reason(self):
        """Acceptance criterion 3. An empty page reads as "no more matches", which is false
        — there are more matches and this service chose not to rank them."""
        result_set = _set(_rows(300), bounded_at=300)
        page = page_of(result_set, offset=295, page_size=10)
        assert page.bounded_reason == BOUNDED_BY_FUSION_DEPTH
        assert page.next_offset is None

    def test_a_set_shorter_than_its_bound_reports_nothing(self):
        """That set genuinely ended, so claiming a bound would invent a limitation."""
        page = page_of(_set(_rows(12), bounded_at=300), offset=8, page_size=10)
        assert page.bounded_reason is None

    def test_a_middle_page_of_a_bounded_set_reports_nothing(self):
        """The reason belongs where the caller actually runs out, not on every page."""
        page = page_of(_set(_rows(300), bounded_at=300), offset=0, page_size=10)
        assert page.bounded_reason is None

    def test_a_set_with_no_recorded_bound_reports_nothing(self):
        page = page_of(_set(_rows(10)), offset=8, page_size=10)
        assert page.bounded_reason is None


class TestCrossTenantReadsAreRefused:
    def test_the_matching_tenant_passes_through(self):
        result_set = _set(_rows(3), tenant_id="t-1")
        assert result_set.for_tenant("t-1") is result_set

    def test_another_tenant_raises(self):
        """Acceptance criterion 6. The tenant is in the key AND in the partition key, so
        reaching this is a collision or a mis-scoped query — and the safe response to both
        is to fail, not to quietly re-run the pipeline."""
        with pytest.raises(ResultSetTenantMismatch):
            _set(_rows(3), tenant_id="t-1").for_tenant("t-2")

    def test_the_error_names_both_tenants(self):
        with pytest.raises(ResultSetTenantMismatch) as exc:
            _set(_rows(1), tenant_id="t-1").for_tenant("t-2")
        assert "t-1" in str(exc.value)
        assert "t-2" in str(exc.value)


class TestSerialization:
    def test_a_set_survives_a_round_trip(self):
        original = MaterializedResultSet(
            key="k",
            tenant_id="t-1",
            profile_id="sp-1",
            profile_revision=3,
            rows=(
                ResultRow(
                    doc_id="d1",
                    document_kind="segment",
                    matched_by=("assets", "segments"),
                    score=0.031,
                    asset_id="a1",
                ),
            ),
            bounded_at=300,
            stages={"fusion": {"strategy": "rrf"}},
        )
        assert MaterializedResultSet.from_dict(original.as_dict()) == original

    def test_provenance_survives_because_it_cannot_be_recomputed(self):
        """`matchedBy` is an output of the fusion that produced this ordering. Re-deriving
        it would mean re-running fusion, which is what materializing avoids."""
        row = ResultRow(doc_id="d1", document_kind="segment", matched_by=("a", "b"))
        assert ResultRow.from_dict(row.as_dict()).matched_by == ("a", "b")

    def test_an_empty_payload_reads_as_an_empty_set_rather_than_raising(self):
        """A malformed or truncated cache row must degrade to a MISS, which re-runs the
        pipeline. Raising would turn a cache problem into a failed search."""
        assert MaterializedResultSet.from_dict({}).rows == ()

    def test_a_semantic_moments_evidence_survives_the_round_trip(self):
        """The clip interval is the one part of a semantic row that cannot be re-fetched.

        A clip has no document of its own — the renderable document is the ASSET's — so
        "which moment matched, and how well" exists only as something retrieval computed.
        It rides in the overlay for exactly that reason, and this pins the hop where it was
        previously lost: page 2 of a cached ordering reads rows back from this payload, so
        an overlay that did not survive would leave every row past the first page as a bare
        asset with no interval, while page 1 looked correct.

        Floats specifically: the store serialises to JSON with ``default=str`` (a DynamoDB
        map cannot hold a Python float), so a float that stringified on the way out and
        never parsed back would arrive as ``"12.5"`` and break a player's seek.
        """
        evidence = {
            "score": 0.7134,
            "startSeconds": 12.5,
            "endSeconds": 18.25,
            "representation": "visual",
            "routeAlias": "video-visual-segment",
            "clipCount": 9,
        }
        row = ResultRow(
            doc_id="a-1",
            document_kind="asset",
            asset_id="a-1",
            score=0.031,
            overlay={"_semanticMoment": evidence, "start_ms": 12_500, "end_ms": 18_250},
        )

        restored = ResultRow.from_dict(json.loads(json.dumps(row.as_dict())))

        assert restored.overlay["_semanticMoment"] == evidence
        assert isinstance(restored.overlay["_semanticMoment"]["startSeconds"], float)
        assert (restored.overlay["start_ms"], restored.overlay["end_ms"]) == (12_500, 18_250)

    def test_two_moments_of_one_asset_stay_two_distinct_rows(self):
        """Per-segment rows share a ``doc_id`` — they render from the same asset document
        and are told apart by their overlays alone. So the cached ordering has to preserve
        both, and a de-duplication anywhere in this round trip would silently drop moments
        from every page after the first."""
        rows = tuple(
            ResultRow(
                doc_id="a-1",
                document_kind="asset",
                asset_id="a-1",
                overlay={"_semanticMoment": {"startSeconds": start}, "start_ms": start * 1000},
            )
            for start in (0, 20)
        )
        original = MaterializedResultSet(
            key="k", tenant_id="t-1", profile_id="sp-1", profile_revision=1, rows=rows
        )

        restored = MaterializedResultSet.from_dict(json.loads(json.dumps(original.as_dict())))

        assert len(restored.rows) == 2
        assert [r.overlay["_semanticMoment"]["startSeconds"] for r in restored.rows] == [0, 20]


class TestTheTtlIsACorrectnessBound:
    def test_it_is_ten_minutes(self):
        """The search design fixes it. Long enough to page a bounded set at human speed, short
        enough that a reindex cannot serve a stale ordering for long — and configuration
        changes do not depend on it at all, because they invalidate by key."""
        assert RESULT_SET_TTL_SECONDS == 600

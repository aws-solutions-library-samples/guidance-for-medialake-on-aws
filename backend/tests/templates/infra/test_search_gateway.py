"""Unit tests for TemplatesSearchGateway (injected fake OpenSearch client).

query building (doc_type + facet
filters + full-text), cursor pagination, category aggregation, upsert/delete by
deterministic doc id.
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.infra.search_gateway import TemplatesSearchGateway, doc_id


class FakeOS:
    """Minimal fake OpenSearch client capturing calls and returning canned data."""

    def __init__(
        self, hits=None, aggregations=None, *, index_present: bool = True, total=None
    ) -> None:
        self.searches: list[tuple[str, dict]] = []
        self.indexed: list[tuple[str, str, dict]] = []
        self.deleted: list[tuple[str, str]] = []
        self._hits = hits or []
        self._aggs = aggregations or {}
        self._total = total
        self._indices = FakeIndices(present=index_present)

    def search(self, index, body):
        self.searches.append((index, body))
        # `hits.total` is the matched count the listing reports. A stub omitting it
        # would make every count assertion read 0 and pass for the wrong reason.
        resolved = self._total if self._total is not None else len(self._hits)
        return {
            "hits": {"hits": self._hits, "total": {"value": resolved, "relation": "eq"}},
            "aggregations": self._aggs,
        }

    def index(self, index, id, body):  # noqa: A002 - matches opensearch-py signature
        self.indexed.append((index, id, body))

    def delete(self, index, id):  # noqa: A002
        self.deleted.append((index, id))

    @property
    def indices(self):
        return self._indices


class FakeIndices:
    """Stand-in for ``client.indices`` covering exists/create/delete."""

    def __init__(self, *, present: bool = True) -> None:
        self.present = present
        self.existence_checks: list[str] = []
        self.created: list[tuple[str, dict]] = []
        self.mapping_reads: list[str] = []
        self.deleted: list[str] = []

    def exists(self, index):  # noqa: A002
        self.existence_checks.append(index)
        return self.present

    def get_mapping(self, index):  # noqa: A002
        """``ensure_index`` inspects an EXISTING index for mapping drift, so the
        fake has to answer. Reports the declared mapping — i.e. no drift — which
        keeps these tests about create/no-op; drift itself is covered in
        ``test_search_gateway_drift.py``."""
        from templates.infra.search_gateway import INDEX_BODY

        self.mapping_reads.append(index)
        return {index: {"mappings": INDEX_BODY["mappings"]}}

    def create(self, index, body):  # noqa: A002
        self.created.append((index, body))
        self.present = True

    def delete(self, index):  # noqa: A002
        self.deleted.append(index)
        self.present = False


def _gw(**kw) -> tuple[TemplatesSearchGateway, FakeOS]:
    fake = FakeOS(**kw)
    return TemplatesSearchGateway(index_name="ml-templates", client=fake), fake


class TestDocId:
    def test_per_doc_type_ids(self) -> None:
        assert doc_id({"doc_type": "package", "package_id": "p"}) == "package:p"
        assert doc_id({"doc_type": "resource", "standalone_resource_id": "r"}) == "resource:r"
        assert (
            doc_id({"doc_type": "internal_template", "tenant_id": "t", "template_id": "x"})
            == "internal_template:t:x"
        )

    def test_unknown_doc_type_raises(self) -> None:
        with pytest.raises(ValueError, match="unknown doc_type"):
            doc_id({"doc_type": "bogus"})


class TestSearch:
    def test_builds_doc_type_facets_and_fulltext(self) -> None:
        gw, fake = _gw()
        gw.search(
            doc_type="package",
            search="sports",
            filters={"category": "workflow-suite", "resource_kinds": ["pipeline", "prompt"]},
        )
        _, body = fake.searches[0]
        filters = body["query"]["bool"]["filter"]
        assert {"term": {"doc_type": "package"}} in filters
        assert {"term": {"category": "workflow-suite"}} in filters
        assert {"terms": {"resource_kinds": ["pipeline", "prompt"]}} in filters
        assert body["query"]["bool"]["must"][0]["multi_match"]["query"] == "sports"

    def test_match_all_when_no_search(self) -> None:
        gw, fake = _gw()
        gw.search(doc_type="resource")
        _, body = fake.searches[0]
        assert body["query"]["bool"]["must"] == [{"match_all": {}}]

    def test_pagination_returns_cursor_on_full_page(self) -> None:
        hits = [
            {"_source": {"name": "A"}, "sort": ["A", "package:a"]},
            {"_source": {"name": "B"}, "sort": ["B", "package:b"]},
        ]
        gw, _ = _gw(hits=hits)
        items, cursor = gw.search(doc_type="package", page_size=2)
        assert [i["name"] for i in items] == ["A", "B"]
        assert json.loads(base64.b64decode(cursor).decode()) == ["B", "package:b"]

    def test_no_cursor_on_partial_page(self) -> None:
        hits = [{"_source": {"name": "A"}, "sort": ["A", "package:a"]}]
        gw, _ = _gw(hits=hits)
        _, cursor = gw.search(doc_type="package", page_size=20)
        assert cursor is None

    def test_cursor_is_passed_as_search_after(self) -> None:
        gw, fake = _gw()
        cursor = base64.b64encode(json.dumps(["B", "package:b"]).encode()).decode()
        gw.search(doc_type="package", cursor=cursor)
        _, body = fake.searches[0]
        assert body["search_after"] == ["B", "package:b"]


class TestAggregationAndWrites:
    def test_count_by_category(self) -> None:
        aggs = {"categories": {"buckets": [{"key": "workflow-suite", "doc_count": 12}]}}
        gw, _ = _gw(aggregations=aggs)
        assert gw.count_by_category(["package"]) == {"workflow-suite": 12}

    def test_upsert_uses_doc_id(self) -> None:
        gw, fake = _gw()
        gw.upsert({"doc_type": "package", "package_id": "sports-review-suite", "name": "S"})
        index, document_id, _ = fake.indexed[0]
        assert index == "ml-templates"
        assert document_id == "package:sports-review-suite"

    def test_delete(self) -> None:
        gw, fake = _gw()
        gw.delete("package:sports-review-suite")
        assert fake.deleted == [("ml-templates", "package:sports-review-suite")]


class TestTenantVisibilityFilter:
    """Browse constrained to the requesting tenant."""

    def _filter_json(self, body: dict) -> str:
        import json as _json

        return _json.dumps(body["query"]["bool"].get("filter", []))

    def test_external_availability_filter_injected(self) -> None:
        gw, fake = _gw()
        gw.search(doc_type="package", requesting_tenant_id="t-7")
        clause = self._filter_json(fake.searches[0][1])
        assert "tenant_availability_mode" in clause
        assert "all_tenants" in clause
        assert "allow_tenant_ids" in clause
        assert "deny_tenant_ids" in clause
        assert "t-7" in clause

    def test_internal_scope_filter_unions_the_named_partitions(self) -> None:
        """The union is stated over partition ids, not over derived ``scope``.

        Deriving it from ``scope == "platform"`` happened to select the same rows,
        but it expressed the union indirectly — a later change to how ``scope`` is
        derived would silently move the visibility boundary.
        """
        gw, fake = _gw()
        gw.search(doc_type="internal_template", requesting_tenant_id="t-7")
        clause = self._filter_json(fake.searches[0][1])
        assert "SYSTEM" in clause
        assert "PLATFORM" in clause
        assert "t-7" in clause

    def test_no_filter_without_requesting_tenant(self) -> None:
        gw, fake = _gw()
        gw.search(doc_type="package")
        clause = self._filter_json(fake.searches[0][1])
        assert "tenant_availability_mode" not in clause


class TestEnsureIndex:
    """The index is created with an explicit mapping, never by dynamic mapping.

    Under dynamic mapping every string field lands as ``text``, and the first
    catalog aggregation dies with ``search_phase_execution_exception`` — found
    live on a real cluster, invisible to fakes.
    """

    def test_creates_the_index_with_the_explicit_body_when_absent(self) -> None:
        from templates.infra.search_gateway import INDEX_BODY

        gw, fake = _gw(index_present=False)
        assert gw.ensure_index() is True
        assert fake.indices.created == [("ml-templates", INDEX_BODY)]

    def test_present_index_is_a_no_op(self) -> None:
        gw, fake = _gw(index_present=True)
        assert gw.ensure_index() is False
        assert fake.indices.created == []

    def test_every_aggregated_or_sorted_field_is_exact_match(self) -> None:
        """The compilers' terms/aggs/sort fields must never be ``text``."""
        from templates.infra.search_gateway import INDEX_BODY

        properties = INDEX_BODY["mappings"]["properties"]
        # Every facet axis field, the availability fields, and the sort fields.
        exact = [
            "doc_type",
            "kind",
            "category",
            "tags",
            "required_integrations",
            "tenant_id",
            "scope",
            "publication_state",
            "availability_state",
            "tenant_availability_mode",
            "allow_tenant_ids",
            "deny_tenant_ids",
            "allowed_regions",
            "resource_kind",
        ]
        for field in exact:
            assert properties[field]["type"] == "keyword", field
        # The name sort reads the keyword subfield; `recent` reads a date.
        assert properties["name"]["fields"]["keyword"]["type"] == "keyword"
        assert properties["released_at"]["type"] == "date"
        # Nothing new may land searchable by accident.
        assert INDEX_BODY["mappings"]["dynamic"] == "false"

    def test_a_lost_creation_race_is_the_winners_success(self) -> None:
        from opensearchpy.exceptions import RequestError

        gw, fake = _gw(index_present=False)

        def _raise(index, body):  # noqa: A002
            raise RequestError(400, "resource_already_exists_exception", {})

        fake.indices.create = _raise
        assert gw.ensure_index() is False


class TestDropIndex:
    """The read model is rebuildable, so dropping it is recoverable."""

    def test_drops_an_existing_index(self) -> None:
        gw, fake = _gw()
        assert gw.drop_index() is True
        assert fake.indices.deleted == ["ml-templates"]

    def test_absent_index_is_a_no_op(self) -> None:
        gw, fake = _gw(index_present=False)
        assert gw.drop_index() is False
        assert fake.indices.deleted == []

    def test_checks_existence_before_deleting(self) -> None:
        gw, fake = _gw()
        gw.drop_index()
        assert fake.indices.existence_checks == ["ml-templates"]

    def test_a_vanished_index_is_treated_as_absent(self) -> None:
        from opensearchpy.exceptions import NotFoundError

        gw, fake = _gw()

        def _raise(index):  # noqa: A002
            raise NotFoundError(404, "index_not_found_exception", {})

        fake.indices.delete = _raise
        assert gw.drop_index() is False


class TestRelocatedGsiReads:
    """The two platform-wide GSI reads the re-key retired now compile to the projection.

    ``GSI1 DOMAIN#`` and ``GSI3 KIND#`` were the catalog table's only platform-wide
    index reads, which a tenant-partitioned index cannot express.
    """

    @staticmethod
    def _filters(body: dict) -> str:
        return json.dumps(body["query"]["bool"].get("filter", []))

    def test_resources_by_kind_filters_the_projection(self) -> None:
        gw, fake = _gw()
        gw.list_resources_by_kind("prompt")
        body = fake.searches[0][1]
        clause = self._filters(body)
        assert '"doc_type": "resource"' in clause
        assert '"resource_kind": "prompt"' in clause

    def test_internal_templates_by_domain_filters_the_projection(self) -> None:
        gw, fake = _gw()
        gw.list_internal_templates_by_domain("pipeline")
        clause = self._filters(fake.searches[0][1])
        assert '"doc_type": "internal_template"' in clause
        assert '"domain": "pipeline"' in clause

    def test_both_apply_visibility_when_a_tenant_is_supplied(self) -> None:
        """The retired GSI reads were platform-wide; these are not."""
        gw, fake = _gw()
        gw.list_resources_by_kind("prompt", requesting_tenant_id="t-7")
        gw.list_internal_templates_by_domain("pipeline", requesting_tenant_id="t-7")
        resource_clause = self._filters(fake.searches[0][1])
        internal_clause = self._filters(fake.searches[1][1])
        assert "tenant_availability_mode" in resource_clause
        assert "t-7" in resource_clause
        assert "SYSTEM" in internal_clause
        assert "PLATFORM" in internal_clause
        assert "t-7" in internal_clause

    def test_pagination_is_forwarded(self) -> None:
        gw, fake = _gw()
        gw.list_resources_by_kind("prompt", page_size=50)
        assert fake.searches[0][1]["size"] == 50


class TestCatalogQueryCompiler:
    """``search_gateway`` is the sole compiler, and the order it composes in is fixed."""

    @staticmethod
    def _query(**kwargs):
        from templates.domain.catalog_query import CatalogQuery

        return CatalogQuery.model_validate(kwargs)

    def _body(self, doc_types=("resource",), tenant="t-7", **kwargs):
        gw, _ = _gw()
        return gw.compile_catalog_query(
            doc_types=doc_types, query=self._query(**kwargs), requesting_tenant_id=tenant
        )

    def test_composition_order_is_tenant_then_availability_then_text_then_facets(self) -> None:
        """Visibility is decided before relevance.

        The order is what makes the query reviewable: no free-text or facet clause
        can widen what a tenant is allowed to see, because the visibility clauses
        are already in place when they are appended.
        """
        body = self._body(q="review", facets={"kind": ["prompt"]})
        clauses = json.dumps(body["query"]["bool"]["filter"])
        doc_type_at = clauses.index("doc_type")
        availability_at = clauses.index("tenant_availability_mode")
        facet_at = clauses.index('"kind"')
        assert doc_type_at < availability_at < facet_at
        # Free text is a `must`, never a filter — it scores, it does not gate.
        assert "multi_match" in json.dumps(body["query"]["bool"]["must"])

    def test_facets_or_within_a_group_and_and_across_groups(self) -> None:
        body = self._body(facets={"kind": ["prompt", "schema"], "category": ["review"]})
        filters = body["query"]["bool"]["filter"]
        assert {"terms": {"category": ["review"]}} in filters
        assert {"terms": {"kind": ["prompt", "schema"]}} in filters

    @staticmethod
    def _scoped(aggs: dict, axis: str) -> dict:
        """The re-applied filter under an axis's ``global`` aggregation."""
        return aggs[axis]["aggs"]["scoped"]["filter"]

    def test_facet_counts_exclude_their_own_group_selections(self) -> None:
        """The correction to the mock, and the reason the rail is usable.

        Counting a group under the full active filter set makes every unpicked
        value in that group zero, so the user can never see what adding a second
        value would yield. Each axis therefore aggregates under the *other*
        groups' filters only.
        """
        body = self._body(facets={"kind": ["prompt"], "category": ["review"]})
        aggs = body["aggs"]

        kind_filter = json.dumps(self._scoped(aggs, "kind"))
        assert "category" in kind_filter, "kind must still be constrained by category"
        assert '"kind"' not in kind_filter, "kind must NOT constrain its own counts"

        category_filter = json.dumps(self._scoped(aggs, "category"))
        assert '"kind"' in category_filter
        assert "category" not in category_filter

    def test_each_axis_aggregation_is_global_so_it_can_escape_its_own_filter(self) -> None:
        """Without ``global`` the exclusion above is unreachable.

        Aggregations run over the main query's result set, and the selected axis's
        own ``terms`` clause is in that query — so a plain ``filter`` sub-agg can
        only narrow what it already sees. Observed live: picking one category
        collapsed the CATEGORY group to that single value, and a user could not
        select a second value in a group they had already touched.
        """
        aggs = self._body(facets={"category": ["review"]})["aggs"]
        for axis in aggs:
            assert aggs[axis]["global"] == {}, f"{axis} must escape the query"
            assert "values" in aggs[axis]["aggs"]["scoped"]["aggs"]

    def test_a_global_aggregation_re_applies_visibility_and_free_text(self) -> None:
        """``global`` escapes the query, so anything the query enforced must be
        restated — otherwise the counts describe documents the caller cannot see
        (a disclosure bug) and ignore the search box."""
        body = self._body(q="sports", facets={"category": ["review"]})
        scoped = json.dumps(self._scoped(body["aggs"], "kind"))
        assert "multi_match" in scoped, "free text must constrain the counts"
        assert "sports" in scoped
        # Visibility travels as the availability/tenant clauses.
        assert "publication_state" in scoped or "tenant_availability_mode" in scoped

    def test_unselected_axes_aggregate_under_visibility_only(self) -> None:
        scoped = self._scoped(self._body()["aggs"], "kind")
        # No facet selections at all, so the only narrowing is visibility.
        clause = json.dumps(scoped)
        assert '"kind"' not in clause
        assert "publication_state" in clause or "tenant_availability_mode" in clause

    def test_every_selectable_axis_gets_an_aggregation(self) -> None:
        from templates.domain.facets import SELECTABLE_FACET_AXES

        aggs = self._body()["aggs"]
        assert set(aggs) == {axis.value for axis in SELECTABLE_FACET_AXES}

    def test_internal_templates_carry_the_partition_union_not_availability(self) -> None:
        """Internal templates are governed by partition; external by availability."""
        internal = json.dumps(self._body(doc_types=("internal_template",))["query"])
        assert "SYSTEM" in internal and "PLATFORM" in internal
        assert "tenant_availability_mode" not in internal

        external = json.dumps(self._body(doc_types=("resource",))["query"])
        assert "tenant_availability_mode" in external

    def test_sort_is_deterministic(self) -> None:
        assert self._body()["sort"][-1] == {"_id": {"order": "asc"}}
        recent = self._body(sort="recent")["sort"]
        assert "released_at" in json.dumps(recent[0])

    def test_every_sort_axis_maps_to_its_projection_field(self) -> None:
        """One field per axis (for sorting) — and every field must be
        keyword/date in the mapping, or the sort 400s into the degraded listing."""
        from templates.infra.search_gateway import _SORT_FIELD_BY_AXIS, INDEX_BODY

        expected = {
            "name": "name.keyword",
            "recent": "released_at",
            "category": "category",
            "content_type": "doc_type",
            "kind": "kind",
            "tags": "tags",
            "version": "version_sort",
        }
        assert expected == _SORT_FIELD_BY_AXIS

        properties = INDEX_BODY["mappings"]["properties"]
        for axis, field in expected.items():
            root = field.split(".")[0]
            declared = properties[root]
            if field.endswith(".keyword"):
                assert declared["fields"]["keyword"]["type"] == "keyword", axis
            else:
                assert declared["type"] in ("keyword", "date"), axis

    def test_column_sorts_honor_direction_and_default_ascending(self) -> None:
        category_default = self._body(sort="category")["sort"][0]
        assert category_default["category"]["order"] == "asc"

        version_desc = self._body(sort="version", order="desc")["sort"][0]
        assert version_desc["version_sort"]["order"] == "desc"
        # Unversioned entries stay at the end in both directions.
        assert version_desc["version_sort"]["missing"] == "_last"

        content_type = self._body(sort="content_type", order="asc")["sort"][0]
        assert "doc_type" in content_type

    def test_recent_defaults_to_newest_first_but_accepts_an_explicit_order(self) -> None:
        assert self._body(sort="recent")["sort"][0]["released_at"]["order"] == "desc"
        flipped = self._body(sort="recent", order="asc")["sort"][0]
        assert flipped["released_at"]["order"] == "asc"

    def test_order_parses_from_the_query_string_and_rejects_junk(self) -> None:
        import pytest
        from pydantic import ValidationError

        from templates.domain.catalog_query import CatalogQuery

        query = CatalogQuery.from_query_string({"sort": "category", "order": "desc"})
        assert query.sort.value == "category"
        assert query.order is not None and query.order.value == "desc"
        # Absent order is None — the axis's natural direction, not a forced asc.
        assert CatalogQuery.from_query_string({"sort": "recent"}).order is None
        # An unknown direction is a validation error, never a silent default.
        with pytest.raises(ValidationError):
            CatalogQuery.from_query_string({"order": "sideways"})

    def test_page_size_reaches_the_query(self) -> None:
        assert self._body(page_size=7)["size"] == 7

    def test_search_catalog_returns_items_cursor_and_facet_groups(self) -> None:
        hits = [{"_source": {"doc_type": "resource"}, "sort": ["a", "1"]}]
        aggregations = {
            "kind": {"values": {"buckets": [{"key": "prompt", "doc_count": 3}]}},
        }
        gw, _ = _gw(hits=hits, aggregations=aggregations)
        items, cursor, facets, total = gw.search_catalog(
            doc_types=("resource",), query=self._query(page_size=1), requesting_tenant_id="t-7"
        )
        assert items == [{"doc_type": "resource"}]
        assert cursor is not None
        kind_group = next(g for g in facets if g["axis"] == "kind")
        assert kind_group["values"] == [{"value": "prompt", "count": 3}]


class TestCursorContract:
    """A catalog cursor binds to the sort/order that minted it.

    A ``search_after`` payload is bare sort values, so a cursor minted under one
    ordering is structurally valid under most others — replayed after a sort change
    it resumes from a position that means nothing and silently serves a wrong page.
    These tests pin the refusal: same ordering round-trips, any other ordering is a
    422 ``CursorContractError``.

    Arity is NOT uniform across axes: most sort on ``[field, _id]`` but
    ``content_type_name`` sorts on ``[doc_type, name, _id]``. The decoder derives the
    expected arity from the clause the recorded axis produces, so neither shape can
    be mistaken for the other.
    """

    @staticmethod
    def _query(**kwargs):
        from templates.domain.catalog_query import CatalogQuery

        return CatalogQuery.model_validate(kwargs)

    def _mint(self, gw, **query_kwargs) -> str:
        _, cursor, _, _ = gw.search_catalog(
            doc_types=("resource",),
            query=self._query(page_size=1, **query_kwargs),
            requesting_tenant_id="t-7",
        )
        assert cursor is not None
        return cursor

    def _replay(self, gw, cursor: str, **query_kwargs) -> dict:
        return gw.compile_catalog_query(
            doc_types=("resource",),
            query=self._query(cursor=cursor, **query_kwargs),
            requesting_tenant_id="t-7",
        )

    def test_cursor_replayed_under_its_own_sort_and_order_pages_on(self) -> None:
        hits = [{"_source": {"doc_type": "resource"}, "sort": ["acme", "resource:a"]}]
        gw, _ = _gw(hits=hits)
        cursor = self._mint(gw, sort="name", order="asc")
        body = self._replay(gw, cursor, sort="name", order="asc")
        assert body["search_after"] == ["acme", "resource:a"]

    def test_cursor_minted_without_order_replays_under_the_natural_direction(self) -> None:
        """``order=None`` and the explicit natural direction are the same ordering.

        The binding is to the *resolved* direction, so a cursor minted with the
        implicit default is not spuriously rejected when the client later spells
        the same direction out (or vice versa).
        """
        hits = [{"_source": {"doc_type": "resource"}, "sort": ["acme", "resource:a"]}]
        gw, _ = _gw(hits=hits)
        implicit = self._mint(gw, sort="name")  # natural direction: asc
        assert self._replay(gw, implicit, sort="name", order="asc")["search_after"] == [
            "acme",
            "resource:a",
        ]
        explicit = self._mint(gw, sort="name", order="asc")
        assert self._replay(gw, explicit, sort="name")["search_after"] == [
            "acme",
            "resource:a",
        ]

    def test_cursor_replayed_under_a_different_sort_is_refused(self) -> None:
        from templates.domain.errors import CursorContractError

        hits = [{"_source": {"doc_type": "resource"}, "sort": ["acme", "resource:a"]}]
        gw, _ = _gw(hits=hits)
        cursor = self._mint(gw, sort="name")
        with pytest.raises(CursorContractError, match="sort=name"):
            self._replay(gw, cursor, sort="category")

    def test_cursor_replayed_under_a_different_order_is_refused(self) -> None:
        from templates.domain.errors import CursorContractError

        hits = [{"_source": {"doc_type": "resource"}, "sort": ["acme", "resource:a"]}]
        gw, _ = _gw(hits=hits)
        cursor = self._mint(gw, sort="name", order="asc")
        with pytest.raises(CursorContractError, match="order=asc"):
            self._replay(gw, cursor, sort="name", order="desc")

    def test_a_bare_values_cursor_is_refused_not_resumed(self) -> None:
        """The pre-binding format (and any hand-built list) is not a valid resume."""
        from templates.domain.errors import CursorContractError

        gw, _ = _gw()
        legacy = base64.b64encode(json.dumps(["acme", "resource:a"]).encode()).decode()
        with pytest.raises(CursorContractError, match="restart without a cursor"):
            self._replay(gw, legacy, sort="name")

    def test_a_cursor_with_the_wrong_search_after_arity_is_refused(self) -> None:
        """Every sort clause mints exactly [sort value, _id]; any other arity is forged."""
        from templates.domain.errors import CursorContractError

        gw, _ = _gw()
        for values in ([], ["only-one"], ["a", "b", "c"]):
            forged = base64.b64encode(
                json.dumps({"s": "name", "o": "asc", "a": values}).encode()
            ).decode()
            with pytest.raises(CursorContractError, match="restart without a cursor"):
                self._replay(gw, forged, sort="name", order="asc")

    def test_the_refusal_is_a_422_unprocessable_entity(self) -> None:
        """The mismatch maps to the closed-contract 422, not a generic 400/500."""
        from templates.domain.errors import CursorContractError

        hits = [{"_source": {"doc_type": "resource"}, "sort": ["acme", "resource:a"]}]
        gw, _ = _gw(hits=hits)
        cursor = self._mint(gw, sort="name")
        with pytest.raises(CursorContractError) as exc_info:
            self._replay(gw, cursor, sort="version")
        assert exc_info.value.status_code == 422
        assert exc_info.value.error_code == "TEMPLATE-031"

    def test_undecodable_cursor_still_raises_value_error(self) -> None:
        """Garbage input keeps its existing generic-400 path (``ValueError``)."""
        gw, _ = _gw()
        with pytest.raises(ValueError):
            self._replay(gw, "not-base64-json!!", sort="name")


class TestOneListVisibility:
    """The external catalog is one list, and each plane keeps its own gate.

    A later change turned ``doc_type: str | None`` into a required ``doc_types``
    sequence so packages and standalone resources can be listed together.
    The risk that change introduces is a shared gate: applying availability
    targeting to partition-scoped content, or the partition union to global
    content, either leaks or hides. So the compiler composes a **disjunction of
    fully-gated legs**, and these tests assert that rather than the shape of the
    JSON.
    """

    @staticmethod
    def _query(**kwargs):
        from templates.domain.catalog_query import CatalogQuery

        return CatalogQuery.model_validate(kwargs)

    def _body(self, doc_types, tenant="t-7", **kwargs):
        gw, _ = _gw()
        return gw.compile_catalog_query(
            doc_types=doc_types, query=self._query(**kwargs), requesting_tenant_id=tenant
        )

    def test_an_empty_doc_type_set_is_refused(self) -> None:
        """The old ``doc_type=None`` compiled to a body with NO visibility clause.

        Reachable only from a caller that forgot the argument — but a
        cross-tenant listing when reached, which is exactly the cross-tenant disclosure
        the availability specification exists to prevent. Refusing it makes the
        mistake unrepresentable.
        """
        with pytest.raises(ValueError, match="at least one doc_type"):
            self._body(())

    def test_both_external_types_share_one_availability_gate(self) -> None:
        body = self._body(("package", "resource"))
        clauses = json.dumps(body["query"]["bool"]["filter"])
        assert '"doc_type": ["package", "resource"]' in clauses
        assert "tenant_availability_mode" in clauses
        # No partition union: external content's reach is availability, not PK.
        assert "PLATFORM" not in clauses

    def test_a_mixed_listing_gates_each_plane_separately(self) -> None:
        body = self._body(("package", "internal_template"))
        legs = body["query"]["bool"]["filter"][0]["bool"]["should"]
        assert len(legs) == 2

        by_type = {json.dumps(leg["bool"]["filter"][0]): json.dumps(leg) for leg in legs}
        external = next(v for k, v in by_type.items() if "package" in k)
        internal = next(v for k, v in by_type.items() if "internal_template" in k)

        # Each leg carries its OWN gate and only its own.
        assert "tenant_availability_mode" in external
        assert "PLATFORM" not in external
        assert "PLATFORM" in internal
        assert "tenant_availability_mode" not in internal

    def test_a_mixed_listing_requires_a_leg_to_match(self) -> None:
        """`minimum_should_match` is what makes the disjunction a gate at all.

        Without it the `should` clauses are scoring hints and every document
        matches — the whole index, every tenant.
        """
        body = self._body(("package", "internal_template"))
        assert body["query"]["bool"]["filter"][0]["bool"]["minimum_should_match"] == 1


class TestCounts:
    """Both result counts are server-derived."""

    @staticmethod
    def _query(**kwargs):
        from templates.domain.catalog_query import CatalogQuery

        return CatalogQuery.model_validate(kwargs)

    def test_total_hits_are_tracked_or_the_count_silently_caps(self) -> None:
        gw, _ = _gw()
        body = gw.compile_catalog_query(
            doc_types=("package",), query=self._query(), requesting_tenant_id="t-7"
        )
        assert body["track_total_hits"] is True

    def test_search_catalog_reports_the_matched_total_not_the_page_length(self) -> None:
        hits = [{"_source": {"doc_type": "package"}, "sort": ["a", "1"]}]
        gw, _ = _gw(hits=hits, total=42)
        _, _, _, total = gw.search_catalog(
            doc_types=("package",), query=self._query(page_size=1), requesting_tenant_id="t-7"
        )
        assert total == 42

    def test_a_bare_int_total_is_still_read(self) -> None:
        """Older OpenSearch answers ``hits.total`` as an int, not an object."""
        from templates.infra.search_gateway import _read_total

        assert _read_total({"hits": {"total": 7}}) == 7
        assert _read_total({"hits": {"total": {"value": 7}}}) == 7
        assert _read_total({}) == 0

    def test_count_visible_compiles_the_same_visibility_as_the_listing(self) -> None:
        """ "Filtered from N" is only meaningful if N is the same corpus.

        The denominator is compiled by the same compiler from an empty query, so a
        separately written clause cannot make a narrowed listing look wider than
        the catalog it came from.
        """
        gw, fake = _gw(total=8)
        assert gw.count_visible(doc_types=("package", "resource"), requesting_tenant_id="t-7") == 8

        _, body = fake.searches[0]
        assert body["size"] == 0
        assert "aggs" not in body
        assert "sort" not in body
        clauses = json.dumps(body["query"]["bool"]["filter"])
        assert "tenant_availability_mode" in clauses
        assert '"doc_type": ["package", "resource"]' in clauses

    def test_count_visible_ignores_the_active_query(self) -> None:
        gw, fake = _gw(total=8)
        gw.count_visible(doc_types=("package",), requesting_tenant_id="t-7")
        _, body = fake.searches[0]
        assert body["query"]["bool"]["must"] == [{"match_all": {}}]
        assert "kind" not in json.dumps(body["query"]["bool"]["filter"])


class TestCompositeDefaultSort:
    """``content_type_name`` — the listing's default order.

    Packages before resources, alphabetical within each. It exists because sorting
    the catalog by ``name`` interleaved the handful of importable packages among
    seventy-odd individual resources, scattering the unit a user actually starts
    from through the whole list.

    It is the one composite axis, and the one three-element sort clause, which is
    why the cursor's arity is derived rather than hardcoded.
    """

    @staticmethod
    def _query(**kwargs):
        from templates.domain.catalog_query import CatalogQuery

        return CatalogQuery.model_validate(kwargs)

    def _body(self, **query_kwargs) -> dict:
        gw, fake = _gw()
        gw.search_catalog(
            doc_types=("package", "resource"),
            query=self._query(**query_kwargs),
            requesting_tenant_id="t-7",
        )
        _, body = fake.searches[0]
        return body

    def test_is_the_listing_default(self) -> None:
        # Not asserted via an explicit `sort=`: the point is what a caller who asks
        # for nothing gets.
        assert self._query().sort.value == "content_type_name"

    def test_sorts_doc_type_then_name_then_id(self) -> None:
        clause = self._body()["sort"]
        assert list(clause[0]) == ["doc_type"]
        assert list(clause[1]) == ["name.keyword"]
        # `_id` still tiebreaks last, so `search_after` cannot loop on two entries
        # sharing a doc type AND a name.
        assert clause[2] == {"_id": {"order": "asc"}}

    def test_packages_sort_before_resources_ascending(self) -> None:
        clause = self._body()["sort"]
        assert clause[0]["doc_type"]["order"] == "asc"
        # 'package' < 'resource' lexically, which is the whole mechanism.
        assert "package" < "resource"

    def test_direction_applies_to_both_keys(self) -> None:
        # A half-reversal — resources first but still A-Z within them — would be a
        # third ordering nobody asked for.
        clause = self._body(sort="content_type_name", order="desc")["sort"]
        assert clause[0]["doc_type"]["order"] == "desc"
        assert clause[1]["name.keyword"]["order"] == "desc"
        assert clause[2] == {"_id": {"order": "asc"}}

    def test_both_keys_are_exact_match_fields(self) -> None:
        """A ``text`` field here would 400 the query into the degraded listing."""
        from templates.infra.search_gateway import INDEX_BODY

        properties = INDEX_BODY["mappings"]["properties"]
        assert properties["doc_type"]["type"] == "keyword"
        assert properties["name"]["fields"]["keyword"]["type"] == "keyword"

    def test_is_deliberately_absent_from_the_per_axis_field_map(self) -> None:
        """The map is one field per axis; this axis is two, so it is special-cased.

        Pinned so the enum and the map cannot drift silently: every other axis must
        be in the map, and this one must not.
        """
        from templates.domain.catalog_query import CatalogSort
        from templates.infra.search_gateway import _SORT_FIELD_BY_AXIS

        mapped = set(_SORT_FIELD_BY_AXIS)
        every_axis = {axis.value for axis in CatalogSort}
        assert every_axis - mapped == {"content_type_name"}

    def test_its_cursor_round_trips_at_three_elements(self) -> None:
        from templates.infra.search_gateway import (
            _decode_catalog_cursor,
            _encode_catalog_cursor,
        )

        minted = _encode_catalog_cursor(
            sort="content_type_name", order=None, search_after=["package", "Alpha", "package:a"]
        )
        assert _decode_catalog_cursor(minted, sort="content_type_name", order=None) == [
            "package",
            "Alpha",
            "package:a",
        ]

    def test_a_two_element_cursor_is_refused_under_the_composite_axis(self) -> None:
        """The arity check is what stops a page-2 request resuming from nonsense.

        Hardcoding it to 2 — as it was before this axis existed — made the composite
        listing's first page work and its second page 422.
        """
        import pytest

        from templates.infra.search_gateway import (
            CursorContractError,
            _decode_catalog_cursor,
            _encode_catalog_cursor,
        )

        wrong_arity = _encode_catalog_cursor(
            sort="content_type_name", order=None, search_after=["Alpha", "package:a"]
        )
        with pytest.raises(CursorContractError):
            _decode_catalog_cursor(wrong_arity, sort="content_type_name", order=None)

    def test_a_three_element_cursor_is_refused_under_a_single_key_axis(self) -> None:
        import pytest

        from templates.infra.search_gateway import (
            CursorContractError,
            _decode_catalog_cursor,
            _encode_catalog_cursor,
        )

        wrong_arity = _encode_catalog_cursor(
            sort="name", order=None, search_after=["package", "Alpha", "package:a"]
        )
        with pytest.raises(CursorContractError):
            _decode_catalog_cursor(wrong_arity, sort="name", order=None)

    def test_a_composite_cursor_cannot_resume_a_name_listing(self) -> None:
        """Same refusal the other axes get — the axis is recorded, not inferred."""
        import pytest

        from templates.infra.search_gateway import (
            CursorContractError,
            _decode_catalog_cursor,
            _encode_catalog_cursor,
        )

        minted = _encode_catalog_cursor(
            sort="content_type_name", order=None, search_after=["package", "Alpha", "package:a"]
        )
        with pytest.raises(CursorContractError):
            _decode_catalog_cursor(minted, sort="name", order=None)

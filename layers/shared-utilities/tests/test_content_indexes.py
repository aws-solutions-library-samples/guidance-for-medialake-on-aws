"""``content_indexes``: names that parse back to the tenant, kind-scoped reads and writes.

Covers names (tenant ids that put ``_`` in names; ``tvec-`` never matching the retired
``vec-s3-*``), aliases and their filters, system and lifecycle clauses, ``knn.filter``,
``assert_document_matches``, ``ids`` page rendering, by-query operations, each kind's
fixed fields (no cross-kind scoring) and the admin helpers. The client is a recording fake.
"""

from __future__ import annotations

import fnmatch
import itertools
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, get_args
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st
from shared_utilities import content_indexes as ci
from shared_utilities.content_indexes import (
    AliasRole,
    ContentIndexError,
    DocumentKind,
    DocumentMismatchError,
    IndexName,
    InvalidTenantError,
)
from shared_utilities.content_mapping import METADATA, Family

T = "tnt_3f9c2a71b0d84e6a"
OTHER = "tnt_3f9c2a71b0d84e6b"
TENANTS = st.one_of(st.just("default"), st.from_regex(r"tnt_[0-9a-f]{16}", fullmatch=True))

sys.path.insert(0, str(Path(__file__).parent))
from _mapping_helpers import derive  # noqa: E402  (a sibling test helper, not a package)


class _Calls:
    """A namespace of the fake client (``indices``, ``cat``...) that records every call."""

    def __init__(self, client: FakeClient, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    def __getattr__(self, name: str) -> Any:
        def call(**kwargs: Any) -> Any:
            key = f"{self._prefix}{name}"
            self._client.calls.append((key, kwargs))
            result = self._client.responses.get(key, {})
            if isinstance(result, BaseException):
                raise result
            return result(**kwargs) if callable(result) else result

        return call


class FakeClient(_Calls):
    def __init__(self, **responses: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.responses = {key.replace("__", "."): value for key, value in responses.items()}
        super().__init__(self, "")
        for namespace in ("indices", "cat", "cluster", "nodes", "tasks"):
            setattr(self, namespace, _Calls(self, f"{namespace}."))

    def only(self, key: str) -> dict[str, Any]:
        matching = [kwargs for name, kwargs in self.calls if name == key]
        assert len(matching) == 1, self.calls
        return matching[0]


def _bool(body: dict[str, Any]) -> dict[str, Any]:
    return body["query"]["bool"]


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def test_names_have_the_design_20_2_forms() -> None:
    assert ci.physical(Family.ASSETS, T) == "assets_tnt_3f9c2a71b0d84e6a_r001"
    assert ci.physical("assets", "default") == "assets_default_r001"
    assert ci.physical(Family.ENTITIES, T, 12) == "entities_tnt_3f9c2a71b0d84e6a_r012"
    assert ci.read_alias(Family.VECTORS, T) == "vectors_tnt_3f9c2a71b0d84e6a_read"
    assert ci.write_alias(Family.ENTITIES, T) == "entities_tnt_3f9c2a71b0d84e6a_write"
    assert ci.read_alias(Family.ASSETS, T, DocumentKind.SEGMENT) == (
        "segments_tnt_3f9c2a71b0d84e6a_read"
    )
    assert ci.write_alias(Family.ASSETS, T, "asset") == "assets_tnt_3f9c2a71b0d84e6a_write"
    assert ci.read_alias(Family.ENTITIES, T, "relationship") == "entities_tnt_3f9c2a71b0d84e6a_read"
    assert ci.vector_field(1, 1) == "emb_0001_r001"


@given(tenant=TENANTS, revision=st.integers(min_value=1, max_value=999))
def test_every_index_and_alias_name_parses_back_to_its_tenant(tenant: str, revision: int) -> None:
    for family in Family:
        name = ci.physical(family, tenant, revision)
        assert ci.parse_name(name) == IndexName(name, family, tenant, None, revision)
        for role in AliasRole:
            alias = (ci.read_alias if role is AliasRole.READ else ci.write_alias)(family, tenant)
            assert ci.parse_name(alias) == IndexName(alias, family, tenant, role, None)
    for alias in ci.aliases(Family.ASSETS, tenant):
        parsed = ci.parse_name(alias)
        assert parsed is not None
        assert (parsed.family, parsed.tenant) == (Family.ASSETS, tenant)


def test_a_tenant_id_with_an_underscore_is_never_split() -> None:
    parsed = ci.parse_name("segments_tnt_3f9c2a71b0d84e6a_write")
    assert parsed == IndexName(
        "segments_tnt_3f9c2a71b0d84e6a_write",
        Family.ASSETS,
        T,
        AliasRole.WRITE,
        None,
        DocumentKind.SEGMENT,
    )


@pytest.mark.parametrize(
    "name",
    [
        "assets-0001",
        "entities-vectors-0001",
        "vec-osm-default-0001",
        "assets_tnt_3f9c2a71b0d84e6a",
        "assets_tnt_3f9c2a71b0d84e6a_r1",
        "assets_tnt_3f9c2a71b0d84e6a_r0001",
        "assets_tnt_3f9c2a71b0d84e6_r001",
        "assets_tnt_3F9C2A71B0D84E6A_r001",
        "assets_acme_r001",
        "segments_tnt_3f9c2a71b0d84e6a_r001",
        "collections-0001",
        "assets_default_read\n",
        "",
        None,
    ],
)
def test_names_that_are_not_content_names_do_not_parse(name: Any) -> None:
    assert ci.parse_name(name) is None


@pytest.mark.parametrize(
    "tenant",
    ["", "Default", "tnt_", "tnt_3f9c2a71b0d84e6", "tnt_3F9C2A71B0D84E6A", f"{T}_r001", None, 7],
)
def test_assert_tenant_refuses_ids_outside_the_grammar(tenant: Any) -> None:
    with pytest.raises(InvalidTenantError):
        ci.assert_tenant(tenant)
    with pytest.raises(InvalidTenantError):
        ci.physical(Family.ASSETS, tenant)


@given(first=TENANTS, second=TENANTS)
def test_a_tenant_pattern_matches_exactly_one_tenant(first: str, second: str) -> None:
    pattern = ci.family_pattern(Family.ASSETS, first)
    name = ci.physical(Family.ASSETS, second, 3)
    assert fnmatch.fnmatchcase(name, pattern) is (first == second)


@pytest.mark.parametrize(
    "name",
    [
        "assets-0001",
        "entities-0001",
        "entities-vectors-0001",
        "vec-osm-default-0001",
        "collections-0001",
        "models-0001",
        "search-telemetry-2026.11",
        "asset-search-000001",
    ],
)
def test_family_prefixes_match_no_deleted_or_kept_index(name: str) -> None:
    assert not any(name.startswith(prefix) for prefix in ci.NAME_PREFIXES)
    assert not any(fnmatch.fnmatchcase(name, ci.family_pattern(family)) for family in Family)


@pytest.mark.parametrize(("ordinal", "revision"), [(0, 1), (10_000, 1), (1, 0), (1, 1_000)])
def test_vector_field_bounds(ordinal: int, revision: int) -> None:
    with pytest.raises(ContentIndexError):
        ci.vector_field(ordinal, revision)


# ---------------------------------------------------------------------------
# S3 Vectors index names
# ---------------------------------------------------------------------------


@pytest.fixture
def deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")


@pytest.mark.usefixtures("deployment")
def test_s3_vector_index_names_carry_the_deployment_prefix() -> None:
    assert ci.s3_vector_index(T, 2) == "ml-dev-tvec-tnt-3f9c2a71b0d84e6a-0002"
    assert ci.s3_vector_index("default", 1) == "ml-dev-tvec-default-0001"
    assert "_" not in ci.s3_vector_index(T, 2)
    assert ci.s3_vector_index_pattern() == "ml-dev-tvec-*"
    assert ci.s3_vector_index_pattern(T) == "ml-dev-tvec-tnt-3f9c2a71b0d84e6a-*"


@given(tenant=TENANTS, ordinal=st.integers(min_value=1, max_value=9999))
def test_every_s3_vector_index_parses_back_to_its_tenant(tenant: str, ordinal: int) -> None:
    # Patched here rather than by a fixture: hypothesis refuses function-scoped fixtures.
    with mock.patch.dict(os.environ, {"RESOURCE_PREFIX": "ml", "ENVIRONMENT": "dev"}):
        name = ci.s3_vector_index(tenant, ordinal)
        assert ci.parse_s3_vector_index(name) == (tenant, ordinal)


@pytest.mark.usefixtures("deployment")
def test_tvec_never_matches_the_retired_vec_s3_names() -> None:
    name = ci.s3_vector_index(T, 1)
    assert not fnmatch.fnmatchcase(name, "vec-s3-*")
    assert not fnmatch.fnmatchcase(name, "*vec-s3-*")
    assert not fnmatch.fnmatchcase("vec-s3-tnt-3f9c2a71b0d84e6a-0001", ci.s3_vector_index_pattern())
    assert ci.parse_s3_vector_index("vec-s3-tnt-3f9c2a71b0d84e6a-0001") is None
    assert ci.parse_s3_vector_index("ml-prod-tvec-tnt-3f9c2a71b0d84e6a-0001") is None


def test_the_longest_prefix_and_environment_fit_the_s3_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RESOURCE_PREFIX", "p" * 10)
    monkeypatch.setenv("ENVIRONMENT", "e" * 20)
    assert len(ci.s3_vector_index(T, 9999)) == 62
    monkeypatch.setenv("ENVIRONMENT", "e" * 22)
    with pytest.raises(ContentIndexError, match="63"):
        ci.s3_vector_index(T, 1)


@pytest.mark.parametrize("missing", ["RESOURCE_PREFIX", "ENVIRONMENT"])
def test_s3_vector_index_raises_without_the_deployment_prefix(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setenv("RESOURCE_PREFIX", "ml")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv(missing, "")
    with pytest.raises(ContentIndexError):
        ci.s3_vector_index(T, 1)


# ---------------------------------------------------------------------------
# Aliases
# ---------------------------------------------------------------------------


def test_only_the_segments_aliases_carry_a_filter() -> None:
    segment = {"filter": {"term": {"document_kind": "segment"}}}
    assert ci.aliases(Family.ASSETS, T) == {
        f"assets_{T}_read": {},
        f"assets_{T}_write": {},
        f"segments_{T}_read": segment,
        f"segments_{T}_write": segment,
    }
    assert ci.aliases(Family.ENTITIES, T) == {f"entities_{T}_read": {}, f"entities_{T}_write": {}}
    assert ci.aliases(Family.VECTORS, T) == {f"vectors_{T}_read": {}, f"vectors_{T}_write": {}}
    assert ci.alias_names(Family.ASSETS, T, AliasRole.WRITE) == [
        f"assets_{T}_write",
        f"segments_{T}_write",
    ]


# ---------------------------------------------------------------------------
# Fixed fields per kind
# ---------------------------------------------------------------------------

_ANALYSED = frozenset({"scored", "analysed"})

#: A ledger with every type, an object and an array of objects, so a derived mapping shows
#: every ``copy_to`` a schema path could add to its kind's documents.
_EVERY_TYPE: dict[str, str] = {
    **{
        f"f_{t}": t
        for t in ("string", "text", "enum", "number", "integer", "boolean", "date", "datetime")
    },
    "f_object": "object",
    "f_object.sub": "string",
    "f_rows": "array<object>",
    "f_rows.sub": "text",
    "f_list": "array<string>",
}

#: One namespace of each mapped kind, as ``derive`` maps it into the kind's documents.
_DERIVED: dict[tuple[Family, DocumentKind], tuple[str, str]] = {
    (Family.ASSETS, DocumentKind.ASSET): ("custom.rights", "asset"),
    (Family.ASSETS, DocumentKind.SEGMENT): ("video.shots", "segment"),
    (Family.ENTITIES, DocumentKind.ENTITY): ("entity.person", "entity"),
}

_FAMILY_KIND_PAIRS = {
    (family, kind)
    for family in (Family.ASSETS, Family.ENTITIES)
    for kind in ci.FAMILY_KINDS[family]
}


def _copy_to_targets(mapping: Any) -> set[str]:
    if not isinstance(mapping, Mapping):
        return set()
    out: set[str] = set()
    for key, value in mapping.items():
        if key == "copy_to":
            out |= {value} if isinstance(value, str) else set(value)
        else:
            out |= _copy_to_targets(value)
    return out


def _analysed_or_scored(family: Family, kind: DocumentKind) -> set[str]:
    """The fixed analysed or scored fields of a kind, plus every ``copy_to`` target its
    derived schema paths add."""
    fields = {name for name, how in ci.KIND_FIELDS[(family, kind)].items() if how in _ANALYSED}
    if (family, kind) in _DERIVED:
        namespace, schema_kind = _DERIVED[(family, kind)]
        fields |= _copy_to_targets(derive(namespace, schema_kind, _EVERY_TYPE).mapping)
    return fields


def test_every_kind_of_assets_and_entities_declares_its_fields() -> None:
    assert set(ci.KIND_FIELDS) == _FAMILY_KIND_PAIRS
    assert set(ci.PUBLIC_READ_FIELDS) == _FAMILY_KIND_PAIRS
    indexings = set(get_args(ci.FieldIndexing))
    for fields in ci.KIND_FIELDS.values():
        assert set(fields.values()) <= indexings
        # ``metadata.{ns}`` is derived per namespace, never a fixed field.
        assert not any(name.split(".")[0] == METADATA for name in fields)


@pytest.mark.parametrize("family", [Family.ASSETS, Family.ENTITIES])
def test_no_analysed_or_scored_field_is_written_by_two_kinds(family: Family) -> None:
    # No cross-kind scoring: ``entity_names`` is the one exception.
    for first, second in itertools.combinations(sorted(ci.FAMILY_KINDS[family]), 2):
        shared = _analysed_or_scored(family, first) & _analysed_or_scored(family, second)
        assert shared <= {"entity_names"}, (first, second, shared)


def test_entity_names_is_the_only_field_asset_and_segment_documents_share_analysed() -> None:
    asset = _analysed_or_scored(Family.ASSETS, DocumentKind.ASSET)
    segment = _analysed_or_scored(Family.ASSETS, DocumentKind.SEGMENT)
    assert asset & segment == {"entity_names"}


def test_asset_values_copied_onto_segments_are_never_scored_there() -> None:
    # ``asset_title`` and the entity names are filter or display fields on segments.
    segment = ci.KIND_FIELDS[(Family.ASSETS, DocumentKind.SEGMENT)]
    assert segment["asset_title"] == "keyword"
    assert segment["entity_name_map"] == "disabled"
    assert segment["entity_names"] != "scored"


def test_the_public_read_fields_hold_the_28_2_examples() -> None:
    assert {
        "entity_links.entity_id",
        "entity_links.relationship_type",
        "entity_links.first_start_ms",
    } <= ci.PUBLIC_READ_FIELDS[(Family.ASSETS, DocumentKind.ASSET)]
    assert "entity_ids_here" in ci.PUBLIC_READ_FIELDS[(Family.ASSETS, DocumentKind.SEGMENT)]


def test_no_public_read_field_is_one_the_index_does_not_hold() -> None:
    # A disabled field is kept in ``_source`` only, so no reader can query it.
    for key, fields in ci.PUBLIC_READ_FIELDS.items():
        assert not {name for name in fields if ci.KIND_FIELDS[key].get(name) == "disabled"}, key


# ---------------------------------------------------------------------------
# Clauses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("family", "kind", "term"),
    [
        (Family.ASSETS, "asset", {"document_kind": "asset"}),
        (Family.ASSETS, "segment", {"document_kind": "segment"}),
        (Family.ENTITIES, "entity", {"document_kind": "entity"}),
        (Family.ENTITIES, "relationship", {"document_kind": "relationship"}),
        (Family.VECTORS, "emb_0001_r002", {"vector_field": "emb_0001_r002"}),
    ],
)
def test_system_clauses_are_the_tenant_and_exactly_one_kind_term(
    family: Family, kind: str, term: dict[str, str]
) -> None:
    assert ci.system_clauses(family, kind, T) == [{"term": {"tenant_id": T}}, {"term": term}]


@pytest.mark.parametrize(
    ("family", "kind"),
    [
        (Family.ASSETS, "entity"),
        (Family.ENTITIES, "segment"),
        (Family.ASSETS, "emb_0001_r001"),
        (Family.VECTORS, "asset"),
        (Family.VECTORS, "emb_1_r1"),
        (Family.ASSETS, "nope"),
    ],
)
def test_a_kind_outside_its_family_is_refused(family: Family, kind: str) -> None:
    with pytest.raises(ContentIndexError):
        ci.system_clauses(family, kind, T)
    with pytest.raises(ContentIndexError):
        ci.resolve_write_target(family, T, kind)


@pytest.mark.parametrize("kind", ["asset", "segment"])
def test_asset_and_segment_lifecycle_excludes_statuses_only(kind: str) -> None:
    filters, must_not = ci.lifecycle_clauses(Family.ASSETS, kind)
    # No version flag: versions live inside one asset and no document carries
    # is_latest_version, so a term on it would hide every asset and segment.
    assert filters == []
    assert must_not == [{"terms": {"status": ["deleted", "archived"]}}]


def test_entity_lifecycle_excludes_statuses_and_merged_identities() -> None:
    filters, must_not = ci.lifecycle_clauses(Family.ENTITIES, "entity")
    # Entity documents carry no is_latest_version; a filter on it would hide every entity.
    assert filters == []
    assert must_not == [
        {"terms": {"status": ["deleted", "archived"]}},
        {"terms": {"lifecycle_state": ["merged"]}},
    ]


@pytest.mark.parametrize(
    ("family", "kind"),
    [
        (Family.ENTITIES, "relationship"),
        (Family.VECTORS, "emb_0001_r001"),
    ],
)
def test_kinds_without_lifecycle_fields_refuse_lifecycle_clauses(family: Family, kind: str) -> None:
    with pytest.raises(ContentIndexError, match="hydrate"):
        ci.lifecycle_clauses(family, kind)


def test_a_plain_query_keeps_its_scoring_inside_the_clauses() -> None:
    caller = {"query": {"match": {"search_text": "boat"}}, "size": 5, "aggs": {"a": {}}}
    scoped = ci.scoped_body(Family.ASSETS, "asset", T, caller, lifecycle=True)
    assert _bool(scoped) == {
        "filter": [
            {"term": {"tenant_id": T}},
            {"term": {"document_kind": "asset"}},
        ],
        "must_not": [{"terms": {"status": ["deleted", "archived"]}}],
        "must": [{"match": {"search_text": "boat"}}],
    }
    assert (scoped["size"], scoped["aggs"]) == (5, {"a": {}})
    assert caller == {"query": {"match": {"search_text": "boat"}}, "size": 5, "aggs": {"a": {}}}


def test_a_body_without_a_query_gets_only_the_clauses() -> None:
    scoped = ci.scoped_body(Family.ENTITIES, "relationship", T, None, lifecycle=False)
    assert scoped == {
        "query": {
            "bool": {
                "filter": [{"term": {"tenant_id": T}}, {"term": {"document_kind": "relationship"}}]
            }
        }
    }


def test_system_clauses_land_inside_knn_filter_for_vectors() -> None:
    caller_filter = {"terms": {"asset_id": ["a1", "a2"]}}
    body = {
        "size": 20,
        "query": {"knn": {"emb_0001_r001": {"vector": [0.1], "k": 20, "filter": caller_filter}}},
    }
    scoped = ci.scoped_body(Family.VECTORS, "emb_0001_r001", T, body, lifecycle=False)
    assert set(scoped["query"]) == {"knn"}
    spec = scoped["query"]["knn"]["emb_0001_r001"]
    assert (spec["vector"], spec["k"]) == ([0.1], 20)
    assert spec["filter"] == {
        "bool": {
            "filter": [
                {"term": {"tenant_id": T}},
                {"term": {"vector_field": "emb_0001_r001"}},
                caller_filter,
            ]
        }
    }
    assert body["query"]["knn"]["emb_0001_r001"]["filter"] is caller_filter


@pytest.mark.parametrize("family", [Family.ASSETS, Family.ENTITIES])
def test_knn_queries_outside_the_vectors_family_are_refused(family: Family) -> None:
    # Entity embeddings stay in entities-vectors-0001, so no content index but vectors
    # holds a k-NN field.
    kind = "asset" if family is Family.ASSETS else "entity"
    body = {"query": {"knn": {"embedding_vector": {"vector": [0.3], "k": 10}}}}
    with pytest.raises(ContentIndexError, match="vectors family"):
        ci.scoped_body(family, kind, T, body, lifecycle=False)


@pytest.mark.parametrize(
    "body",
    [
        {"query": {"bool": {"must": [{"knn": {"emb_0001_r001": {"vector": [1], "k": 1}}}]}}},
        {"query": {"knn": {"emb_0001_r001": {"vector": [1], "k": 1}}, "boost": 2}},
        {"query": {"match_all": {}}, "rescore": {"query": {"knn": {}}}},
    ],
)
def test_a_knn_the_clauses_cannot_reach_is_refused(body: dict[str, Any]) -> None:
    with pytest.raises(ContentIndexError, match="k-NN"):
        ci.scoped_body(Family.VECTORS, "emb_0001_r001", T, body, lifecycle=False)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def test_search_goes_through_the_kinds_read_alias_with_its_clauses() -> None:
    client = FakeClient(search={"hits": {"hits": []}})
    ci.search(
        client,
        Family.ASSETS,
        "segment",
        tenant=T,
        body={"query": {"match": {"segment_text": "goal"}}},
        lifecycle=True,
        request_timeout=5,
    )
    call = client.only("search")
    assert call["index"] == f"segments_{T}_read"
    assert call["request_timeout"] == 5
    assert _bool(call["body"])["filter"] == [
        {"term": {"tenant_id": T}},
        {"term": {"document_kind": "segment"}},
    ]


def test_count_carries_the_clauses() -> None:
    client = FakeClient(count={"count": 7})
    assert ci.count(client, Family.ENTITIES, "entity", tenant=T, lifecycle=False) == 7
    call = client.only("count")
    assert call["index"] == f"entities_{T}_read"
    assert _bool(call["body"]) == {
        "filter": [{"term": {"tenant_id": T}}, {"term": {"document_kind": "entity"}}]
    }


def test_cached_pages_render_through_an_ids_search_never_mget() -> None:
    hits = [{"_id": "b", "_source": {"asset_id": "b"}}, {"_id": "a", "_source": {"asset_id": "a"}}]
    client = FakeClient(search={"hits": {"hits": hits}})
    found = ci.fetch_by_ids(
        client, Family.ASSETS, "asset", tenant=T, ids=["a", "b", "a", "c"], lifecycle=True
    )
    assert found == {"a": {"asset_id": "a"}, "b": {"asset_id": "b"}}
    assert [name for name, _ in client.calls] == ["search"]
    body = client.only("search")["body"]
    assert (body["size"], body["track_total_hits"]) == (3, False)
    clauses = _bool(body)
    assert clauses["must"] == [{"ids": {"values": ["a", "b", "c"]}}]
    assert {"term": {"tenant_id": T}} in clauses["filter"]
    assert {"term": {"document_kind": "asset"}} in clauses["filter"]
    assert "is_latest_version" not in json.dumps(body)
    assert clauses["must_not"] == [{"terms": {"status": ["deleted", "archived"]}}]


def test_an_empty_page_makes_no_call() -> None:
    client = FakeClient()
    assert ci.fetch_by_ids(client, Family.ASSETS, "asset", tenant=T, ids=[], lifecycle=True) == {}
    assert client.calls == []


def test_a_missing_index_is_raised_never_read_as_empty() -> None:
    client = FakeClient(search=RuntimeError("index_not_found_exception"))
    with pytest.raises(RuntimeError):
        ci.fetch_by_ids(client, Family.ASSETS, "asset", tenant=T, ids=["a"], lifecycle=True)


def test_open_pit_opens_the_kinds_read_alias_and_search_with_pit_scopes_each_page() -> None:
    client = FakeClient(create_pit={"pit_id": "p1"}, search={"hits": {"hits": []}})
    assert ci.open_pit(client, Family.ASSETS, "asset", tenant=T, keep_alive="2m") == {
        "pit_id": "p1"
    }
    assert client.only("create_pit") == {"index": f"assets_{T}_read", "keep_alive": "2m"}
    ci.search_with_pit(
        client,
        Family.ASSETS,
        "asset",
        tenant=T,
        pit_id="p1",
        keep_alive="2m",
        body={"query": {"match_all": {}}},
        lifecycle=False,
    )
    body = client.only("search")["body"]
    assert body["pit"] == {"id": "p1", "keep_alive": "2m"}
    assert {"term": {"document_kind": "asset"}} in _bool(body)["filter"]


def test_open_pit_refuses_a_kind_the_family_does_not_hold() -> None:
    client = FakeClient()
    with pytest.raises(ci.ContentIndexError):
        ci.open_pit(client, Family.ASSETS, "entity", tenant=T, keep_alive="2m")
    assert client.calls == []


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def test_resolve_write_target_names_the_kinds_write_alias() -> None:
    target = ci.resolve_write_target(Family.ASSETS, T, "segment")
    assert (target.index, target.family, target.tenant, target.kind) == (
        f"segments_{T}_write",
        Family.ASSETS,
        T,
        "segment",
    )
    during_rebuild = ci.resolve_write_target(Family.ASSETS, T, "asset", revision=1)
    assert during_rebuild.index == f"assets_{T}_r001"


def test_a_matching_document_passes() -> None:
    target = ci.resolve_write_target(Family.ENTITIES, T, "entity")
    ci.assert_document_matches(target, {"tenant_id": T, "document_kind": "entity"})
    vectors = ci.resolve_write_target(Family.VECTORS, T, "emb_0002_r001")
    ci.assert_document_matches(vectors, {"tenant_id": T, "vector_field": "emb_0002_r001"})


@pytest.mark.parametrize(
    ("family", "kind", "document"),
    [
        (Family.ASSETS, "asset", {"tenant_id": T, "document_kind": "segment"}),
        (Family.ASSETS, "segment", {"tenant_id": T, "document_kind": "asset"}),
        (Family.ASSETS, "asset", {"tenant_id": OTHER, "document_kind": "asset"}),
        (Family.ASSETS, "asset", {"document_kind": "asset"}),
        (Family.ASSETS, "asset", {"tenant_id": T}),
        (Family.ENTITIES, "entity", {"tenant_id": T, "document_kind": "relationship"}),
        (Family.VECTORS, "emb_0001_r001", {"tenant_id": T, "vector_field": "emb_0001_r002"}),
        (Family.VECTORS, "emb_0001_r001", {"tenant_id": T, "document_kind": "emb_0001_r001"}),
        (Family.VECTORS, "emb_0001_r001", {"tenant_id": OTHER, "vector_field": "emb_0001_r001"}),
    ],
)
def test_a_document_of_another_kind_or_tenant_is_refused(
    family: Family, kind: str, document: dict[str, Any]
) -> None:
    with pytest.raises(DocumentMismatchError):
        ci.assert_document_matches(ci.resolve_write_target(family, T, kind), document)


def test_by_query_operations_go_through_the_write_alias_with_the_kind_term() -> None:
    client = FakeClient()
    ci.delete_by_query(
        client,
        Family.ASSETS,
        "segment",
        tenant=T,
        body={"query": {"term": {"asset_id": "a1"}}},
        conflicts="proceed",
    )
    ci.update_by_query(client, Family.ASSETS, "asset", tenant=T, revision=2)
    delete = client.only("delete_by_query")
    assert delete["index"] == f"segments_{T}_write"
    assert delete["conflicts"] == "proceed"
    assert _bool(delete["body"]) == {
        "filter": [{"term": {"tenant_id": T}}, {"term": {"document_kind": "segment"}}],
        "must": [{"term": {"asset_id": "a1"}}],
    }
    update = client.only("update_by_query")
    assert update["index"] == f"assets_{T}_r002"
    assert {"term": {"document_kind": "asset"}} in _bool(update["body"])["filter"]


def test_reindex_copies_one_kind_with_its_term() -> None:
    client = FakeClient(reindex={"task": "n:1"})
    ci.reindex(
        client,
        Family.VECTORS,
        "emb_0003_r001",
        tenant=T,
        from_revision=1,
        to_revision=2,
        wait_for_completion=False,
    )
    call = client.only("reindex")
    assert call["wait_for_completion"] is False
    assert call["body"] == {
        "source": {
            "index": f"vectors_{T}_r001",
            "query": {
                "bool": {
                    "filter": [
                        {"term": {"tenant_id": T}},
                        {"term": {"vector_field": "emb_0003_r001"}},
                    ]
                }
            },
        },
        "dest": {"index": f"vectors_{T}_r002", "op_type": "create"},
        "conflicts": "proceed",
    }


# ---------------------------------------------------------------------------
# Admin helpers
# ---------------------------------------------------------------------------


def test_create_index_adds_every_alias_in_one_call() -> None:
    client = FakeClient()
    body = {"settings": {"index": {"auto_expand_replicas": "0-1"}}, "mappings": {"dynamic": False}}
    ci.create_index(client, Family.ASSETS, T, body, with_aliases=True)
    call = client.only("indices.create")
    assert call["index"] == f"assets_{T}_r001"
    assert call["body"]["aliases"] == ci.aliases(Family.ASSETS, T)
    assert call["body"]["mappings"] == {"dynamic": False}
    assert "aliases" not in body


def test_a_rebuild_revision_is_created_without_aliases() -> None:
    client = FakeClient()
    ci.create_index(client, Family.ENTITIES, T, {"settings": {}}, revision=2, with_aliases=False)
    call = client.only("indices.create")
    assert call == {"index": f"entities_{T}_r002", "body": {"settings": {}}}


def test_an_index_body_may_not_name_aliases() -> None:
    with pytest.raises(ContentIndexError):
        ci.create_index(FakeClient(), Family.ASSETS, T, {"aliases": {"x": {}}}, with_aliases=False)


def test_move_aliases_is_one_atomic_call_that_keeps_the_filters() -> None:
    client = FakeClient()
    ci.move_aliases(client, Family.ASSETS, T, to_revision=2, roles=[AliasRole.WRITE])
    actions = client.only("indices.update_aliases")["body"]["actions"]
    assert actions == [
        {
            "remove": {
                "index": f"assets_{T}_r*",
                "aliases": [f"assets_{T}_write", f"segments_{T}_write"],
            }
        },
        {"add": {"index": f"assets_{T}_r002", "alias": f"assets_{T}_write"}},
        {
            "add": {
                "index": f"assets_{T}_r002",
                "alias": f"segments_{T}_write",
                "filter": {"term": {"document_kind": "segment"}},
            }
        },
    ]
    with pytest.raises(ContentIndexError):
        ci.move_aliases(client, Family.ASSETS, T, to_revision=2, roles=[])


def test_mapping_helpers_address_the_write_alias_or_a_revision() -> None:
    client = FakeClient(
        indices__get_mapping={f"assets_{T}_r001": {"mappings": {"properties": {"a": {}}}}}
    )
    assert ci.get_mapping(client, Family.ASSETS, T) == {"properties": {"a": {}}}
    ci.put_mapping(client, Family.ASSETS, T, {"properties": {}}, revision=3)
    ci.put_settings(client, Family.VECTORS, T, {"index.mapping.total_fields.limit": 300})
    ci.forcemerge(client, Family.VECTORS, T, only_expunge_deletes=True)
    assert client.only("indices.get_mapping") == {"index": f"assets_{T}_write"}
    assert client.only("indices.put_mapping")["index"] == f"assets_{T}_r003"
    assert client.only("indices.put_settings") == {
        "index": f"vectors_{T}_write",
        "body": {"index.mapping.total_fields.limit": 300},
    }
    assert client.only("indices.forcemerge") == {
        "index": f"vectors_{T}_write",
        "only_expunge_deletes": True,
    }


def test_get_mapping_refuses_an_answer_for_several_indexes() -> None:
    client = FakeClient(indices__get_mapping={"a": {"mappings": {}}, "b": {"mappings": {}}})
    with pytest.raises(ContentIndexError):
        ci.get_mapping(client, Family.ASSETS, T)


def test_get_field_mapping_reads_the_read_alias_and_omits_unmapped_fields() -> None:
    mapped = {"full_name": "metadata.a.b.c", "mapping": {"c": {"type": "keyword"}}}
    client = FakeClient(
        indices__get_field_mapping={f"assets_{T}_r001": {"mappings": {"metadata.a.b.c": mapped}}}
    )
    found = ci.get_field_mapping(
        client, Family.ASSETS, T, ["metadata.a.b.c", "metadata.a.b.d"], kind="segment"
    )
    assert found == {"metadata.a.b.c": {"c": {"type": "keyword"}}}
    assert client.only("indices.get_field_mapping") == {
        "fields": "metadata.a.b.c,metadata.a.b.d",
        "index": f"segments_{T}_read",
    }


def test_list_indexes_returns_only_names_that_parse_back() -> None:
    rows = [
        {"index": f"assets_{T}_r002"},
        {"index": f"assets_{T}_r001"},
        {"index": "assets_stray"},
        {"index": f"assets_{OTHER}_r001"},
    ]
    client = FakeClient(cat__indices=rows)
    found = ci.list_indexes(client, Family.ASSETS, T)
    assert [index.name for index in found] == [f"assets_{T}_r001", f"assets_{T}_r002"]
    assert client.only("cat.indices")["index"] == f"assets_{T}_r*"
    every = ci.list_indexes(client, Family.ASSETS)
    assert {index.tenant for index in every} == {T, OTHER}


def test_alias_exists_delete_aliases_delete_index_and_task_status() -> None:
    client = FakeClient(indices__exists_alias=True, tasks__get={"completed": True})
    assert ci.alias_exists(client, Family.ENTITIES, T) is True
    ci.delete_aliases(client, Family.ENTITIES, T)
    ci.delete_index(client, Family.ENTITIES, T, 1)
    assert ci.task_status(client, "n:7") == {"completed": True}
    # Scoped with ``index=``, like the alias DELETE below it: ``_alias/{name}`` names no
    # INDEX, so the security plugin evaluates the request against ``*`` and a role holding
    # one family's patterns is refused. This assertion used to pin the
    # unscoped form, which is how that 403 reached a live deploy — see
    # ``test_content_index_request_scope.py``.
    assert client.only("indices.exists_alias") == {
        "index": f"entities_{T}_r*",
        "name": f"entities_{T}_write",
    }
    assert client.only("indices.delete_alias") == {
        "index": f"entities_{T}_r*",
        "name": f"entities_{T}_read,entities_{T}_write",
    }
    assert client.only("indices.delete") == {"index": f"entities_{T}_r001"}
    assert client.only("tasks.get") == {"task_id": "n:7"}

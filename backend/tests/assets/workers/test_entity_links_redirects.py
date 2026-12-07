"""The merge-redirect rule the asset and segment indexers share with the entity service.

A redirect chain is followed at most eight hops, is safe against a
cycle, and is cached per request. A bad redirect degrades one asset's related ids; it never
fails the indexing.
"""

from __future__ import annotations

import boto3
import pytest
from infra.entity_links import MAX_REDIRECT_DEPTH, follow_redirects
from moto import mock_aws


def _chain(links: dict[str, str]):
    calls: list[str] = []

    def merged_into(entity_id: str) -> str:
        calls.append(entity_id)
        return links.get(entity_id, "")

    return merged_into, calls


class TestFollowRedirects:
    def test_the_cap_matches_the_entity_services(self):
        assert MAX_REDIRECT_DEPTH == 8

    def test_an_entity_that_is_not_merged_resolves_to_itself(self):
        merged_into, _calls = _chain({})
        assert follow_redirects("a", merged_into) == "a"

    def test_a_single_redirect(self):
        merged_into, _calls = _chain({"a": "b"})
        assert follow_redirects("a", merged_into) == "b"

    def test_a_chain_is_followed_to_its_end(self):
        merged_into, _calls = _chain({"a": "b", "b": "c", "c": "d"})
        assert follow_redirects("a", merged_into) == "d"

    def test_a_chain_of_exactly_the_cap_resolves_fully(self):
        links = {f"e{i}": f"e{i + 1}" for i in range(8)}
        merged_into, _calls = _chain(links)
        assert follow_redirects("e0", merged_into) == "e8"

    def test_a_chain_beyond_the_cap_stops_at_the_cap_without_raising(self):
        links = {f"e{i}": f"e{i + 1}" for i in range(12)}
        merged_into, calls = _chain(links)
        assert follow_redirects("e0", merged_into) == "e8"
        assert len(calls) <= 9  # bounded: no walk past the cap

    def test_a_smaller_cap_is_honoured(self):
        merged_into, _calls = _chain({"a": "b", "b": "c", "c": "d"})
        assert follow_redirects("a", merged_into, max_depth=2) == "c"

    def test_a_two_entity_cycle_terminates_at_the_last_entity_before_it_repeats(self):
        merged_into, calls = _chain({"a": "b", "b": "a"})
        assert follow_redirects("a", merged_into) == "b"
        assert calls == ["a", "b"]

    def test_a_longer_cycle_terminates_too(self):
        merged_into, calls = _chain({"a": "b", "b": "c", "c": "a"})
        assert follow_redirects("a", merged_into) == "c"
        assert len(calls) == 3

    def test_a_self_redirect_resolves_to_itself(self):
        merged_into, _calls = _chain({"a": "a"})
        assert follow_redirects("a", merged_into) == "a"

    def test_a_cycle_entered_from_a_tail_does_not_loop(self):
        merged_into, _calls = _chain({"x": "a", "a": "b", "b": "a"})
        assert follow_redirects("x", merged_into) == "b"

    def test_the_cache_serves_a_repeat_without_reading(self):
        merged_into, calls = _chain({"a": "b", "b": "c"})
        cache: dict[str, str] = {}
        assert follow_redirects("a", merged_into, cache=cache) == "c"
        read = len(calls)
        assert follow_redirects("a", merged_into, cache=cache) == "c"
        assert len(calls) == read

    def test_every_entity_on_a_completed_chain_is_cached(self):
        merged_into, calls = _chain({"a": "b", "b": "c"})
        cache: dict[str, str] = {}
        follow_redirects("a", merged_into, cache=cache)
        assert cache == {"a": "c", "b": "c", "c": "c"}
        before = len(calls)
        assert follow_redirects("b", merged_into, cache=cache) == "c"
        assert len(calls) == before

    def test_a_chain_cut_short_by_the_cap_caches_only_its_start(self):
        """Its middle may continue further from another entry point: do not pin it."""
        links = {f"e{i}": f"e{i + 1}" for i in range(12)}
        merged_into, _calls = _chain(links)
        cache: dict[str, str] = {}
        follow_redirects("e0", merged_into, cache=cache)
        assert cache == {"e0": "e8"}
        assert follow_redirects("e4", merged_into, cache=cache) == "e12"

    def test_a_hub_survivor_is_read_once_for_many_losers(self):
        links = {f"l{i}": "hub" for i in range(5)}
        merged_into, calls = _chain(links)
        cache: dict[str, str] = {}
        assert {follow_redirects(f"l{i}", merged_into, cache=cache) for i in range(5)} == {"hub"}
        assert calls.count("hub") == 1


@pytest.fixture
def entities_table(monkeypatch):
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="t-entities",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "t-entities")
        monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "t-entities")
        from infra import entity_links

        monkeypatch.setattr(entity_links, "_table", None)
        yield table


def _entity(table, eid, **fields):
    table.put_item(
        Item={
            "PK": f"TENANT#t1#ENTITY#{eid}",
            "SK": "CORE",
            "entity_type_id": "person",
            "name": eid.upper(),
            **fields,
        }
    )


def _link(table, eid, rid="r1"):
    table.put_item(
        Item={
            "PK": "TENANT#t1#ASSET#a1",
            "SK": f"REL#{rid}",
            "direction": "outgoing",
            "source_id": "a1",
            "source_type": "asset",
            "target_id": eid,
            "target_type": "person",
        }
    )


def _links(table, *, direct, chain=(), **rows):
    """Seed entities named in *direct* and *chain* (``{id: merged_into}``)."""
    redirects = dict(chain)
    for eid in direct:
        _link(table, eid, f"r-{eid}")
    for eid in {*direct, *redirects, *redirects.values()}:
        merged = redirects.get(eid)
        _entity(table, eid, **({"merged_into": merged} if merged else {}), **rows.get(eid, {}))


class TestIndexedLinksFollowTheWholeChain:
    def test_a_merged_entity_resolves_to_the_end_of_its_chain(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _links(entities_table, direct=["a"], chain=[("a", "b"), ("b", "c")])
        links = entity_links_for_asset("t1", "a1")
        assert links.direct == (("a", "person"),)
        assert [(eid, via) for eid, _t, via in links.related] == [("c", "a")]

    def test_the_survivor_of_a_chain_is_not_dropped_to_the_middle(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _links(entities_table, direct=["a"], chain=[("a", "b"), ("b", "c")])
        assert "b" not in entity_links_for_asset("t1", "a1").all_ids

    def test_a_cycle_in_the_table_degrades_instead_of_hanging_or_failing(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _links(entities_table, direct=["a"], chain=[("a", "b"), ("b", "a")])
        links = entity_links_for_asset("t1", "a1")
        assert links.direct == (("a", "person"),)
        assert [eid for eid, _t, _v in links.related] == ["b"]

    def test_a_chain_longer_than_the_cap_stops_at_the_cap(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        chain = [(f"e{i}", f"e{i + 1}") for i in range(12)]
        _links(entities_table, direct=["e0"], chain=chain)
        links = entity_links_for_asset("t1", "a1")
        assert [eid for eid, _t, _v in links.related] == ["e8"]

    def test_two_merged_links_into_one_survivor_read_it_once_and_list_it_once(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _links(entities_table, direct=["a", "b"], chain=[("a", "s"), ("b", "s")])
        links = entity_links_for_asset("t1", "a1")
        assert [eid for eid, _t, _v in links.related] == ["s"]

    def test_a_survivor_that_is_in_trash_does_not_narrow_media(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _links(entities_table, direct=["a"], chain=[("a", "s")], s={"status": "deleted"})
        assert entity_links_for_asset("t1", "a1").related == ()

    def test_a_survivor_that_is_purging_does_not_narrow_media(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _links(entities_table, direct=["a"], chain=[("a", "s")], s={"status": "purging"})
        assert entity_links_for_asset("t1", "a1").related == ()


class TestPurgingIsTheSameAsTrash:
    def test_a_purging_direct_link_is_dropped(self, entities_table):
        from infra.entity_links import EMPTY_LINKS, entity_links_for_asset

        _link(entities_table, "p")
        _entity(entities_table, "p", status="purging")
        assert entity_links_for_asset("t1", "a1") == EMPTY_LINKS

    def test_a_trashed_direct_link_is_dropped_and_a_live_one_kept(self, entities_table):
        from infra.entity_links import entity_links_for_asset

        _link(entities_table, "t", "r1")
        _link(entities_table, "ok", "r2")
        _entity(entities_table, "t", status="deleted")
        _entity(entities_table, "ok", status="active")
        assert entity_links_for_asset("t1", "a1").direct == (("ok", "person"),)

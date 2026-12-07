"""The shared merge-redirect rule: depth cap, cycle-safe, cached."""

from __future__ import annotations

from shared_utilities.entity_redirects import MAX_REDIRECT_DEPTH, follow_redirects


def _chain(links: dict[str, str]):
    calls: list[str] = []

    def merged_into(entity_id: str) -> str:
        calls.append(entity_id)
        return links.get(entity_id, "")

    return merged_into, calls


def _line(length: int) -> dict[str, str]:
    return {f"n{i}": f"n{i + 1}" for i in range(length)}


class TestFollowRedirects:
    def test_the_cap_is_eight(self):
        assert MAX_REDIRECT_DEPTH == 8

    def test_an_unmerged_entity_resolves_to_itself(self):
        merged_into, _ = _chain({})
        assert follow_redirects("a", merged_into) == "a"

    def test_a_chain_is_followed_to_its_end(self):
        merged_into, _ = _chain({"a": "b", "b": "c", "c": "d"})
        assert follow_redirects("a", merged_into) == "d"

    def test_a_chain_of_exactly_the_cap_is_fully_followed(self):
        merged_into, _ = _chain(_line(MAX_REDIRECT_DEPTH))
        assert follow_redirects("n0", merged_into) == f"n{MAX_REDIRECT_DEPTH}"

    def test_a_longer_chain_stops_at_the_cap(self):
        merged_into, _ = _chain(_line(MAX_REDIRECT_DEPTH + 5))
        assert follow_redirects("n0", merged_into) == f"n{MAX_REDIRECT_DEPTH}"

    def test_a_cycle_ends_without_raising_or_looping(self):
        merged_into, calls = _chain({"a": "b", "b": "c", "c": "a"})
        assert follow_redirects("a", merged_into) == "c"
        assert len(calls) <= 4

    def test_a_self_redirect_resolves_to_itself(self):
        merged_into, _ = _chain({"a": "a"})
        assert follow_redirects("a", merged_into) == "a"

    def test_the_cache_resolves_a_hub_survivor_once(self):
        merged_into, calls = _chain({"a": "hub", "b": "hub", "c": "hub"})
        cache: dict[str, str] = {}
        assert [follow_redirects(i, merged_into, cache=cache) for i in "abc"] == ["hub"] * 3
        assert calls.count("hub") == 1
        assert follow_redirects("a", merged_into, cache=cache) == "hub"

    def test_a_capped_chain_does_not_cache_its_middle(self):
        merged_into, _ = _chain(_line(MAX_REDIRECT_DEPTH + 5))
        cache: dict[str, str] = {}
        follow_redirects("n0", merged_into, cache=cache)
        assert "n3" not in cache
        # Entering further down the same chain still gets its own full walk.
        assert follow_redirects("n3", merged_into, cache=cache) == f"n{3 + MAX_REDIRECT_DEPTH}"

    def test_a_broken_link_stops_at_the_last_entity_reached(self):
        merged_into, _ = _chain({"a": "b"})
        assert follow_redirects("a", merged_into) == "b"

"""Adding an item checks that the asset or entity exists in the caller's tenant.

Two layers: the gateway that asks Assets and Entities (``infra.reference_gateway``) and the
items service that refuses what does not exist, per item, without failing the batch.
"""

from __future__ import annotations

import threading

import pytest
import requests
from domain.models import ItemKind, ItemRef
from domain.ports import REF_FOUND, REF_NOT_FOUND, REF_UNAVAILABLE, RefCheck
from infra.assets_gateway import REFS_PER_CALL, AssetsMediaTypes
from infra.reference_gateway import ENTITIES_PER_CALL, ReferenceGateway

from .items_support import World, asset, entity, pages
from .support import TENANT
from .test_items_service import C, me
from .test_type_adapters import Response, resolved

URL = "https://api.example.test/v1"


def ref(asset_id: str) -> ItemRef:
    return ItemRef(
        kind=ItemKind.ASSET, ref_key=f"ASSET#{asset_id}", ref={"kind": "asset", "assetId": asset_id}
    )


def entity_ref(entity_id: str) -> ItemRef:
    return ItemRef(
        kind=ItemKind.ENTITY,
        ref_key=f"ENTITY#{entity_id}",
        ref={"kind": "entity", "entityId": entity_id},
    )


class Router:
    """A poster that answers by URL, safe to call from several threads."""

    def __init__(self, assets=None, entities=None) -> None:
        self.assets = assets
        self.entities = entities
        self.calls: list[tuple[str, dict]] = []
        self._lock = threading.Lock()

    def __call__(self, url, body, headers, timeout):
        with self._lock:
            self.calls.append((url, body))
        handler = self.assets if url.endswith("/assets/resolve") else self.entities
        response = handler(body) if callable(handler) else handler
        if isinstance(response, Exception):
            raise response
        return response


def assets_answer(known: dict[str, str]):
    def answer(body):
        results = []
        for item in body["refs"]:
            media = known.get(item["assetId"])
            results.append(resolved(media) if media else {"decision": "no_match"})
        return Response(body={"data": {"results": results}})

    return answer


def entities_answer(found: set[str], no_access: set[str] = frozenset()):
    def answer(body):
        results = []
        for entity_id in body["entityIds"]:
            state = (
                "found"
                if entity_id in found
                else "no_access"
                if entity_id in no_access
                else "not_found"
            )
            results.append({"entityId": entity_id, "result": state})
        return Response(status=200, body={"data": {"results": results}})

    return answer


def gateway(router: Router) -> ReferenceGateway:
    return ReferenceGateway(AssetsMediaTypes(URL, poster=router), URL, poster=router)


class TestReferenceGateway:
    def test_assets_and_entities_are_each_checked_with_one_call(self):
        router = Router(assets_answer({"a1": "Video"}), entities_answer({"e1"}))
        out = gateway(router).check(
            TENANT, [ref("a1"), ref("a2"), entity_ref("e1"), entity_ref("e2")]
        )
        assert out["ASSET#a1"] == RefCheck(REF_FOUND, "video")
        assert out["ASSET#a2"].status == REF_NOT_FOUND
        assert out["ENTITY#e1"].status == REF_FOUND
        assert out["ENTITY#e2"].status == REF_NOT_FOUND
        urls = sorted(url for url, _ in router.calls)
        assert urls == [f"{URL}/assets/resolve", f"{URL}/entities/batch-get"]

    def test_a_segment_is_checked_through_its_asset_once(self):
        router = Router(assets_answer({"a1": "video"}))
        segment = ItemRef(
            kind=ItemKind.ASSET_SEGMENT, ref_key="ASEG#a1#t#0#1", ref={"kind": "asset_segment"}
        )
        out = gateway(router).check(TENANT, [ref("a1"), segment])
        assert out["ASSET#a1"].status == REF_FOUND and out["ASEG#a1#t#0#1"].status == REF_FOUND
        [(_, body)] = router.calls
        assert body["refs"] == [{"kind": "asset", "assetId": "a1"}]

    def test_250_assets_are_three_calls_and_100_entities_one(self):
        router = Router(
            lambda body: assets_answer({f"a{n}": "image" for n in range(250)})(body),
            entities_answer({f"e{n}" for n in range(150)}),
        )
        refs = [ref(f"a{n}") for n in range(250)] + [entity_ref(f"e{n}") for n in range(150)]
        out = gateway(router).check(TENANT, refs)
        sizes = sorted(len(body.get("refs") or body["entityIds"]) for _, body in router.calls)
        assert sizes == sorted([REFS_PER_CALL, REFS_PER_CALL, 50, ENTITIES_PER_CALL, 50])
        assert all(answer.status == REF_FOUND for answer in out.values())

    @pytest.mark.parametrize(
        "bad",
        [requests.ConnectionError("down"), Response(status=503), Response(207, body=None)],
    )
    def test_a_failing_service_marks_only_its_own_refs_unavailable(self, bad):
        router = Router(bad, entities_answer({"e1"}))
        out = gateway(router).check(TENANT, [ref("a1"), entity_ref("e1")])
        assert out["ASSET#a1"].status == REF_UNAVAILABLE
        assert out["ENTITY#e1"].status == REF_FOUND

    def test_one_failing_chunk_does_not_fail_the_others(self):
        def answer(body):
            if body["refs"][0]["assetId"] == "a0":
                return Response(status=503)
            return assets_answer({f"a{n}": "image" for n in range(150)})(body)

        out = gateway(Router(answer)).check(TENANT, [ref(f"a{n}") for n in range(150)])
        statuses = [out[f"ASSET#a{n}"].status for n in range(150)]
        assert statuses[:100] == [REF_UNAVAILABLE] * 100
        assert statuses[100:] == [REF_FOUND] * 50

    def test_a_trashed_entity_and_an_unknown_one_read_the_same(self):
        out = gateway(Router(None, entities_answer(set(), no_access={"e1"}))).check(
            TENANT, [entity_ref("e1"), entity_ref("e2")]
        )
        assert out["ENTITY#e1"] == out["ENTITY#e2"] == RefCheck(REF_NOT_FOUND)

    def test_an_entity_missing_from_the_answer_is_unavailable(self):
        router = Router(None, Response(status=200, body={"data": {"results": []}}))
        assert (
            gateway(router).check(TENANT, [entity_ref("e1")])["ENTITY#e1"].status == REF_UNAVAILABLE
        )

    def test_no_endpoint_means_unavailable_not_an_error(self, monkeypatch):
        from infra import assets_gateway, reference_gateway

        monkeypatch.setattr(assets_gateway, "base_url_configured", lambda: False)
        monkeypatch.setattr(reference_gateway, "base_url_configured", lambda: False)
        router = Router()
        out = ReferenceGateway(AssetsMediaTypes(poster=router), poster=router).check(
            TENANT, [ref("a1"), entity_ref("e1")]
        )
        assert {a.status for a in out.values()} == {REF_UNAVAILABLE}
        assert router.calls == []

    def test_nothing_to_check_makes_no_call(self):
        router = Router()
        assert gateway(router).check(TENANT, []) == {}
        assert router.calls == []


class StubChecker:
    def __init__(self, answers: dict[str, RefCheck] | None = None, default=REF_FOUND) -> None:
        self.answers = answers or {}
        self.default = default
        self.calls: list[list[str]] = []

    def check(self, tenant_id, refs):
        self.calls.append([r.ref_key for r in refs])
        return {r.ref_key: self.answers.get(r.ref_key, RefCheck(self.default)) for r in refs}


@pytest.fixture
def make_world(dynamodb, clock):
    def build(checker):
        world = World(dynamodb, clock, references=checker)
        world.create(C)
        return world

    return build


class TestAddChecksExistence:
    def test_a_missing_item_is_not_stored_and_the_rest_proceed(self, make_world):
        checker = StubChecker({"ASSET#ghost": RefCheck(REF_NOT_FOUND)})
        world = make_world(checker)
        outcome = world.service.add_items(me(), C, [asset("a1"), asset("ghost"), entity("e1")])
        assert [(r.status, r.code) for r in outcome.results] == [
            ("added", None),
            ("failed", "REF_NOT_FOUND"),
            ("added", None),
        ]
        assert world.items.get(C, "ASSET#ghost") is None
        assert outcome.results[1].message == "The item does not exist"

    def test_an_unreachable_service_fails_only_those_items_and_stores_nothing(self, make_world):
        checker = StubChecker({"ENTITY#e1": RefCheck(REF_UNAVAILABLE)})
        world = make_world(checker)
        outcome = world.service.add_items(me(), C, [asset("a1"), entity("e1")])
        assert [(r.status, r.code) for r in outcome.results] == [
            ("added", None),
            ("failed", "REF_CHECK_UNAVAILABLE"),
        ]
        assert world.items.get(C, "ENTITY#e1") is None

    def test_a_checker_that_forgets_a_ref_is_treated_as_unavailable(self, make_world):
        class Forgetful:
            def check(self, tenant_id, refs):
                return {}

        outcome = make_world(Forgetful()).service.add_items(me(), C, [asset("a1")])
        assert outcome.results[0].code == "REF_CHECK_UNAVAILABLE"

    def test_adding_an_item_already_there_is_a_skip_and_asks_nobody(self, make_world):
        checker = StubChecker()
        world = make_world(checker)
        world.service.add_items(me(), C, [asset("a1")])
        checker.calls.clear()
        checker.default = REF_NOT_FOUND  # the asset is gone since; the row stays what it was
        again = world.service.add_items(me(), C, [asset("a1")])
        assert [(r.status, r.code) for r in again.results] == [("skipped", "ALREADY_A_MEMBER")]
        assert checker.calls == []

    def test_a_duplicate_in_one_request_is_checked_once(self, make_world):
        checker = StubChecker()
        world = make_world(checker)
        world.service.add_items(me(), C, [asset("a1"), asset("a1"), pages("a1")])
        [asked] = checker.calls
        assert asked.count("ASSET#a1") == 1

    def test_an_invalid_ref_is_refused_before_anything_is_asked(self, make_world):
        checker = StubChecker()
        world = make_world(checker)
        world.service.add_items(me(), C, [{"kind": "bogus"}])
        assert checker.calls == []

    def test_a_caller_without_write_access_asks_nobody(self, make_world):
        checker = StubChecker()
        world = make_world(checker)
        with pytest.raises(Exception):  # noqa: B017 - the access error type is not the point
            world.service.add_items(_stranger(), C, [asset("a1")])
        assert checker.calls == []

    def test_media_types_read_by_the_check_serve_the_type_rules(self, make_world):
        seen = {}

        class Rules:
            def check_add(self, collection_id, refs, known_media=None):
                seen.update(known_media or {})
                return {}

        checker = StubChecker({"ASSET#a1": RefCheck(REF_FOUND, "video")})
        world = make_world(checker)
        world.service._type_rules = Rules()  # noqa: SLF001
        world.service.add_items(me(), C, [asset("a1")])
        assert seen == {"a1": "video"}

    def test_rule_driven_adds_do_not_go_through_the_check(self):
        # The saved-match consumer writes rows through the store; ItemsService.add_items (and
        # with it the check) is the manual path only.
        from domain import rules_consumer

        assert "references" not in vars(rules_consumer)


def _stranger():
    from .service_support import caller

    return caller("u-stranger")

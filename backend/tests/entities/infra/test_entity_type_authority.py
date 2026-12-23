"""The authoritative entity-type confirmation used on a projection miss.

What is pinned here is the shape of the four answers, because the whole value of this
module is that it does not collapse them:

* a listed definition WITH a published major is ``EXISTS`` — the lag fix;
* a listed definition with NO published major is ``ABSENT``, not ``EXISTS``: the
  projection this stands in for is written on publish, and confirming on the definition
  alone would admit a view bound to a type that is not yet a contract;
* a seam that was asked and did not answer is ``UNKNOWN``, never ``ABSENT``;
* no seam configured at all is ``NOT_CONFIGURED``, never ``UNKNOWN`` — a static posture
  is not an outage.

V2 made this a POINT READ. A type slug is a block NAMESPACE, which is a block's identity,
so `GET /schemas/blocks/by-namespace/{ns}/config` answers directly — where V1 had to page a
list because schema ids were minted and not derived from the name. That removes a whole class
of failure this file used to guard: a cursor the module failed to follow silently truncated
the search into a false ``ABSENT``, invisible in any single-page fixture. There is no longer a
search to truncate, so those rows are gone rather than adapted.

"""

from __future__ import annotations

import json
from typing import Any

import pytest

MODULE = "infra.entity_type_authority"


@pytest.fixture(autouse=True)
def _endpoint(monkeypatch):
    monkeypatch.setenv("PLATFORM_API_BASE_URL", "https://api.example.test/v1")


@pytest.fixture
def authority():
    import infra.entity_type_authority as module

    return module


class _Response:
    """A minimal stand-in for ``requests.Response``."""

    def __init__(self, status_code: int = 200, payload: Any = None, *, raw: str | None = None):
        self.status_code = status_code
        self._payload = payload
        self._raw = raw

    def json(self) -> Any:
        if self._raw is not None:
            return json.loads(self._raw)  # raises, on purpose, for the unparseable row
        return self._payload


def _config(name: str, *, active_major: int | None = 1, status: str = "active") -> dict:
    """The by-namespace block-config envelope this module now reads."""
    return {
        "data": {
            "blockId": f"blk-{name}",
            "namespace": name,
            "grain": "whole",
            "status": status,
            "versioningEnabled": True,
            "promotionPolicy": {"writeMode": "direct"},
            "aliasPolicy": None,
            "activeMajor": active_major,
            "granularity": None,
        },
        "meta": {"timestamp": "2026-08-15T00:00:00Z"},
    }


def _stub(monkeypatch, authority, responses: list[_Response]) -> list[str]:
    """Install a fake ``signed_request``; returns the list of URLs it was called with."""
    called: list[str] = []
    queue = list(responses)

    def fake_signed_request(method, url, *, headers=None, timeout=None, **_kwargs):
        called.append(url)
        assert method == "GET"
        # The identity contract the Schema service's IAM routes require. Getting this
        # wrong is silent: the gateway refuses and the caller reads it as "no such type".
        assert headers["X-Source-Service"] == "entity-service"
        assert headers["X-Tenant-ID"]
        if not queue:
            raise AssertionError(f"unexpected extra call to {url}")
        return queue.pop(0)

    monkeypatch.setattr("infra.sigv4.signed_request", fake_signed_request)
    return called


class TestTheVerdicts:
    def test_a_published_type_is_confirmed(self, monkeypatch, authority):
        _stub(monkeypatch, authority, [_Response(payload=_config("episode"))])

        assert authority.confirm_entity_type("episode", "tenant-a") is authority.TypeVerdict.EXISTS

    def test_a_retired_type_is_absent(self, monkeypatch, authority):
        """``activeMajor`` is also null once every major is deprecated or archived. That is
        not a draft: the projection excludes retired types on purpose, and this fallback
        must not re-admit them. The block's lineage ``status`` tells the two nulls apart.
        """
        for status in ("deprecated", "archived"):
            _stub(
                monkeypatch,
                authority,
                [_Response(payload=_config("retired", active_major=None, status=status))],
            )
            assert (
                authority.confirm_entity_type("retired", "tenant-a") is authority.TypeVerdict.ABSENT
            )

    def test_a_namespace_no_block_claims_is_absent(self, monkeypatch, authority):
        """A 404 is the ONE response that establishes absence.

        It is read explicitly rather than folded into the non-2xx arm, because a 5xx must
        stay ``UNKNOWN`` — collapsing them would let an outage read as a mistyped slug.
        """
        _stub(monkeypatch, authority, [_Response(status_code=404, payload={})])

        assert authority.confirm_entity_type("episode", "tenant-a") is authority.TypeVerdict.ABSENT

    def test_a_definition_with_no_published_version_is_still_a_type(self, monkeypatch, authority):
        """A block the tenant has claimed is a real type even while its first version is a
        draft. The Templates import engine creates a type's view before it publishes the
        type (create everything, then activate everything), and refusing the draft here
        failed every first install of such a package on a live deploy. Admitting it does
        not ship a view against a non-contract: the view's own publish gate resolves the
        definition against the catalog and refuses while the type has no published major.
        """
        _stub(monkeypatch, authority, [_Response(payload=_config("episode", active_major=None))])

        assert authority.confirm_entity_type("episode", "tenant-a") is authority.TypeVerdict.EXISTS

    def test_a_seam_that_raises_is_unknown_not_absent(self, monkeypatch, authority):
        def boom(*_args, **_kwargs):
            raise TimeoutError("connect timeout")

        monkeypatch.setattr("infra.sigv4.signed_request", boom)

        assert authority.confirm_entity_type("episode", "tenant-a") is authority.TypeVerdict.UNKNOWN

    def test_a_non_2xx_is_unknown_not_absent(self, monkeypatch, authority):
        """403 is the interesting status, and the body is why this row is careful.

        403 is what an ungranted signed request gets, and reading it as "no such type" is
        how a missing IAM statement disguises itself as a content problem for the rest of
        the deployment's life. The payload here is a WELL-FORMED EMPTY PAGE on purpose:
        with a malformed body the shape check would catch the mistake anyway, and the row
        would pass with the status check deleted. Only a body that parses cleanly makes
        the status the load-bearing check.
        """
        _stub(monkeypatch, authority, [_Response(status_code=403, payload=_config("episode"))])

        assert authority.confirm_entity_type("episode", "tenant-a") is authority.TypeVerdict.UNKNOWN

    def test_an_unparseable_body_is_unknown(self, monkeypatch, authority):
        _stub(monkeypatch, authority, [_Response(raw="<html>gateway timeout</html>")])

        assert authority.confirm_entity_type("episode", "tenant-a") is authority.TypeVerdict.UNKNOWN

    def test_a_body_that_is_not_an_object_is_unknown(self, monkeypatch, authority):
        """A shape this service does not recognise is not an answer about the type."""
        _stub(monkeypatch, authority, [_Response(payload={"data": []})])

        assert authority.confirm_entity_type("episode", "tenant-a") is authority.TypeVerdict.UNKNOWN

    def test_no_configured_endpoint_is_its_own_answer(self, monkeypatch, authority):
        """Not ``UNKNOWN``: an absent endpoint is a posture, not an outage.

        The gate maps this to ``002`` — the projection is the only answer available, and
        it is the answer this service gave for the whole of Epics 1-4. Mapping it to a
        503 would make a mistyped type id retryable-forever.
        """
        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)

        assert (
            authority.confirm_entity_type("episode", "tenant-a")
            is authority.TypeVerdict.NOT_CONFIGURED
        )

    def test_an_empty_slug_asks_nobody(self, monkeypatch, authority):
        def boom(*_args, **_kwargs):
            raise AssertionError("must not call the seam for an empty slug")

        monkeypatch.setattr("infra.sigv4.signed_request", boom)

        assert authority.confirm_entity_type("", "tenant-a") is authority.TypeVerdict.ABSENT


class TestTheRouteItAsks:
    def test_it_point_reads_the_block_config_by_QUALIFIED_namespace(self, monkeypatch, authority):
        """The catalog id is BARE; a block is addressed by NAMESPACE.

        `episode` is the id a view binds and what the catalog stores; the block claiming it is
        namespaced `entity.episode`, so the authority re-qualifies via
        `namespace_for_type_slug`. This used to send the bare id, which no block claims, so
        the route answered an authoritative 404 and the cold path concluded ABSENT — the one
        verdict that makes the definition gate REJECT a type, returned for types that existed
        and were published.

        One call, not a paged walk. `activeMajor` on the response is what replaced V1's
        `status=active` filter plus its `activeMajors` list.
        """
        called = _stub(monkeypatch, authority, [_Response(payload=_config("entity.episode"))])

        authority.confirm_entity_type("episode", "tenant-a")

        assert len(called) == 1
        assert called[0].endswith("/v1/schemas/blocks/by-namespace/entity.episode/config")

    def test_a_dotted_id_is_url_encoded_not_split(self, monkeypatch, authority):
        """Block namespaces are dotted, and the qualifier makes them more so.

        Sent unencoded a slash-bearing segment would silently address a different route, and
        an unresolvable route here reads as "no such type".
        """
        called = _stub(
            monkeypatch, authority, [_Response(payload=_config("entity.acme.editorial"))]
        )

        authority.confirm_entity_type("acme.editorial", "tenant-a")

        assert called[0].endswith("/blocks/by-namespace/entity.acme.editorial/config")


def _rel_config(name: str, *, active_major: int | None = 1, status: str = "active") -> dict:
    """The by-namespace block-config envelope for a relationship-scoped block."""
    return {
        "data": {
            "blockId": f"blk-{name}",
            "namespace": name,
            "grain": "whole",
            "status": status,
            "versioningEnabled": True,
            "promotionPolicy": {"writeMode": "direct"},
            "aliasPolicy": None,
            "activeMajor": active_major,
            "granularity": None,
        },
        "meta": {"timestamp": "2026-08-15T00:00:00Z"},
    }


def _rel_version(
    *, source_types=("person",), target_types=("organization",), hierarchy=False
) -> dict:
    """The block-version envelope the relationship-type fallback's second call reads."""
    return {
        "data": {
            "relationship": {
                "sourceTypes": list(source_types),
                "targetTypes": list(target_types),
                "cardinality": "many_to_many",
                "reverseLabel": "",
                "allowCircular": False,
                "hierarchy": hierarchy,
                "endpointConstraints": {},
            }
        },
        "meta": {"timestamp": "2026-08-15T00:00:00Z"},
    }


class TestConfirmRelationshipType:
    """The projection-miss fallback one level deeper than `confirm_entity_type`: a
    PUBLISHED type needs its endpoint CONTRACT, not just an existence verdict, and a
    DRAFT type (created but not yet activated -- the create-then-activate-
    everything order) is a THIRD state neither `confirm_entity_type`'s two terminal
    verdicts have to represent, because unlike an entity-type reference, a relationship
    reference's OTHER rules (endpoint legality, counterpart types) have nothing to judge
    a draft against either way.
    """

    def test_a_published_relationship_type_is_confirmed_with_its_contract(
        self, monkeypatch, authority
    ):
        called = _stub(
            monkeypatch,
            authority,
            [
                _Response(payload=_rel_config("relationship.mentions")),
                _Response(payload=_rel_version(source_types=("person",), target_types=("topic",))),
            ],
        )

        result = authority.confirm_relationship_type("mentions", "tenant-a")

        assert result.verdict is authority.RelationshipTypeVerdict.EXISTS
        assert result.contract == {
            "source_types": ["person"],
            "target_types": ["topic"],
            "deprecated": False,
            "hierarchy": False,
            "source_schema_id": "blk-relationship.mentions",
            "resolvable_major": 1,
        }
        assert len(called) == 2
        assert called[0].endswith("/blocks/by-namespace/relationship.mentions/config")
        assert called[1].endswith("/blocks/blk-relationship.mentions/versions/1")

    def test_a_namespace_no_block_claims_is_absent(self, monkeypatch, authority):
        _stub(monkeypatch, authority, [_Response(status_code=404)])

        result = authority.confirm_relationship_type("ghost", "tenant-a")
        assert result.verdict is authority.RelationshipTypeVerdict.ABSENT
        assert result.contract is None

    def test_a_definition_with_no_published_version_is_a_draft(self, monkeypatch, authority):
        # A draft relationship type has no contract to read, but it is NOT absent --
        # the Templates import engine creates it and the view that binds it in the same
        # run, ahead of the activation phase that publishes it. Admitting it as a draft
        # (rather than ABSENT) is what lets the resolution layer add a permissive,
        # endpoint-free contract row instead of refusing the reference outright.
        _stub(
            monkeypatch,
            authority,
            [_Response(payload=_rel_config("relationship.ghost", active_major=None))],
        )

        result = authority.confirm_relationship_type("ghost", "tenant-a")
        assert result.verdict is authority.RelationshipTypeVerdict.DRAFT
        assert result.contract is None

    def test_a_retired_relationship_type_is_absent(self, monkeypatch, authority):
        _stub(
            monkeypatch,
            authority,
            [
                _Response(
                    payload=_rel_config(
                        "relationship.retired", active_major=None, status="deprecated"
                    )
                )
            ],
        )

        result = authority.confirm_relationship_type("retired", "tenant-a")
        assert result.verdict is authority.RelationshipTypeVerdict.ABSENT

    def test_a_seam_that_raises_on_the_second_call_is_unknown(self, monkeypatch, authority):
        calls = iter([_Response(payload=_rel_config("relationship.mentions"))])

        def fake(*_args, **_kwargs):
            try:
                return next(calls)
            except StopIteration:
                raise RuntimeError("boom") from None

        monkeypatch.setattr("infra.sigv4.signed_request", fake)

        result = authority.confirm_relationship_type("mentions", "tenant-a")
        assert result.verdict is authority.RelationshipTypeVerdict.UNKNOWN

    def test_a_version_with_no_relationship_block_is_unknown(self, monkeypatch, authority):
        _stub(
            monkeypatch,
            authority,
            [
                _Response(payload=_rel_config("relationship.mentions")),
                _Response(payload={"data": {}}),
            ],
        )

        result = authority.confirm_relationship_type("mentions", "tenant-a")
        assert result.verdict is authority.RelationshipTypeVerdict.UNKNOWN

    def test_an_empty_id_asks_nobody(self, monkeypatch, authority):
        def boom(*_args, **_kwargs):
            raise AssertionError("must not call the seam for an empty id")

        monkeypatch.setattr("infra.sigv4.signed_request", boom)

        result = authority.confirm_relationship_type("", "tenant-a")
        assert result.verdict is authority.RelationshipTypeVerdict.ABSENT

    def test_no_configured_endpoint_is_unknown(self, monkeypatch, authority):
        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)

        result = authority.confirm_relationship_type("mentions", "tenant-a")
        assert result.verdict is authority.RelationshipTypeVerdict.UNKNOWN

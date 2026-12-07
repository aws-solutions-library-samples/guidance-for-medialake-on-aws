"""The Me service's one cross-domain read: ``GET /tenants/{id}/display``.

Two properties matter here, and they pull in opposite directions:

* the call must carry the identity and tenant headers the authorizer requires, INSIDE
  the signed set — get either wrong and every lookup 403s;
* no failure mode may propagate. A tenant name is decoration on ``GET /me``;
  a profile route that 500s because a logo lookup timed out is a worse outcome than a
  chip showing an id.

The transport is injected, so none of this needs network, botocore or requests.
"""

from __future__ import annotations

import pytest
from infra.tenant_display_client import (
    TenantDisplayClient,
    get_tenant_display_client,
    reset_tenant_display_client,
)

ENDPOINT = "https://api.example.com/v1"

_RECORD = {
    "tenantId": "acme",
    "name": "Acme Broadcasting",
    "isDefault": False,
    "branding": {
        "logoUrl": "https://cdn.example.com/acme.png",
        "primaryColor": "#ff0000",
        "appName": "Acme Media",
    },
}


class _Recorder:
    """Transport double that records calls and replays a queued response."""

    def __init__(self, status=200, payload=None, raises=None):
        self.status = status
        self.payload = payload if payload is not None else dict(_RECORD)
        self.raises = raises
        self.calls: list[tuple[str, dict[str, str], float]] = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, dict(headers), timeout))
        if self.raises is not None:
            raise self.raises
        return self.status, self.payload


@pytest.fixture(autouse=True)
def _reset_singleton():
    reset_tenant_display_client()
    yield
    reset_tenant_display_client()


class TestTheRequestTheAuthorizerWillSee:
    def test_it_calls_the_display_route_for_the_named_tenant(self):
        transport = _Recorder()
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.get_tenant_display("acme")

        url, _, _ = transport.calls[0]
        assert url == f"{ENDPOINT}/tenants/acme/display"

    def test_it_names_itself_as_the_me_service(self):
        # The authorizer's IAM strategy resolves this header to SERVICE#users-service and
        # grants that item's allowedActions. A different value resolves to a different
        # identity — or to none, which fails closed.
        transport = _Recorder()
        TenantDisplayClient(ENDPOINT, transport=transport).get_tenant_display("acme")

        _, headers, _ = transport.calls[0]
        assert headers["X-Source-Service"] == "users-service"

    def test_it_sends_the_tenant_being_asked_about(self):
        # The IAM strategy REQUIRES X-Tenant-ID and denies the call when it is absent —
        # it no longer defaults an omitted tenant to the reserved `system` partition.
        transport = _Recorder()
        TenantDisplayClient(ENDPOINT, transport=transport).get_tenant_display("acme")

        _, headers, _ = transport.calls[0]
        assert headers["X-Tenant-ID"] == "acme"

    def test_the_timeout_is_short_enough_not_to_dominate_a_profile_read(self):
        transport = _Recorder()
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.get_tenant_display("acme")

        _, _, timeout = transport.calls[0]
        assert timeout <= 5.0, (
            f"timeout is {timeout}s; this lookup sits on the critical path of "
            "GET /me and must not be what makes it time out"
        )


class TestItReturnsTheDisplayRecord:
    def test_a_200_yields_the_record(self):
        client = TenantDisplayClient(ENDPOINT, transport=_Recorder())
        assert client.get_tenant_display("acme")["name"] == "Acme Broadcasting"

    def test_it_unwraps_the_platform_response_envelope(self):
        # Routes answer `{data: ...}` via json_response; a bare record is also accepted
        # so the client does not break if the envelope changes shape.
        client = TenantDisplayClient(ENDPOINT, transport=_Recorder(payload={"data": _RECORD}))
        assert client.get_tenant_display("acme")["name"] == "Acme Broadcasting"


class TestNoFailureModeReachesTheCaller:
    @pytest.mark.parametrize("status", [400, 403, 404, 500, 503])
    def test_an_error_status_yields_none(self, status):
        # 403 in particular is a DEPLOY fault (missing capability or execute-api grant),
        # and it must degrade to the id rather than failing the /me route.
        client = TenantDisplayClient(ENDPOINT, transport=_Recorder(status=status, payload={}))
        assert client.get_tenant_display("acme") is None

    def test_a_transport_exception_yields_none(self):
        client = TenantDisplayClient(
            ENDPOINT, transport=_Recorder(raises=TimeoutError("connect timeout"))
        )
        assert client.get_tenant_display("acme") is None

    def test_an_unconfigured_endpoint_yields_none_without_calling_anything(self):
        transport = _Recorder()
        client = TenantDisplayClient("", transport=transport)

        assert client.get_tenant_display("acme") is None
        assert transport.calls == [], "no endpoint means no call to make"

    def test_a_response_without_a_name_yields_none(self):
        # A record whose name is missing would otherwise be surfaced as a tenant named
        # "" — worse than the id, because it renders as an empty chip.
        client = TenantDisplayClient(ENDPOINT, transport=_Recorder(payload={"tenantId": "acme"}))
        assert client.get_tenant_display("acme") is None

    @pytest.mark.parametrize("tenant_id", ["", "   ", None])
    def test_an_absent_tenant_id_yields_none_without_calling_anything(self, tenant_id):
        transport = _Recorder()
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        assert client.get_tenant_display(tenant_id) is None
        assert transport.calls == []


class TestTheCacheSpansOneContainer:
    def test_a_repeated_lookup_is_served_from_cache(self):
        # GET /me/tenants asks about every tenant the user belongs to on every call.
        transport = _Recorder()
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.get_tenant_display("acme")
        client.get_tenant_display("acme")

        assert len(transport.calls) == 1

    def test_a_negative_result_is_cached_too(self):
        # Otherwise a tenant with no record is re-fetched once per switcher row, on
        # every request — the pathological case this is here to prevent.
        transport = _Recorder(status=404, payload={})
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.get_tenant_display("ghost")
        client.get_tenant_display("ghost")

        assert len(transport.calls) == 1

    def test_an_expired_entry_is_fetched_again(self, monkeypatch):
        # A rename or rebrand must show within minutes, not when the container recycles.
        import infra.tenant_display_client as module

        transport = _Recorder()
        client = TenantDisplayClient(ENDPOINT, transport=transport)
        clock = [1000.0]
        monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])

        client.get_tenant_display("acme")
        clock[0] += module._HIT_TTL_SECONDS - 1
        client.get_tenant_display("acme")
        assert len(transport.calls) == 1
        clock[0] += 2
        client.get_tenant_display("acme")
        assert len(transport.calls) == 2

    def test_a_miss_expires_sooner_than_a_hit(self, monkeypatch):
        import infra.tenant_display_client as module

        transport = _Recorder(status=404, payload={})
        client = TenantDisplayClient(ENDPOINT, transport=transport)
        clock = [1000.0]
        monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])

        client.get_tenant_display("ghost")
        clock[0] += module._MISS_TTL_SECONDS + 1
        client.get_tenant_display("ghost")
        assert len(transport.calls) == 2

    def test_distinct_tenants_are_fetched_separately(self):
        transport = _Recorder()
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.get_tenant_display("acme")
        client.get_tenant_display("globex")

        assert len(transport.calls) == 2

    def test_the_singleton_is_shared_so_the_cache_is_shared(self):
        assert get_tenant_display_client() is get_tenant_display_client()


def _batch_payload(*tenant_ids):
    return {
        "data": {
            "items": [
                {
                    "tenantId": tid,
                    "name": f"Name of {tid}",
                    "isDefault": False,
                    "branding": {"logoUrl": None, "primaryColor": None, "appName": None},
                }
                for tid in tenant_ids
            ]
        }
    }


class TestPrimingCostsOneRoundTrip:
    """The reason the batch route exists. ``GET /me/tenants`` renders a row per
    membership, so a per-id fetch made the switcher cost N signed round trips."""

    def test_priming_many_tenants_issues_exactly_one_request(self):
        transport = _Recorder(payload=_batch_payload("a", "b", "c", "d", "e"))
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime(["a", "b", "c", "d", "e"])

        assert len(transport.calls) == 1, (
            f"priming 5 tenants made {len(transport.calls)} requests; the whole point "
            "of the batch route is that it is one regardless of count"
        )

    def test_it_calls_the_batch_route_with_every_id(self):
        transport = _Recorder(payload=_batch_payload("a", "b"))
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime(["a", "b"])

        url, _, _ = transport.calls[0]
        assert url == f"{ENDPOINT}/tenants/displays?ids=a,b"

    def test_after_priming_every_lookup_is_free(self):
        transport = _Recorder(payload=_batch_payload("a", "b", "c"))
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime(["a", "b", "c"])
        for tid in ("a", "b", "c"):
            assert client.get_tenant_display(tid)["name"] == f"Name of {tid}"

        assert len(transport.calls) == 1, (
            "a primed lookup went back to the network; the loop after prime() must be "
            "served entirely from cache"
        )

    def test_priming_skips_ids_it_already_holds(self):
        transport = _Recorder(payload=_batch_payload("a", "b"))
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime(["a", "b"])
        client.prime(["a", "b"])

        assert len(transport.calls) == 1

    def test_priming_deduplicates(self):
        transport = _Recorder(payload=_batch_payload("a"))
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime(["a", "a", "a"])

        url, _, _ = transport.calls[0]
        assert url.endswith("ids=a"), url

    def test_a_tenant_missing_from_the_batch_is_cached_as_absent(self):
        # The route omits unknown ids. Without caching that as a negative, the switcher
        # would re-ask for a deleted tenant once per row, every request.
        transport = _Recorder(payload=_batch_payload("a"))
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime(["a", "ghost"])
        assert client.get_tenant_display("ghost") is None

        assert len(transport.calls) == 1, "the absent id was re-fetched individually"

    def test_a_failed_batch_does_not_poison_the_cache(self):
        # A transient 500 on the batch must not brand every id a negative for the
        # container's lifetime — that would turn one blip into a lasting wall of UIDs.
        transport = _Recorder(status=500, payload={})
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime(["a", "b"])
        assert len(transport.calls) == 1

        # Falls back to a per-id fetch rather than serving a cached None.
        transport.status = 200
        transport.payload = dict(_RECORD)
        assert client.get_tenant_display("a") is not None

    def test_priming_chunks_above_the_routes_batch_cap(self):
        # The route rejects more than 50 ids; a single oversized request would be a 400
        # and the whole prime would silently do nothing.
        transport = _Recorder(payload={"data": {"items": []}})
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime([f"t{i}" for i in range(120)])

        assert len(transport.calls) == 3, f"expected 3 chunks of <=50, got {len(transport.calls)}"
        for url, _, _ in transport.calls:
            ids = url.split("ids=")[1].split(",")
            assert len(ids) <= 50, f"chunk of {len(ids)} exceeds the route's cap"

    def test_priming_nothing_makes_no_request(self):
        transport = _Recorder()
        client = TenantDisplayClient(ENDPOINT, transport=transport)

        client.prime([])
        client.prime(["", "   "])

        assert transport.calls == []

    def test_priming_never_raises(self):
        client = TenantDisplayClient(
            ENDPOINT, transport=_Recorder(raises=TimeoutError("connect timeout"))
        )
        client.prime(["a", "b"])  # must not raise — priming is an optimisation

    def test_priming_without_an_endpoint_makes_no_request(self):
        transport = _Recorder()
        client = TenantDisplayClient("", transport=transport)

        client.prime(["a"])

        assert transport.calls == []

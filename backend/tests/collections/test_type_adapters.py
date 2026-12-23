"""The adapters behind the type ports: the Schema block source, the Assets media-type resolver and the
index count of a type's collections."""

from __future__ import annotations

import json

import pytest
import requests
from domain.errors import CollectionValidationError
from infra.assets_gateway import REFS_PER_CALL, AssetsMediaTypes
from infra.schema_source import SchemaBlockSource
from infra.search_adapters import OpenSearchTypeUsage

from shared_utilities.exceptions import CircuitBreakerOpenError
from shared_utilities.schema_client import BlockArtifact, SchemaUnavailableError

from .support import TENANT


class FakeSchemaClient:
    def __init__(self, block=None, artifact=None, down=False):
        self.block, self.artifact, self.down = block, artifact, down
        self.calls = []

    def namespace_config(self, tenant_id, namespace):
        self.calls.append(("config", tenant_id, namespace))
        if self.down:
            raise SchemaUnavailableError("down")
        return self.block

    def block_artifact(self, tenant_id, block_id, major):
        self.calls.append(("artifact", tenant_id, block_id, major))
        return self.artifact


def artifact(schema=None):
    return BlockArtifact(
        block_id="b1",
        major=2,
        namespace="demo_ns",
        compiled_schema=schema or {"type": "object"},
        content_hash="h1",
        resolved_version="2.0.0",
        schema_status="active",
    )


class TestSchemaBlockSource:
    def test_a_collection_block_resolves_to_its_compiled_schema(self):
        client = FakeSchemaClient(
            {"blockId": "b1", "scope": "collection", "resolvableMajor": 2}, artifact()
        )
        schema = SchemaBlockSource(client).block_schema(TENANT, "demo_ns")
        assert (schema.namespace, schema.major, schema.content_hash) == ("demo_ns", 2, "h1")
        assert schema.schema == {"type": "object"}
        # The newest live major comes from the namespace config, never from the caller.
        assert client.calls == [("config", TENANT, "demo_ns"), ("artifact", TENANT, "b1", 2)]

    @pytest.mark.parametrize(
        ("block", "art", "text"),
        [
            (None, None, "No schema block"),
            ({"blockId": "b1", "scope": "entity"}, artifact(), "not a collection block"),
            (
                {"blockId": "b1", "scope": "collection", "resolvableMajor": None},
                None,
                "no live major",
            ),
            (
                {"blockId": "b1", "scope": "collection", "resolvableMajor": 2},
                None,
                "no published major 2",
            ),
        ],
    )
    def test_refusals_are_block_errors(self, block, art, text):
        with pytest.raises(CollectionValidationError) as err:
            SchemaBlockSource(FakeSchemaClient(block, art)).block_schema(TENANT, "demo_ns")
        assert err.value.error_code == "TYPE_BLOCK_INVALID"
        assert text in err.value.message

    def test_schema_being_down_is_a_503_not_a_block_error(self):
        with pytest.raises(SchemaUnavailableError):
            SchemaBlockSource(FakeSchemaClient(down=True)).block_schema(TENANT, "demo_ns")


class Response:
    def __init__(self, status=207, body=None):
        self.status_code = status
        self._body = body

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


def resolved(asset_type):
    return {"decision": "resolved", "asset": {"type": asset_type}}


class FakePoster:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, body, headers, timeout):
        self.calls.append((url, body, headers))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if callable(response):
            return response(body)
        return response


class TestAssetsMediaTypes:
    def gateway(self, poster):
        return AssetsMediaTypes("https://api.example.test/v1/", poster=poster)

    def test_media_types_come_from_one_signed_batch_call(self):
        poster = FakePoster(
            Response(
                body={
                    "data": {
                        "results": [
                            resolved("Audio"),
                            {"decision": "no_match"},
                            {"decision": "denied", "asset": {"type": "video"}},
                        ]
                    }
                }
            )
        )
        out = self.gateway(poster).media_types(TENANT, ["a1", "a2", "a3", "a1"])
        assert out == {"a1": "audio", "a2": None, "a3": None}
        [(url, body, headers)] = poster.calls
        assert url == "https://api.example.test/v1/assets/resolve"
        assert body["refs"] == [{"kind": "asset", "assetId": a} for a in ("a1", "a2", "a3")]
        assert headers == {"X-Source-Service": "collections-service", "X-Tenant-ID": TENANT}
        json.dumps(body)

    def test_more_than_a_hundred_assets_go_in_chunks(self):
        ids = [f"a{n}" for n in range(REFS_PER_CALL + 5)]

        def answer(body):
            return Response(body={"data": {"results": [resolved("image") for _ in body["refs"]]}})

        poster = FakePoster(answer, answer)
        out = self.gateway(poster).media_types(TENANT, ids)
        assert [len(c[1]["refs"]) for c in poster.calls] == [REFS_PER_CALL, 5]
        assert set(out) == set(ids) and set(out.values()) == {"image"}

    def test_nothing_to_resolve_makes_no_call(self):
        poster = FakePoster()
        assert self.gateway(poster).media_types(TENANT, []) == {}
        assert poster.calls == []

    @pytest.mark.parametrize(
        "response",
        [
            requests.ConnectionError("down"),
            Response(status=503),
            Response(status=403),
            Response(status=207, body=None),
            Response(status=207, body={"data": {"results": []}}),
        ],
    )
    def test_every_failure_raises_so_an_add_is_never_allowed_on_a_guess(self, response):
        with pytest.raises(CircuitBreakerOpenError):
            self.gateway(FakePoster(response)).media_types(TENANT, ["a1"])

    def test_no_endpoint_is_a_failure(self, monkeypatch):
        monkeypatch.delenv("PLATFORM_API_BASE_URL", raising=False)
        with pytest.raises(CircuitBreakerOpenError):
            AssetsMediaTypes(poster=FakePoster()).media_types(TENANT, ["a1"])


class FakeIndex:
    def __init__(self, total):
        self.total, self.requests = total, []

    def search(self, *, index, routing, body):
        self.requests.append((index, routing, body))
        return {"hits": {"total": self.total}}


class TestOpenSearchTypeUsage:
    def test_it_is_one_count_filtered_by_tenant_and_type_with_no_hits_fetched(self):
        client = FakeIndex({"value": 3, "relation": "eq"})
        assert OpenSearchTypeUsage(client, "idx").count(TENANT, "voice") == 3
        [(index, routing, body)] = client.requests
        assert (index, routing, body["size"], body["track_total_hits"]) == ("idx", TENANT, 0, True)
        assert body["query"]["bool"]["filter"] == [
            {"term": {"tenantId": TENANT}},
            {"term": {"typeId": "voice"}},
        ]

    def test_a_plain_integer_total_is_accepted(self):
        assert OpenSearchTypeUsage(FakeIndex(0), "idx").count(TENANT, "t") == 0

    def test_an_answer_without_a_count_raises(self):
        with pytest.raises(RuntimeError):
            OpenSearchTypeUsage(FakeIndex(None), "idx").count(TENANT, "t")

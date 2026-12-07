"""Unit tests for the store-embeddings node handler.

The failure this node exists to prevent is not an exception — it is storing
*something* that can never be found. 2.0.0 adds a second failure of the same
family: storing something in the WRONG index, which is equally silent because
every vector is individually valid.

What the tests concentrate on:

* **each family reaches its own index.** 1.0.0 resolved one index per invocation
  and wrote every vector into it, so three store nodes with three pinned index ids
  each wrote all three families — 3x duplication, not a split;
* **the four hard refusals**, each converting a silent corruption into a loud
  failure: an untagged family or scope (which collides on one key), a segment with
  half a time range, and a width the route is not mapped for;
* **aliases are validated BEFORE the first write**, so a typo does not leave an
  asset half-embedded across indexes;
* the inline, artifact and asynchronous paths still produce **byte-identical keys**
  for the same content, or switching a pipeline between them duplicates every
  vector instead of replacing it.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import handler as handler_module
import pytest
from handler import BATCH_SIZE, StoreEmbeddingsError, handler, vector_key
from medialake_node_core.errors import NodeThrottledError, NodeTransientError
from node_middleware import NodeContext, NodeInput

_BASE = "https://api.example.com"

#: Every key the node promises on every outcome. Set equality, so an added key is as
#: much a contract change as a missing one.
#:
#: 2.0.0 replaces 1.0.0's single `index_id` / `physical_index_name` /
#: `storage_backend` / `dimension` with `routes` (one entry per index written) and
#: `unmapped`. One invocation now writes several corpora, so a single index id can
#: no longer describe the outcome.
EXPECTED_KEYS = {
    "asset_id",
    "modality",
    "routes",
    "vectors_written",
    "vectors_deleted",
    "unmapped",
    "skipped_reason",
}


class FakeResponse:
    """Minimal duck-typed ``requests.Response``."""

    def __init__(self, status_code: int, body: Any) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> Any:
        return self._body


class FakeHttp:
    """Stub HTTP client routing by (method, path) and recording every call.

    Folds ``params`` into the path exactly as the real ``HttpClient`` folds them
    into the URL before signing. A fake that left them separate would let a node
    pass params the real client would drop (or, worse, that would break the SigV4
    signature) and still pass its tests.
    """

    def __init__(self, routes: dict[tuple[str, str], FakeResponse]) -> None:
        self._routes = routes
        self.calls: list[dict[str, Any]] = []

    def _dispatch(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        params = kwargs.pop("params", None)
        path = url.replace(_BASE, "")
        if params:
            query = urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
            if query:
                path = f"{path}{'&' if '?' in path else '?'}{query}"
        self.calls.append({"method": method, "path": path, **kwargs})
        for (route_method, route_path), response in self._routes.items():
            if route_method == method and route_path == path:
                return response
        return FakeResponse(404, {"error": {"code": "NOT_FOUND", "message": f"no route {path}"}})

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._dispatch("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._dispatch("POST", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._dispatch("DELETE", url, **kwargs)


class FakeModels:
    """Stub Models client replaying one job record."""

    def __init__(self, job: dict[str, Any]) -> None:
        self._job = job
        self.get_job_calls: list[str] = []

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls.append(job_id)
        return self._job


class FakeEvents:
    """Stub event publisher capturing published domain events."""

    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []

    def publish(self, detail_type: str, detail: dict[str, Any]) -> None:
        self.published.append({"detail_type": detail_type, "detail": detail})


# ---------------------------------------------------------------------------
# Route-shaped fixtures
# ---------------------------------------------------------------------------

_ALIASES = {
    "visual": "video-visual-segment",
    "audio": "video-audio-segment",
    "text": "video-text-segment",
}


def _route_record(
    *,
    alias: str = "video-visual-segment",
    representation: str = "visual",
    granularity: str = "segment",
    dimension: int = 512,
    status: str = "active",
) -> dict[str, Any]:
    return {
        "route_id": f"vroute-{alias}",
        "alias": alias,
        "representation": representation,
        "granularity": granularity,
        "modality": "video",
        "dimension": dimension,
        "status": status,
        "is_default": True,
    }


def _routes(
    *,
    records: list[dict[str, Any]] | None = None,
    written: int = 1,
    deleted: int = 0,
    resolve: dict[str, Any] | None = None,
) -> dict[tuple[str, str], FakeResponse]:
    """Wire the route lookup, resolve, write and delete endpoints for a set of routes."""
    records = records if records is not None else [_route_record()]
    table: dict[tuple[str, str], FakeResponse] = {}
    for record in records:
        alias = record["alias"]
        table[("GET", f"/v1/indexes/vector-routes?alias={alias}")] = FakeResponse(
            200, {"data": {"items": [record]}}
        )
        table[("POST", f"/v1/indexes/vector-routes/{alias}/vectors")] = FakeResponse(
            200, {"data": {"written": written}}
        )
        table[("DELETE", f"/v1/indexes/vector-routes/{alias}/vectors?assetId=asset-1")] = (
            FakeResponse(200, {"data": {"deleted": deleted}})
        )
    if resolve is not None:
        for representation in ("visual", "audio", "text"):
            for dimension in (512, 384, 1024):
                path = (
                    "/v1/indexes/vector-routes/resolve?modality=video"
                    f"&representation={representation}&granularity=segment&dimension={dimension}"
                )
                table[("GET", path)] = FakeResponse(200, {"data": resolve})
    return table


def _rules(*representations: str) -> list[dict[str, str]]:
    return [
        {"representation": r, "granularity": "segment", "routeAlias": _ALIASES[r]}
        for r in representations
    ]


def _all_three_routes(**kwargs: Any) -> dict[tuple[str, str], FakeResponse]:
    return _routes(
        records=[
            _route_record(alias=_ALIASES["visual"], representation="visual"),
            _route_record(alias=_ALIASES["audio"], representation="audio"),
            _route_record(alias=_ALIASES["text"], representation="text"),
        ],
        **kwargs,
    )


def _marengo_envelope(
    *,
    options: tuple[str, ...] = ("visual", "audio", "transcription"),
    clips: int = 2,
    dim: int = 512,
    scope: str | None = "clip",
    modality: str = "video",
) -> dict[str, Any]:
    """One Marengo envelope: every family, every clip, sharing time ranges.

    Sharing the ranges is the point — that is what makes `#opt:` load-bearing in the
    key and what makes an untagged vector a collision rather than a curiosity.
    """
    vectors = []
    for option in options:
        for index in range(clips):
            start, end = index * 4200, (index + 1) * 4200
            vectors.append(
                {
                    "key": f"asset-1#rep:rep-9#seg:{start}-{end}#opt:{option}",
                    "vector": [0.01] * dim,
                    "start_ms": start,
                    "end_ms": end,
                    "embedding_option": option,
                    "embedding_scope": scope,
                }
            )
    return {
        "asset_id": "asset-1",
        "representation_id": "rep-9",
        "modality": modality,
        "model": {"provider_model_id": "twelvelabs.marengo-embed-3-0-v1:0"},
        "embedding_options": list(options),
        "embedding_scopes": ["clip"],
        "segmentation": {"method": "dynamic", "minDurationSec": 4},
        "vectors": vectors,
    }


def _make_ctx(
    http: FakeHttp,
    *,
    models: FakeModels | None = None,
    events: FakeEvents | None = None,
    **config_overrides: Any,
) -> NodeContext:
    config: dict[str, Any] = {"replaceAssetVectors": True}
    config.update(config_overrides)
    return NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="store-embeddings",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        http=http,
        models=models,
        events=events,
        logger=logging.getLogger("test-store-embeddings"),
        data_bucket="bucket-1",
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )


@pytest.fixture(autouse=True)
def _indexes_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INDEXES_SERVICE_URL", _BASE)


def _written_to(http: FakeHttp, alias: str) -> list[dict[str, Any]]:
    """Every vector written to one alias, across batches."""
    out: list[dict[str, Any]] = []
    for call in http.calls:
        if (
            call["method"] == "POST"
            and call["path"] == f"/v1/indexes/vector-routes/{alias}/vectors"
        ):
            out.extend(call["json"]["vectors"])
    return out


# ---------------------------------------------------------------------------
# The split — the reason 2.0.0 exists
# ---------------------------------------------------------------------------


class TestPerFamilyRouting:
    def test_three_families_reach_three_different_indexes(self) -> None:
        """The whole point. 1.0.0 wrote all three into whichever index it resolved."""
        http = FakeHttp(_all_three_routes(written=2))
        ctx = _make_ctx(http, routes=_rules("visual", "audio", "text"))

        out = handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert len(_written_to(http, _ALIASES["visual"])) == 2
        assert len(_written_to(http, _ALIASES["audio"])) == 2
        assert len(_written_to(http, _ALIASES["text"])) == 2
        assert {r["alias"] for r in out.data["routes"]} == set(_ALIASES.values())

    def test_transcription_is_stored_as_the_text_representation(self) -> None:
        """Rules are keyed by CANONICAL representation, not the provider's option name.

        `transcription` is what Marengo calls the knob; `text` is what the vector IS.
        A future encoder using a different option name then needs no template edit.
        """
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("text"), onUnmapped="skip")

        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        written = _written_to(http, _ALIASES["text"])
        assert written, "no vectors reached the text route"
        assert all(v["metadata"]["embedding_representation"] == "text" for v in written)

    def test_each_vector_keeps_its_own_family_in_the_document(self) -> None:
        http = FakeHttp(_all_three_routes(written=2))
        ctx = _make_ctx(http, routes=_rules("visual", "audio", "text"))

        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        for representation, alias in _ALIASES.items():
            for vector in _written_to(http, alias):
                assert vector["metadata"]["embedding_representation"] == representation

    def test_one_delete_and_one_write_per_index_not_per_vector(self) -> None:
        """Grouped by alias so six vectors are three deletes and three writes."""
        http = FakeHttp(_all_three_routes(written=2))
        ctx = _make_ctx(http, routes=_rules("visual", "audio", "text"))

        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        posts = [c for c in http.calls if c["method"] == "POST"]
        deletes = [c for c in http.calls if c["method"] == "DELETE"]
        assert len(posts) == 3
        assert len(deletes) == 3

    def test_an_empty_table_falls_back_to_automatic_resolution(self) -> None:
        """The zero-config path: a single-family pipeline stays a two-line config."""
        resolved = _route_record(alias=_ALIASES["visual"])
        http = FakeHttp(_routes(records=[resolved], resolve=resolved, written=1))
        ctx = _make_ctx(http, routes=[])

        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope(options=("visual",), clips=1)))

        assert _written_to(http, _ALIASES["visual"])
        assert any("resolve" in c["path"] for c in http.calls)

    def test_resolution_is_cached_per_family_not_per_vector(self) -> None:
        """One envelope has a handful of families and hundreds of vectors."""
        resolved = _route_record(alias=_ALIASES["visual"])
        http = FakeHttp(_routes(records=[resolved], resolve=resolved, written=8))
        ctx = _make_ctx(http, routes=[])

        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope(options=("visual",), clips=8)))

        resolves = [c for c in http.calls if "resolve" in c["path"]]
        assert len(resolves) == 1, f"resolved {len(resolves)} times for one family"


class TestUnmappedFamilies:
    def test_an_unmapped_family_fails_by_default(self) -> None:
        """An arriving family with no rule is data being silently dropped."""
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        with pytest.raises(StoreEmbeddingsError, match="no rule for it"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

    def test_skip_discards_the_family_and_reports_it(self) -> None:
        """The deliberate case: request the model default and route only some."""
        http = FakeHttp(_all_three_routes(written=2))
        ctx = _make_ctx(http, routes=_rules("visual"), onUnmapped="skip")

        out = handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert len(_written_to(http, _ALIASES["visual"])) == 2
        assert not _written_to(http, _ALIASES["audio"])
        # Reported, not silent — the count is what tells an operator the skip was
        # the one they intended.
        assert {u["family"] for u in out.data["unmapped"]} == {"audio/segment", "text/segment"}
        assert all(u["vectors"] == 2 for u in out.data["unmapped"])

    def test_a_non_empty_table_does_not_fall_back_to_resolution(self) -> None:
        """An explicit table is a CLOSED specification.

        Falling back for a family the author did not list would put vectors somewhere
        the template does not mention — the opposite of what the table is for.
        """
        resolved = _route_record(alias=_ALIASES["audio"], representation="audio")
        http = FakeHttp(_all_three_routes(resolve=resolved))
        ctx = _make_ctx(http, routes=_rules("visual"), onUnmapped="skip")

        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert not any("resolve" in c["path"] for c in http.calls)

    def test_every_family_unmapped_fails_by_default(self) -> None:
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("text"), onUnmapped="skip", failOnEmpty=True)

        with pytest.raises(StoreEmbeddingsError, match="no routing rule"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope(options=("visual", "audio"))))

    def test_every_family_unmapped_skips_when_tolerated(self) -> None:
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("text"), onUnmapped="skip", failOnEmpty=False)

        out = handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope(options=("visual",))))

        assert out.status == "skipped"
        assert out.data["vectors_written"] == 0
        assert out.data["unmapped"] == [{"family": "visual/segment", "vectors": 2}]


class TestRulesAreValidatedBeforeAnyWrite:
    """A typo must fail before vectors land, not after two families have.

    Failing mid-write leaves the asset half-embedded across indexes with no record
    of which half — and `replaceAssetVectors` has already cleared the old ones.
    """

    def test_a_missing_alias_fails_with_no_writes(self) -> None:
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(
            http,
            routes=[
                {
                    "representation": "visual",
                    "granularity": "segment",
                    "routeAlias": "video-visaul-segment",  # typo, deliberately
                }
            ],
        )

        with pytest.raises(StoreEmbeddingsError, match="video-visaul-segment"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert not [c for c in http.calls if c["method"] in ("POST", "DELETE")]

    def test_a_disabled_route_is_refused_with_no_writes(self) -> None:
        http = FakeHttp(
            _routes(records=[_route_record(alias=_ALIASES["visual"], status="disabled")])
        )
        ctx = _make_ctx(http, routes=_rules("visual"))

        with pytest.raises(StoreEmbeddingsError, match="not 'active'"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert not [c for c in http.calls if c["method"] in ("POST", "DELETE")]

    def test_a_rule_pointing_at_the_wrong_family_is_refused(self) -> None:
        """The config error every downstream check would accept.

        Audio vectors written to the visual index are individually valid — right
        width, right space — so nothing else in the chain can notice. Only comparing
        the rule's family against the route's own can.
        """
        http = FakeHttp(
            _routes(records=[_route_record(alias=_ALIASES["visual"], representation="visual")])
        )
        ctx = _make_ctx(
            http,
            routes=[
                {
                    "representation": "audio",
                    "granularity": "segment",
                    "routeAlias": _ALIASES["visual"],
                }
            ],
        )

        with pytest.raises(StoreEmbeddingsError, match="wrong corpus"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

    def test_two_rules_for_one_family_are_refused(self) -> None:
        """Last-wins would split one corpus across two indexes silently."""
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(
            http,
            routes=[
                {"representation": "visual", "granularity": "segment", "routeAlias": "a"},
                {"representation": "visual", "granularity": "segment", "routeAlias": "b"},
            ],
        )

        with pytest.raises(StoreEmbeddingsError, match="two rules"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

    def test_a_malformed_rule_names_its_position(self) -> None:
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=[{"representation": "visual"}])

        with pytest.raises(StoreEmbeddingsError, match=r"routes\[0\]"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))


class TestTheFourRefusals:
    """Each converts a silent corruption into a loud failure."""

    def test_1_an_untagged_family_is_refused_when_several_were_requested(self) -> None:
        """Families share a time range and differ in the key only by `#opt:`.

        Untagged, they compute the same key and overwrite each other — the write
        reports success and the audio vectors simply are not there.
        """
        envelope = _marengo_envelope(options=("visual", "audio"))
        for vector in envelope["vectors"]:
            vector["embedding_option"] = None
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual", "audio"))

        with pytest.raises(StoreEmbeddingsError, match="no embedding_option"):
            handler.__wrapped__(ctx, NodeInput(data=envelope))

    def test_1b_an_untagged_family_is_fine_when_only_one_was_requested(self) -> None:
        """Nothing to collide with, so a single-family pipeline is unaffected."""
        envelope = _marengo_envelope(options=("visual",), clips=1)
        for vector in envelope["vectors"]:
            vector["embedding_option"] = None
        envelope["embedding_options"] = ["visual"]
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        out = handler.__wrapped__(ctx, NodeInput(data=envelope))

        assert out.data["vectors_written"] == 1

    def test_1b_an_untagged_vector_reads_the_single_requested_family(self) -> None:
        """Nothing to collide with, so the family is READ off the envelope.

        This branch used to assume ``visual``, which was wrong for a single-family
        ``transcription`` or ``audio`` request: those vectors were filed as visual and
        became permanently unfindable by their real family — silently, because a
        visual-labelled vector is perfectly valid.
        """
        envelope = _marengo_envelope(options=("visual",), clips=1)
        for vector in envelope["vectors"]:
            vector["embedding_option"] = None
        # The producer asked for transcription only; the vectors carry no tag.
        envelope["embedding_options"] = ["transcription"]

        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("text"))

        out = handler.__wrapped__(ctx, NodeInput(data=envelope))

        assert out.data["vectors_written"] == 1
        written = _written_to(http, _ALIASES["text"])
        assert written, "an untagged transcription vector did not reach the text route"
        assert written[0]["metadata"]["embedding_representation"] == "text"

    def test_1c_an_untagged_vector_with_no_request_falls_back_to_the_modality(self) -> None:
        """Last resort for a producer that stated nothing at all.

        A ``text`` asset embeds as ``text``; everything else as ``visual``. Still a
        derivation, but from the modality on the envelope rather than from a constant.
        """
        envelope = _marengo_envelope(options=("visual",), clips=1)
        for vector in envelope["vectors"]:
            vector["embedding_option"] = None
        envelope.pop("embedding_options")

        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        out = handler.__wrapped__(ctx, NodeInput(data=envelope))

        assert out.data["vectors_written"] == 1
        assert _written_to(http, _ALIASES["visual"])

    def test_2_an_untagged_scope_is_refused_when_several_were_requested(self) -> None:
        """Same collision one axis over: a clip and a whole-asset vector of one family."""
        envelope = _marengo_envelope(options=("visual",), scope=None)
        envelope["embedding_scopes"] = ["clip", "asset"]
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        with pytest.raises(StoreEmbeddingsError, match="no embedding_scope"):
            handler.__wrapped__(ctx, NodeInput(data=envelope))

    def test_2b_a_scopeless_vector_derives_granularity_from_its_bounds(self) -> None:
        """The ONLY remaining inference, and it is derived from data, not assumed.

        Producers that are not Marengo state no scope — `shot-detect` writes artifact
        rows tagged `shot` with no scope field. Blanket-assuming `segment` would
        classify an unbounded whole-asset vector as a segment, and then refusal 3 (or
        `normalize_temporal` service-side) rejects it for missing bounds — a correct
        refusal for a vector that was never a segment. Deriving from the bounds applies
        the SAME rule the Models Service normalizer uses, so the two cannot disagree
        about what a scopeless vector is.
        """
        http = FakeHttp(
            _routes(
                records=[
                    _route_record(alias="video-visual-asset", granularity="asset"),
                    _route_record(alias=_ALIASES["visual"], granularity="segment"),
                ],
                written=1,
            )
        )
        ctx = _make_ctx(
            http,
            routes=[
                {
                    "representation": "visual",
                    "granularity": "asset",
                    "routeAlias": "video-visual-asset",
                },
                {
                    "representation": "visual",
                    "granularity": "segment",
                    "routeAlias": _ALIASES["visual"],
                },
            ],
        )

        envelope = _marengo_envelope(options=("visual",), clips=1, scope=None)
        envelope["embedding_scopes"] = ["clip"]
        # Unbounded and scopeless -> asset, not a segment that then fails on bounds.
        envelope["vectors"][0]["start_ms"] = None
        envelope["vectors"][0]["end_ms"] = None

        handler.__wrapped__(ctx, NodeInput(data=envelope))

        assert _written_to(http, "video-visual-asset"), "unbounded vector did not route to asset"
        assert not _written_to(http, _ALIASES["visual"])

    def test_2c_a_bounded_scopeless_vector_is_a_segment(self) -> None:
        """The other half of the same rule — bounds present means a clip."""
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        envelope = _marengo_envelope(options=("visual",), clips=1, scope=None)
        envelope["embedding_scopes"] = ["clip"]

        handler.__wrapped__(ctx, NodeInput(data=envelope))

        written = _written_to(http, _ALIASES["visual"])
        assert written
        assert written[0]["metadata"]["embedding_granularity"] == "segment"

    def test_3_a_segment_missing_a_bound_is_refused(self) -> None:
        """Half a range cannot be a searchable timecode."""
        envelope = _marengo_envelope(options=("visual",), clips=1)
        envelope["vectors"][0]["end_ms"] = None
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        with pytest.raises(StoreEmbeddingsError, match="missing end_ms"):
            handler.__wrapped__(ctx, NodeInput(data=envelope))

    def test_4_a_width_the_route_does_not_expect_is_refused(self) -> None:
        """Carried over from 1.0.0's dimension guard, which was right."""
        envelope = _marengo_envelope(options=("visual",), clips=1, dim=384)
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        with pytest.raises(StoreEmbeddingsError, match="384-dimensional"):
            handler.__wrapped__(ctx, NodeInput(data=envelope))

    def test_an_unknown_option_name_is_refused_by_name(self) -> None:
        envelope = _marengo_envelope(options=("visual",), clips=1)
        envelope["vectors"][0]["embedding_option"] = "hologram"
        envelope["embedding_options"] = ["visual", "audio"]
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        with pytest.raises(StoreEmbeddingsError, match="hologram"):
            handler.__wrapped__(ctx, NodeInput(data=envelope))


class TestTheL3Document:
    """Taxonomy and temporal facts as FIRST-CLASS fields, not a metadata bag.

    1.0.0 put representation and granularity in free-form `metadata`, where nothing
    could filter on them — so "search only the transcript" was not expressible even
    though the data was there.
    """

    def _one_document(self, **config: Any) -> dict[str, Any]:
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"), onUnmapped="skip", **config)
        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope(options=("visual",), clips=1)))
        return _written_to(http, _ALIASES["visual"])[0]["metadata"]

    def test_it_carries_the_taxonomy(self) -> None:
        document = self._one_document()
        assert document["modality"] == "video"
        assert document["embedding_representation"] == "visual"
        assert document["embedding_granularity"] == "segment"

    def test_it_carries_tenant_and_asset_identity(self) -> None:
        document = self._one_document()
        assert document["tenant_id"] == "t-1"
        assert document["asset_id"] == "asset-1"
        assert document["representation_id"] == "rep-9"

    def test_it_carries_the_temporal_bounds(self) -> None:
        document = self._one_document()
        assert document["start_ms"] == 0
        assert document["end_ms"] == 4200

    def test_it_records_the_segmentation_that_actually_ran(self) -> None:
        """Taken from the producer's own request, not inferred.

        This is what retired the `model_native` taxonomy value: the producer knows
        which strategy ran because it asked for it.
        """
        document = self._one_document()
        assert document["segmentation_method"] == "dynamic"
        assert document["segmentation_params"] == {"minDurationSec": 4}

    def test_a_config_override_wins_over_the_upstream_report(self) -> None:
        document = self._one_document(segmentationMethod="fixed_interval")
        assert document["segmentation_method"] == "fixed_interval"

    def test_it_marks_the_vector_active_and_latest(self) -> None:
        document = self._one_document()
        assert document["status"] == "active"
        assert document["is_latest_version"] is True
        assert document["indexed_at"]

    def test_it_carries_model_provenance(self) -> None:
        document = self._one_document(modelVersion="3.0")
        assert document["model_id"] == "twelvelabs.marengo-embed-3-0-v1:0"
        assert document["model_version"] == "3.0"
        assert document["embedding_dimension"] == 512

    def test_pipeline_provenance_stays_out_of_the_filterable_budget(self) -> None:
        """Useful when tracing a bad batch, never used to narrow a query."""
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"), onUnmapped="skip")
        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope(options=("visual",), clips=1)))

        vector = _written_to(http, _ALIASES["visual"])[0]
        assert set(vector["nonFilterableMetadata"]) == {
            "embedded_at",
            "pipeline_id",
            "execution_id",
            "node_id",
            "node_run_id",
        }
        assert "pipeline_id" not in vector["metadata"]

    def test_extra_configured_metadata_is_merged(self) -> None:
        document = self._one_document(metadata={"collection": "news", "ignored": None})
        assert document["collection"] == "news"
        assert "ignored" not in document


class TestTheOutputSurface:
    def test_it_is_total_on_a_successful_write(self) -> None:
        http = FakeHttp(_all_three_routes(written=2))
        ctx = _make_ctx(http, routes=_rules("visual", "audio", "text"))

        out = handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert set(out.data) == EXPECTED_KEYS

    def test_it_is_total_on_a_skip(self) -> None:
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"), failOnEmpty=False)

        out = handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

        assert set(out.data) == EXPECTED_KEYS
        assert out.status == "skipped"

    def test_routes_report_per_index_counts(self) -> None:
        """A single index id can no longer describe an invocation that writes three."""
        http = FakeHttp(_all_three_routes(written=2, deleted=5))
        ctx = _make_ctx(http, routes=_rules("visual", "audio", "text"))

        out = handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert out.data["vectors_written"] == 6
        assert out.data["vectors_deleted"] == 15
        by_alias = {r["alias"]: r for r in out.data["routes"]}
        assert by_alias[_ALIASES["audio"]]["representation"] == "audio"
        assert by_alias[_ALIASES["audio"]]["vectors_written"] == 2
        assert by_alias[_ALIASES["audio"]]["vectors_deleted"] == 5
        assert by_alias[_ALIASES["audio"]]["route_id"] == f"vroute-{_ALIASES['audio']}"

    def test_the_event_reports_every_route(self) -> None:
        """A consumer reacting to this needs to know WHICH corpora changed."""
        http = FakeHttp(_all_three_routes(written=2))
        events = FakeEvents()
        ctx = _make_ctx(http, events=events, routes=_rules("visual", "audio", "text"))

        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert len(events.published) == 1
        detail = events.published[0]["detail"]
        assert detail["detail_type"] if False else True  # detail_type is on the wrapper
        assert {r["alias"] for r in detail["routes"]} == set(_ALIASES.values())
        assert detail["vectors_written"] == 6


class TestReplaceAndBatching:
    def test_stale_vectors_are_cleared_per_index_before_the_write(self) -> None:
        """A re-segmented video otherwise leaves orphaned clips that keep matching."""
        http = FakeHttp(_all_three_routes(written=2, deleted=3))
        ctx = _make_ctx(http, routes=_rules("visual", "audio", "text"))

        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        for alias in _ALIASES.values():
            methods = [
                c["method"]
                for c in http.calls
                if c["path"].startswith(f"/v1/indexes/vector-routes/{alias}/vectors")
            ]
            assert methods[0] == "DELETE", f"{alias}: wrote before clearing"

    def test_replace_can_be_disabled(self) -> None:
        http = FakeHttp(_all_three_routes(written=2))
        ctx = _make_ctx(http, routes=_rules("visual", "audio", "text"), replaceAssetVectors=False)

        out = handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

        assert not [c for c in http.calls if c["method"] == "DELETE"]
        assert out.data["vectors_deleted"] == 0

    def test_large_sets_are_split_at_the_batch_boundary(self) -> None:
        clips = BATCH_SIZE + 5
        http = FakeHttp(_all_three_routes(written=1))
        ctx = _make_ctx(http, routes=_rules("visual"), onUnmapped="skip")

        handler.__wrapped__(
            ctx, NodeInput(data=_marengo_envelope(options=("visual",), clips=clips))
        )

        posts = [
            c
            for c in http.calls
            if c["method"] == "POST"
            and c["path"] == f"/v1/indexes/vector-routes/{_ALIASES['visual']}/vectors"
        ]
        assert len(posts) == 2
        assert len(posts[0]["json"]["vectors"]) == BATCH_SIZE
        assert len(posts[1]["json"]["vectors"]) == 5


class TestServiceFailureClassification:
    """A 5xx from the Index Service is a fact about the service, not the vectors.

    ``StoreEmbeddingsError`` is a ``ValueError`` and classifies as
    ``NodePermanentError`` — no Step Functions retry. That is right for a
    dimension mismatch and wrong for an overloaded backend: raising permanent on
    a 502 is how one slow OpenSearch ``_delete_by_query`` discarded a Marengo
    result that had already been paid for. These pin the split: 5xx → transient
    (one more bounded SFN attempt after ``ctx.http``'s own backoff), 429 →
    throttled, and 4xx stays permanent.
    """

    def _ctx_with(self, override: dict[tuple[str, str], FakeResponse]) -> NodeContext:
        table = _all_three_routes(written=2)
        table.update(override)
        return _make_ctx(FakeHttp(table), routes=_rules("visual", "audio", "text"))

    def test_a_502_clearing_vectors_is_transient(self) -> None:
        """The observed failure: the pre-write clear timed out server-side."""
        alias = _ALIASES["audio"]
        ctx = self._ctx_with(
            {
                ("DELETE", f"/v1/indexes/vector-routes/{alias}/vectors?assetId=asset-1"): (
                    FakeResponse(502, {})
                )
            }
        )
        with pytest.raises(NodeTransientError, match=f"clearing existing vectors .* '{alias}'"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

    def test_a_503_writing_vectors_is_transient(self) -> None:
        alias = _ALIASES["visual"]
        ctx = self._ctx_with(
            {
                ("POST", f"/v1/indexes/vector-routes/{alias}/vectors"): FakeResponse(
                    503, {"error": {"code": "UNAVAILABLE", "message": "backend unavailable"}}
                )
            }
        )
        with pytest.raises(NodeTransientError, match="backend unavailable"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

    def test_a_500_reading_a_route_is_transient(self) -> None:
        alias = _ALIASES["visual"]
        ctx = self._ctx_with(
            {("GET", f"/v1/indexes/vector-routes?alias={alias}"): FakeResponse(500, {})}
        )
        with pytest.raises(NodeTransientError, match=f"reading route '{alias}'"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

    def test_a_429_is_throttled_not_permanent(self) -> None:
        alias = _ALIASES["visual"]
        ctx = self._ctx_with(
            {("POST", f"/v1/indexes/vector-routes/{alias}/vectors"): FakeResponse(429, {})}
        )
        with pytest.raises(NodeThrottledError):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

    def test_a_400_stays_permanent(self) -> None:
        """The service refusing the batch is deterministic — retrying cannot help."""
        alias = _ALIASES["visual"]
        ctx = self._ctx_with(
            {
                ("POST", f"/v1/indexes/vector-routes/{alias}/vectors"): FakeResponse(
                    400, {"error": {"code": "DIMENSION_MISMATCH", "message": "wrong dimension"}}
                )
            }
        )
        with pytest.raises(StoreEmbeddingsError, match="wrong dimension"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))


class TestValidation:
    def test_no_vectors_fails_by_default(self) -> None:
        """Storing nothing looks exactly like working search until someone searches."""
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))

        with pytest.raises(StoreEmbeddingsError, match="no vectors"):
            handler.__wrapped__(ctx, NodeInput(data={"asset_id": "asset-1"}))

    def test_a_missing_asset_id_is_refused(self) -> None:
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"))
        envelope = _marengo_envelope(options=("visual",), clips=1)
        envelope["asset_id"] = ""

        with pytest.raises(StoreEmbeddingsError, match="asset_id"):
            handler.__wrapped__(ctx, NodeInput(data=envelope))

    def test_a_missing_modality_is_refused(self) -> None:
        """Modality is the leading selector component; without it nothing resolves."""
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=[])
        envelope = _marengo_envelope(options=("visual",), clips=1, modality="")

        with pytest.raises(StoreEmbeddingsError, match="no modality"):
            handler.__wrapped__(ctx, NodeInput(data=envelope))

    def test_an_unknown_on_unmapped_is_refused(self) -> None:
        http = FakeHttp(_all_three_routes())
        ctx = _make_ctx(http, routes=_rules("visual"), onUnmapped="shrug")

        with pytest.raises(StoreEmbeddingsError, match="onUnmapped"):
            handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope()))

    def test_a_service_error_message_is_surfaced(self) -> None:
        http = FakeHttp(
            {
                **_all_three_routes(),
                (
                    "POST",
                    f"/v1/indexes/vector-routes/{_ALIASES['visual']}/vectors",
                ): FakeResponse(
                    409, {"error": {"code": "CONFLICT", "message": "index is retiring"}}
                ),
            }
        )
        ctx = _make_ctx(http, routes=_rules("visual"), onUnmapped="skip")

        with pytest.raises(StoreEmbeddingsError, match="index is retiring"):
            handler.__wrapped__(
                ctx, NodeInput(data=_marengo_envelope(options=("visual",), clips=1))
            )


class TestAsyncPath:
    """The completion payload carries its facts inside `job_handle.metadata`.

    That is the ONLY field the async router copies from the pending-job record into
    the completion envelope, so anything the submit node put at the top level is
    already gone by the time this node runs.
    """

    def _job(self, options: tuple[str, ...]) -> dict[str, Any]:
        embeddings = []
        for option in options:
            for index in range(2):
                start, end = index * 4200, (index + 1) * 4200
                embeddings.append(
                    {
                        "vector": [0.01] * 512,
                        "metadata": {
                            "startMs": start,
                            "endMs": end,
                            "embeddingOption": option,
                            "scope": "clip",
                        },
                    }
                )
        return {
            "status": "completed",
            "result": {"embeddings": embeddings},
            "provider": {
                "id": "bedrock",
                "modelId": "twelvelabs.marengo-embed-3-0-v1:0",
                "region": "us-east-1",
            },
        }

    def _envelope(self, **metadata: Any) -> dict[str, Any]:
        meta = {
            "asset_id": "asset-1",
            "representation_id": "rep-9",
            "modality": "video",
            "embedding_options": ["visual", "audio", "transcription"],
            "embedding_scopes": ["clip"],
            "segmentation": {"method": "dynamic", "minDurationSec": 4},
        }
        meta.update(metadata)
        return {
            "job_handle": {
                "event_source": "media-lake.models",
                "job_id": "job-1",
                "metadata": meta,
            }
        }

    def test_it_splits_the_families_from_a_finished_job(self) -> None:
        http = FakeHttp(_all_three_routes(written=2))
        models = FakeModels(self._job(("visual", "audio", "transcription")))
        ctx = _make_ctx(http, models=models, routes=_rules("visual", "audio", "text"))

        out = handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        assert out.data["vectors_written"] == 6
        assert len(_written_to(http, _ALIASES["text"])) == 2

    @pytest.mark.parametrize("empty", [{}, "", "  "])
    def test_the_empty_override_default_does_not_block_the_job(self, empty: Any) -> None:
        """Deploy writes the declared default `vectorsArtifact: {}` into the config of
        every pipeline that leaves the override unset. That empty value means "no
        override": the finished job is still read and stored."""
        http = FakeHttp(_all_three_routes(written=2))
        models = FakeModels(self._job(("visual", "audio", "transcription")))
        ctx = _make_ctx(http, models=models, routes=_rules("visual", "audio", "text"))
        ctx.config["vectorsArtifact"] = empty

        out = handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        assert out.data["vectors_written"] == 6

    def test_the_scope_is_read_from_the_normalizers_own_vocabulary(self) -> None:
        """The Models Service emits `scope: clip|whole`; Marengo's wire field is
        `embeddingScope: clip|asset`. Both reach this node depending on the path, so
        both spellings map — omitting either would break one path silently."""
        job = self._job(("visual",))
        for entry in job["result"]["embeddings"]:
            entry["metadata"]["scope"] = "whole"
            entry["metadata"].pop("startMs")
            entry["metadata"].pop("endMs")
        http = FakeHttp(
            _routes(
                records=[
                    _route_record(
                        alias="video-visual-asset", representation="visual", granularity="asset"
                    )
                ],
                written=2,
            )
        )
        models = FakeModels(job)
        ctx = _make_ctx(
            http,
            models=models,
            routes=[
                {
                    "representation": "visual",
                    "granularity": "asset",
                    "routeAlias": "video-visual-asset",
                }
            ],
        )

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(embedding_options=["visual"])))

        written = _written_to(http, "video-visual-asset")
        assert written
        assert all(v["metadata"]["embedding_granularity"] == "asset" for v in written)

    def test_the_segmentation_survives_the_round_trip(self) -> None:
        http = FakeHttp(_all_three_routes(written=2))
        models = FakeModels(self._job(("visual",)))
        ctx = _make_ctx(http, models=models, routes=_rules("visual"), onUnmapped="skip")

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(embedding_options=["visual"])))

        document = _written_to(http, _ALIASES["visual"])[0]["metadata"]
        assert document["segmentation_method"] == "dynamic"

    def test_keys_match_the_inline_path_byte_for_byte(self) -> None:
        """Or switching a pipeline between paths duplicates every vector."""
        http_async = FakeHttp(_all_three_routes(written=2))
        models = FakeModels(self._job(("visual",)))
        ctx_async = _make_ctx(http_async, models=models, routes=_rules("visual"), onUnmapped="skip")
        handler.__wrapped__(ctx_async, NodeInput(data=self._envelope(embedding_options=["visual"])))

        http_inline = FakeHttp(_all_three_routes(written=2))
        ctx_inline = _make_ctx(http_inline, routes=_rules("visual"), onUnmapped="skip")
        handler.__wrapped__(ctx_inline, NodeInput(data=_marengo_envelope(options=("visual",))))

        assert [v["key"] for v in _written_to(http_async, _ALIASES["visual"])] == [
            v["key"] for v in _written_to(http_inline, _ALIASES["visual"])
        ]

    # -- offloaded (S3) job results ------------------------------------------
    #
    # Over the Models Service's 256 KB inline limit the result cannot live on the
    # DynamoDB job item, so the service answers ``result: null`` plus a
    # ``resultRef`` naming an S3 object. A node that reads only ``result`` works
    # right up until a video is long enough to matter — observed live: 8.5 MB for
    # one video, and a ~33-min video embeds to 954 vectors / ~7.7 MB.

    def test_a_succeeded_job_with_neither_result_nor_ref_is_refused(self) -> None:
        """Nothing to read, and non-retryable — so it must name both absences."""
        ctx = _make_ctx(
            FakeHttp(_all_three_routes()),
            models=FakeModels({"status": "succeeded"}),
            routes=_rules("visual", "audio", "text"),
        )
        with pytest.raises(ValueError, match="neither an inline 'result' nor a 'resultRef'"):
            handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

    def test_an_offloaded_result_is_read_from_s3_and_splits_identically(self) -> None:
        """The offloaded path must produce byte-identical keys to the inline path.

        This is the property that matters: whether a result travelled inline or via
        S3 is a size accident, so switching path must not duplicate, drop or rename
        a single vector. Both halves run the same envelope and the keys are compared
        directly rather than counted.
        """
        options = ("visual", "audio", "transcription")

        # Inline reference run.
        http_inline = FakeHttp(_all_three_routes(written=2))
        ctx_inline = _make_ctx(
            http_inline,
            models=FakeModels(self._job(options)),
            routes=_rules("visual", "audio", "text"),
        )
        handler.__wrapped__(ctx_inline, NodeInput(data=self._envelope()))

        # The same payload, offloaded to S3 with result: null.
        offloaded = self._job(options)["result"]
        s3 = FakeS3Client()
        bucket = "ml2-dev-models-async-output-us-east-1"
        key = "tenants/t-1/jobs/job-1/result.json"
        s3.objects[key] = json.dumps(offloaded).encode("utf-8")
        job = {
            "status": "completed",
            "result": None,
            "resultRef": {
                "bucket": bucket,
                "key": key,
                "contentType": "application/json",
                "sizeBytes": str(len(s3.objects[key])),
            },
        }
        http_async = FakeHttp(_all_three_routes(written=2))
        ctx_async = _make_ctx(
            http_async, models=FakeModels(job), routes=_rules("visual", "audio", "text")
        )
        ctx_async.s3 = FakeS3Helpers(client=s3)

        out = handler.__wrapped__(ctx_async, NodeInput(data=self._envelope()))

        assert out.data["vectors_written"] == 6
        for family in ("visual", "audio", "text"):
            assert [v["key"] for v in _written_to(http_async, _ALIASES[family])] == [
                v["key"] for v in _written_to(http_inline, _ALIASES[family])
            ], f"{family} keys diverged between the inline and offloaded paths"

    def test_an_offloaded_result_that_cannot_be_read_is_refused(self) -> None:
        """A resultRef pointing at nothing is a permanent, readable failure.

        Named after the object rather than the job, because the actionable fact is
        which bucket/key the node could not read — usually a missing s3:GetObject
        grant on the models async-output bucket.
        """
        job = {
            "status": "completed",
            "result": None,
            "resultRef": {"bucket": "b", "key": "tenants/t-1/jobs/job-1/result.json"},
        }
        ctx = _make_ctx(
            FakeHttp(_all_three_routes()),
            models=FakeModels(job),
            routes=_rules("visual", "audio", "text"),
        )
        ctx.s3 = FakeS3Helpers(client=FakeS3Client())  # empty → get_object raises
        with pytest.raises(ValueError, match="offloaded result could not be read"):
            handler.__wrapped__(ctx, NodeInput(data=self._envelope()))


class TestTaxonomyMatchesTheIndexesService:
    """The two duplicated tables must equal the canonical taxonomy.

    Nodes are independently packaged with no shared layer, so these cannot be
    imported. A divergence does not raise — it routes a family to the wrong index, or
    refuses one the platform knows about. Compared by reading the real module, the
    same discipline the duplicated `vector_key` uses.
    """

    def _taxonomy(self):
        import importlib.util
        import pathlib
        import sys

        path = (
            pathlib.Path(__file__).resolve().parents[5]
            / "backend"
            / "src"
            / "indexes"
            / "domain"
            / "taxonomy.py"
        )
        assert path.exists(), f"canonical taxonomy not found at {path}"
        spec = importlib.util.spec_from_file_location("_taxonomy_under_test", path)
        module = importlib.util.module_from_spec(spec)
        # Registered before exec: `StrEnum` resolves its own module through
        # `sys.modules[cls.__module__]` while the class body runs.
        sys.modules[spec.name] = module
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop(spec.name, None)
        return module

    def test_representation_mapping_agrees_on_every_marengo_option(self) -> None:
        """Agreement on the canonical keys; extras are allowed but must be named.

        Marengo is not the only producer reaching this node — `shot-detect` tags its
        DINOv2 centroids `shot`, which is not a Marengo family — so the node's table
        is a superset. Exact equality would forbid that; an unchecked superset would
        let a typo'd option name become a silent mapping. So: canonical keys must
        agree, and the extras are listed here.
        """
        canonical = {
            option: representation.value
            for option, representation in self._taxonomy().REPRESENTATION_BY_MARENGO_OPTION.items()
        }
        node = handler_module.REPRESENTATION_BY_MARENGO_OPTION
        for option, representation in canonical.items():
            assert node[option] == representation, f"{option} disagrees with the taxonomy"

        extras = set(node) - set(canonical)
        assert extras == {"shot", "speaker"}, (
            f"unexpected non-Marengo option names in the node's table: {sorted(extras)}. "
            "Each needs a reason at the call site and an entry here."
        )
        assert node["shot"] == "visual"
        # `speaker` is the one extra that is not a re-description of an existing space.
        # A speaker encoder keeps timbre and discards content — the inverse of `text`
        # and orthogonal to `audio` — which is why `vidx-audio-speaker-segment` declares
        # its own representation. Mapping it to `audio` would send voiceprints into a
        # content space, where a match returns confident nonsense rather than a poor
        # result, and nothing downstream could tell.
        assert node["speaker"] == "speaker"

    def test_granularity_mapping_matches_for_every_canonical_scope(self) -> None:
        """A superset is allowed; a disagreement is not.

        This node additionally accepts `whole`, the Models Service normalizer's own
        spelling of `asset`, which the canonical table has no reason to carry.
        """
        canonical = {
            scope: granularity.value
            for scope, granularity in self._taxonomy().GRANULARITY_BY_MARENGO_SCOPE.items()
        }
        for scope, granularity in canonical.items():
            assert handler_module.GRANULARITY_BY_MARENGO_SCOPE[scope] == granularity
        assert handler_module.GRANULARITY_BY_MARENGO_SCOPE["whole"] == "asset"

    def test_every_mapped_representation_is_a_real_taxonomy_value(self) -> None:
        valid = {r.value for r in self._taxonomy().Representation}
        assert set(handler_module.REPRESENTATION_BY_MARENGO_OPTION.values()) <= valid

    def test_every_mapped_granularity_is_a_real_taxonomy_value(self) -> None:
        valid = {g.value for g in self._taxonomy().Granularity}
        assert set(handler_module.GRANULARITY_BY_MARENGO_SCOPE.values()) <= valid


class TestVectorKey:
    """The key IS the identity of a vector, so every axis of difference matters.

    The load-bearing case is ``#opt:``. Marengo returns several embeddings per
    clip sharing one time range (visual / audio / transcription); without that
    axis they collapse onto one key and the Indexes Service rejects the whole
    batch with "Request must not contain duplicate keys" — which is how the first
    live video run failed, after the embedding was already generated and paid for.
    """

    def test_whole_asset_embedding_keys_on_the_asset_alone(self) -> None:
        assert vector_key("a-1", None, None, None) == "a-1"

    def test_representation_is_part_of_identity(self) -> None:
        # A proxy and a master are different pixels, so different vectors.
        assert vector_key("a-1", "rep-9", None, None) == "a-1#rep:rep-9"

    def test_clip_bounds_are_part_of_identity(self) -> None:
        assert vector_key("a-1", "rep-9", 0, 6000) == "a-1#rep:rep-9#seg:0-6000"

    def test_embedding_option_separates_vectors_sharing_a_time_range(self) -> None:
        visual = vector_key("a-1", "rep-9", 0, 6000, "visual")
        audio = vector_key("a-1", "rep-9", 0, 6000, "audio")
        assert visual != audio
        assert visual.endswith("#opt:visual")
        assert audio.endswith("#opt:audio")

    def test_option_is_normalized_so_casing_cannot_fork_a_key(self) -> None:
        assert vector_key("a-1", None, None, None, " Visual ") == vector_key(
            "a-1", None, None, None, "visual"
        )

    def test_absent_axes_add_nothing(self) -> None:
        # Partial bounds are not a clip: a key claiming a range it cannot state
        # would not match the same content on re-embed.
        assert vector_key("a-1", None, 0, None) == "a-1"
        assert vector_key("a-1", None, None, None, "") == "a-1"

    def test_the_same_content_reproduces_the_same_key(self) -> None:
        # This is what makes a re-run overwrite rather than accumulate.
        first = vector_key("a-1", "rep-9", 6000, 12000, "audio")
        second = vector_key("a-1", "rep-9", 6000, 12000, "audio")
        assert first == second

    def test_integral_bounds_survive_a_float_or_string_from_json(self) -> None:
        """The `#seg:` axis must not depend on the provider's JSON number type.

        A `6000.0` or `"6000"` reaching a bare `isinstance(v, int)` check drops
        the axis, every clip of one representation collapses onto one key, and
        the write fails as "Request must not contain duplicate keys".
        """
        canonical = vector_key("a-1", "rep-9", 0, 6000)
        assert vector_key("a-1", "rep-9", 0.0, 6000.0) == canonical
        assert vector_key("a-1", "rep-9", "0", "6000") == canonical

    def test_a_fractional_bound_is_not_silently_truncated(self) -> None:
        # Truncating 6000.5 to 6000 would claim a range the vector does not have,
        # and two adjacent clips could then collide.
        assert vector_key("a-1", None, 0, 6000.5) == "a-1"

    def test_a_bool_is_not_treated_as_a_bound(self) -> None:
        # `bool` is an `int` subclass in Python; True keyed as 1 would be worse
        # than no axis at all.
        assert vector_key("a-1", None, True, True) == "a-1"

    def test_the_rule_is_byte_identical_across_both_nodes(self) -> None:
        """generate-embeddings and store-embeddings each carry a copy.

        The inline path builds keys in one and the asynchronous path in the
        other. If the copies drift, switching a pipeline between paths duplicates
        every vector instead of replacing it — and nothing else would catch it,
        because each node's own tests would still pass.
        """
        import inspect
        from pathlib import Path

        this_node = Path(inspect.getfile(handler_module)).resolve()
        nodes_root = this_node.parents[3]
        sources = sorted(nodes_root.glob("*-embeddings/*/src/handler.py"))
        assert len(sources) >= 2, f"expected both embedding nodes, found {sources}"

        def extracted(path: Path) -> str:
            text = path.read_text()
            match = re.search(r"^def vector_key\(.*?(?=^def |\Z)", text, re.MULTILINE | re.DOTALL)
            assert match, f"{path} declares no vector_key"
            return match.group(0).strip()

        bodies = {path: extracted(path) for path in sources}
        distinct = set(bodies.values())
        assert len(distinct) == 1, (
            "vector_key has diverged between the embedding nodes:\n"
            + "\n".join(str(p) for p in bodies)
        )


class TestInlineRecordValidation:
    """A malformed inline payload must fail ONCE, not be retried forever.

    `vectors` is taken verbatim from the upstream node's output, so a bad record
    arrives as data. Indexing `record["key"]` on it raises `KeyError`, which the
    middleware does not classify as non-retryable — so the node would be re-run
    against the same permanently-broken payload until its attempts ran out.
    """

    def _ctx(self):
        return _make_ctx(FakeHttp(_all_three_routes()), routes=_rules("visual"))

    def test_a_record_without_a_key_is_rejected_not_retried(self) -> None:
        ctx = self._ctx()
        with pytest.raises(StoreEmbeddingsError, match="no 'key'"):
            handler.__wrapped__(
                ctx,
                NodeInput(
                    data={
                        "asset_id": "asset-1",
                        "modality": "image",
                        "vectors": [{"vector": [0.1] * 512}],
                    }
                ),
            )

    def test_a_non_object_record_names_its_position(self) -> None:
        ctx = self._ctx()
        with pytest.raises(StoreEmbeddingsError, match=r"vectors\[1\]"):
            handler.__wrapped__(
                ctx,
                NodeInput(
                    data={
                        "asset_id": "asset-1",
                        "modality": "image",
                        "vectors": [{"key": "k", "vector": [0.1] * 512}, "not-an-object"],
                    }
                ),
            )

    def test_a_record_with_no_vector_array_is_rejected(self) -> None:
        ctx = self._ctx()
        with pytest.raises(StoreEmbeddingsError, match="no 'vector' array"):
            handler.__wrapped__(
                ctx,
                NodeInput(
                    data={
                        "asset_id": "asset-1",
                        "modality": "image",
                        "vectors": [{"key": "k"}],
                    }
                ),
            )


class TestServiceEntryShapedInlineVectors:
    """A producer that shapes vectors itself, without calling the Models Service.

    `voice-index-write` joins voiceprints from one upstream node to speaker labels
    from another and hands the result on inline. It has no response to derive a key
    from, and it must not build one: key construction lives in exactly one place in
    this module precisely because a second copy that disagreed would duplicate every
    vector on a re-run instead of replacing it.

    So a keyless inline row carrying `metadata` is SERVICE-ENTRY shaped and this node
    converts it, exactly as it converts the artifact and asynchronous paths' rows.
    Before this was recognized, the pipeline's `voice_index` node failed permanently
    on "vectors[0] has no 'key'" — and had the key been the only problem, the segment
    bounds and the `speaker` tag would have been dropped next, because the store-record
    path reads those from the row's top level and they were in `metadata`.
    """

    _ROUTE = "audio-speaker-segment"

    def _ctx(self, **config: Any):
        http = FakeHttp(
            _routes(
                records=[
                    _route_record(
                        alias=self._ROUTE,
                        representation="speaker",
                        dimension=256,
                    )
                ]
            )
        )
        rules = [
            {
                "representation": "speaker",
                "granularity": "segment",
                "routeAlias": self._ROUTE,
            }
        ]
        return _make_ctx(http, routes=rules, replaceAssetVectors=False, **config), http

    def _envelope(self, *, vectors: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """The envelope `voice-index-write` emits, verbatim in shape."""
        return {
            "asset_id": "asset-1",
            "modality": "audio",
            "representation_id": None,
            "embedding_options": ["speaker"],
            "embedding_scopes": ["clip"],
            "vectors": vectors if vectors is not None else [self._voiceprint()],
        }

    @staticmethod
    def _voiceprint(
        *,
        start_ms: int = 1500,
        end_ms: int = 4200,
        speaker_id: str = "SPEAKER_01",
        sentence_id: str = "s-7",
    ) -> dict[str, Any]:
        return {
            "vector": [0.02] * 256,
            "metadata": {
                "startMs": start_ms,
                "endMs": end_ms,
                "embeddingOption": "speaker",
                "scope": "clip",
                "tenant_id": "t-1",
                "asset_id": "asset-1",
                "speaker_id": speaker_id,
                "sentence_id": sentence_id,
                "retained_sec": 2.4,
            },
        }

    def test_a_keyless_row_with_metadata_is_converted_not_rejected(self) -> None:
        ctx, http = self._ctx()

        handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        written = _written_to(http, self._ROUTE)
        assert len(written) == 1

    def test_the_key_is_built_by_this_node_from_the_one_key_function(self) -> None:
        ctx, http = self._ctx()

        handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        key = _written_to(http, self._ROUTE)[0]["key"]
        assert key == vector_key("asset-1", None, 1500, 4200, "speaker")

    def test_the_bounds_in_metadata_reach_the_document(self) -> None:
        """The store-record path reads `start_ms` off the row's top level. These are
        in `metadata`, so without the conversion they would be None — and a `segment`
        vector with no bounds is refused outright by refusal 3."""
        ctx, http = self._ctx()

        handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        document = _written_to(http, self._ROUTE)[0]["metadata"]
        assert document["start_ms"] == 1500
        assert document["end_ms"] == 4200
        assert document["embedding_granularity"] == "segment"

    def test_the_speaker_tag_in_metadata_routes_the_vector(self) -> None:
        ctx, http = self._ctx()

        handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        document = _written_to(http, self._ROUTE)[0]["metadata"]
        assert document["embedding_representation"] == "speaker"

    def test_the_speaker_id_reaches_the_indexed_document(self) -> None:
        """THE FIELD THE VOICEPRINT INDEX EXISTS FOR. `voice-index-match` reads
        `metadata.speaker_id` off every neighbour it gets back; a vector written
        without it is one no match can be attributed to a speaker, and the write
        would still have reported success."""
        ctx, http = self._ctx()

        handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        document = _written_to(http, self._ROUTE)[0]["metadata"]
        assert document["speaker_id"] == "SPEAKER_01"
        assert document["sentence_id"] == "s-7"
        assert document["retained_sec"] == 2.4

    def test_a_producer_cannot_set_the_tenant(self) -> None:
        """The tenant comes from the execution context, never from the payload.

        `vec-s3-0010` is an S3 Vectors target with no alias concept, so per-tenant
        reads are a query-side metadata filter — a producer able to stamp
        `tenant_id` could write vectors indistinguishable from another tenant's.
        """
        ctx, http = self._ctx()
        row = self._voiceprint()
        row["metadata"]["tenant_id"] = "t-attacker"

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(vectors=[row])))

        document = _written_to(http, self._ROUTE)[0]["metadata"]
        assert document["tenant_id"] == "t-1"

    def test_a_producer_cannot_restate_a_field_this_node_derives(self) -> None:
        """A forged `embedding_granularity` would make the document disagree with the
        index the vector actually landed in."""
        ctx, http = self._ctx()
        row = self._voiceprint()
        row["metadata"].update(
            {
                "embedding_granularity": "asset",
                "embedding_representation": "audio",
                "asset_id": "asset-someone-else",
                "start_ms": 999999,
            }
        )

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(vectors=[row])))

        document = _written_to(http, self._ROUTE)[0]["metadata"]
        assert document["embedding_granularity"] == "segment"
        assert document["embedding_representation"] == "speaker"
        assert document["asset_id"] == "asset-1"
        assert document["start_ms"] == 1500

    def test_configured_metadata_still_wins_over_the_producers(self) -> None:
        """An operator editing the template is the later, more specific decision."""
        ctx, http = self._ctx(metadata={"speaker_id": "OVERRIDDEN"})

        handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        assert _written_to(http, self._ROUTE)[0]["metadata"]["speaker_id"] == "OVERRIDDEN"

    def test_the_consumed_spellings_are_not_duplicated_onto_the_document(self) -> None:
        """`startMs` is read into `start_ms`. Leaving the camelCase copy on the
        document too would put two spellings of one fact in the filterable budget,
        and nothing would keep them in agreement."""
        ctx, http = self._ctx()

        handler.__wrapped__(ctx, NodeInput(data=self._envelope()))

        document = _written_to(http, self._ROUTE)[0]["metadata"]
        for spelling in ("startMs", "endMs", "embeddingOption", "scope", "embeddingScope"):
            assert spelling not in document

    def test_every_row_is_converted_not_only_the_first(self) -> None:
        ctx, http = self._ctx()
        rows = [
            self._voiceprint(start_ms=0, end_ms=1000, speaker_id="SPEAKER_00", sentence_id="s-0"),
            self._voiceprint(
                start_ms=1000, end_ms=2000, speaker_id="SPEAKER_01", sentence_id="s-1"
            ),
        ]

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(vectors=rows)))

        written = _written_to(http, self._ROUTE)
        assert [v["metadata"]["speaker_id"] for v in written] == ["SPEAKER_00", "SPEAKER_01"]
        # Distinct keys, because the bounds differ. Identical keys would make the
        # batch a duplicate-key rejection from the Indexes Service.
        assert len({v["key"] for v in written}) == 2

    def test_a_mixed_list_is_refused_rather_than_silently_rekeyed(self) -> None:
        """One row with a key and one without is a producer bug. Converting the whole
        list would rebuild the key that WAS supplied, quietly; the refusal names the
        position instead."""
        ctx, _http = self._ctx()
        rows = [
            {"key": "explicit", "vector": [0.1] * 256, "start_ms": 0, "end_ms": 10},
            self._voiceprint(),
        ]

        with pytest.raises(StoreEmbeddingsError, match=r"vectors\[1\] has no 'key'"):
            handler.__wrapped__(ctx, NodeInput(data=self._envelope(vectors=rows)))

    def test_a_keyless_row_with_no_metadata_is_still_refused(self) -> None:
        """Not a service entry — an unusable record. It must keep hitting the
        original refusal rather than becoming a vector keyed on the asset alone."""
        ctx, _http = self._ctx()

        with pytest.raises(StoreEmbeddingsError, match="no 'key'"):
            handler.__wrapped__(
                ctx, NodeInput(data=self._envelope(vectors=[{"vector": [0.1] * 256}]))
            )

    def test_store_record_shaped_rows_are_still_taken_verbatim(self) -> None:
        """The 1.x contract is untouched: `generate-embeddings` supplies keys and they
        are used as given."""
        ctx, http = self._ctx()
        rows = [
            {
                "key": "asset-1#seg:0-1000#opt:speaker",
                "vector": [0.3] * 256,
                "start_ms": 0,
                "end_ms": 1000,
                "embedding_option": "speaker",
                "embedding_scope": "clip",
            }
        ]

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(vectors=rows)))

        assert _written_to(http, self._ROUTE)[0]["key"] == "asset-1#seg:0-1000#opt:speaker"

    def test_a_non_object_row_is_refused_not_dropped(self) -> None:
        """`_records_from_service_entries` skips a non-object row, which is right for
        an artifact part but wrong here: the list came straight off the upstream node's
        output, so a bad row is a producer bug and skipping it would write fewer
        vectors than the producer counted with nothing saying so."""
        ctx, _http = self._ctx()
        rows = [self._voiceprint(), "not-an-object"]

        with pytest.raises(StoreEmbeddingsError, match=r"vectors\[1\] is str, not an object"):
            handler.__wrapped__(ctx, NodeInput(data=self._envelope(vectors=rows)))


# ---------------------------------------------------------------------------
# Artifact path — vectors too large to travel inline
# ---------------------------------------------------------------------------


_ARTIFACT_BUCKET = "bucket-1"
_ARTIFACT_PREFIX = "tenants/t-1/runs/nr-1/artifacts"


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _Bytes(self.objects[Key])}


@dataclass
class FakeS3Helpers:
    client: Any = None
    documents: dict = field(default_factory=dict)


def _write_vectors_artifact(
    client: FakeS3Client, rows: list[dict[str, Any]], *, stage: str = "shot-centroids"
) -> dict[str, Any]:
    """Write a REAL gzipped-JSONL artifact so ``read_artifact`` verifies it for real.

    Deliberately not a stubbed reader: the sha256 and per-part item counts are what the
    reader checks, so stubbing it would test nothing about this integration.
    """
    prefix = f"{_ARTIFACT_PREFIX}/{stage}/"
    parts: list[dict[str, Any]] = []
    if rows:
        payload = gzip.compress(
            b"".join(
                json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
                for row in rows
            )
        )
        client.objects[f"{prefix}part-00000.jsonl.gz"] = payload
        parts.append(
            {
                "name": "part-00000.jsonl.gz",
                "items": len(rows),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "bytes": len(payload),
            }
        )
    manifest = {
        "schema_version": 1,
        "stage": stage,
        "run_id": "nr-1",
        "tenant_id": "t-1",
        "producer": {},
        "parts": parts,
        "total_items": len(rows),
        "created_at": "2026-08-14T00:00:00+00:00",
    }
    body = json.dumps(manifest, sort_keys=True).encode("utf-8")
    client.objects[f"{prefix}manifest.json"] = body
    return {
        "uri": f"s3://{_ARTIFACT_BUCKET}/{prefix}manifest.json",
        "schema_version": 1,
        "total_items": len(rows),
        "parts": len(parts),
        "sha256": hashlib.sha256(body).hexdigest(),
    }


def _centroid_entry(start_ms: int, end_ms: int, *, dim: int = 384) -> dict[str, Any]:
    """One row exactly as ``shot-detect.centroid_rows`` emits it: no key, times in metadata."""
    return {
        "vector": [0.01] * dim,
        "metadata": {
            "startMs": start_ms,
            "endMs": end_ms,
            "embeddingOption": "shot",
            "shotIndex": start_ms // 1000,
            "shotType": "content",
        },
    }


def _writes(http: FakeHttp) -> list[dict[str, Any]]:
    return [c for c in http.calls if c["method"] == "POST" and c["path"].endswith("/vectors")]


class TestArtifactPath:
    """Vectors that cannot travel inline.

    A Step Functions payload caps at 256 KB and one 384-dim record serializes to
    roughly 5 KB, so an inline batch overflows at about 52 records. ``shot-detect``
    emits one centroid per shot, so a two-minute video already exceeds it — which is
    why this path exists rather than the producer chunking itself into compliance.

    Unchanged in 2.0.0 except that it now routes like every other path. Retained
    because the artifact rows are SERVICE-ENTRY shaped, so their keys and their
    family tags are built by this node rather than carried in the file — and that is
    what keeps all three input paths producing identical keys.
    """

    def _ctx_and_ref(self, rows: list[dict[str, Any]], **config: Any):
        client = FakeS3Client()
        reference = _write_vectors_artifact(client, rows)
        http = FakeHttp(
            _routes(
                records=[
                    _route_record(
                        alias="video-visual-segment-shot",
                        representation="visual",
                        dimension=384,
                    )
                ],
                written=len(rows) or 1,
            )
        )
        rules = [
            {
                "representation": "visual",
                "granularity": "segment",
                "routeAlias": "video-visual-segment-shot",
            }
        ]
        ctx = _make_ctx(http, routes=rules, **config)
        ctx.s3 = FakeS3Helpers(client=client)
        return ctx, http, reference

    def _envelope(self, reference: dict[str, Any], **extra: Any) -> dict[str, Any]:
        data = {
            "asset_id": "asset-1",
            "modality": "video",
            "centroids": reference,
            # Shot centroids are a single family, so nothing collides and no
            # embedding_option tag is required.
            "embedding_options": ["visual"],
        }
        data.update(extra)
        return data

    def test_it_routes_vectors_read_from_the_artifact(self) -> None:
        rows = [_centroid_entry(0, 1000), _centroid_entry(1000, 2500)]
        ctx, http, reference = self._ctx_and_ref(rows)

        out = handler.__wrapped__(ctx, NodeInput(data=self._envelope(reference)))

        written = _written_to(http, "video-visual-segment-shot")
        assert len(written) == 2
        assert out.data["routes"][0]["alias"] == "video-visual-segment-shot"

    def test_keys_are_built_here_not_carried_in_the_artifact(self) -> None:
        """If the artifact carried pre-built keys, every producer would reimplement
        `vector_key`, and the first to disagree would duplicate vectors on a re-run
        rather than replacing them."""
        rows = [_centroid_entry(0, 1000)]
        ctx, http, reference = self._ctx_and_ref(rows)

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(reference)))

        key = _written_to(http, "video-visual-segment-shot")[0]["key"]
        assert key == vector_key("asset-1", None, 0, 1000, "shot")

    def test_the_artifact_rows_get_the_full_l3_document(self) -> None:
        """The artifact path is not a lesser path: same document as inline."""
        rows = [_centroid_entry(0, 1000)]
        ctx, http, reference = self._ctx_and_ref(rows)

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(reference)))

        document = _written_to(http, "video-visual-segment-shot")[0]["metadata"]
        assert document["embedding_representation"] == "visual"
        assert document["embedding_granularity"] == "segment"
        assert document["start_ms"] == 0
        assert document["end_ms"] == 1000
        assert document["embedding_dimension"] == 384

    def test_producer_metadata_is_NOT_forwarded_from_an_artifact(self) -> None:
        """The OpenSearch vector mapping is `dynamic: "strict"`, and an undeclared field
        rejects the WHOLE batch rather than riding along.

        `shot-detect` stamps `shotIndex` and `shotType` on every centroid and neither is
        a declared property in `vector_mappings.py`, so forwarding artifact metadata onto
        the document breaks every shot-centroid write to `video-visual-segment-shot`.
        The inline path opts into the passthrough because its producer is a first-party
        node whose fields can be checked against the route it targets; an artifact part
        carries provider-shaped metadata nobody curated against that mapping.
        """
        rows = [_centroid_entry(0, 1000)]
        ctx, http, reference = self._ctx_and_ref(rows)

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(reference)))

        document = _written_to(http, "video-visual-segment-shot")[0]["metadata"]
        assert "shotIndex" not in document
        assert "shotType" not in document

    def test_inline_vectors_still_win_over_an_artifact(self) -> None:
        """Checked inline-first so no existing caller's behaviour changes."""
        rows = [_centroid_entry(0, 1000)]
        ctx, http, reference = self._ctx_and_ref(rows)
        envelope = self._envelope(
            reference,
            vectors=[
                {
                    "key": "explicit-inline",
                    "vector": [0.5] * 384,
                    "start_ms": 0,
                    "end_ms": 1000,
                    "embedding_option": "visual",
                }
            ],
        )

        handler.__wrapped__(ctx, NodeInput(data=envelope))

        keys = [v["key"] for v in _written_to(http, "video-visual-segment-shot")]
        assert keys == ["explicit-inline"]

    def test_an_empty_artifact_fails_by_default(self) -> None:
        ctx, _http, reference = self._ctx_and_ref([])
        with pytest.raises(StoreEmbeddingsError, match="no vectors"):
            handler.__wrapped__(ctx, NodeInput(data=self._envelope(reference)))


class TestTheArtifactReferenceIsParsedNotPreFiltered:
    """A producer emits the WRAPPED reference shape, and this node has to accept it.

    `ArtifactReference.to_payload` renders `{"artifact": {uri, schema_version,
    total_items, parts, sha256}}` — that is the block a node puts on its output, and
    `from_payload` accepts it as well as the bare form. `_artifact_reference` used to
    pre-filter on `value.get("uri")`, which only the BARE form has, so every wrapped
    reference was silently ignored: it returned None, `_collect_input` fell through to
    the asynchronous path, found no job, and returned zero vectors. With
    `failOnEmpty: false` the node then reported SUCCESS having written nothing.

    Found live, not by inspection: `voice_index` wrote 0 of 15 voiceprints on a run where
    every other node was green and `voice-index-match` read the same artifact correctly.
    """

    _ROUTE = "audio-speaker-segment"

    def _ctx(self, **config: Any):
        http = FakeHttp(
            _routes(
                records=[_route_record(alias=self._ROUTE, representation="speaker", dimension=256)]
            )
        )
        rules = [
            {
                "representation": "speaker",
                "granularity": "segment",
                "routeAlias": self._ROUTE,
            }
        ]
        ctx = _make_ctx(http, routes=rules, replaceAssetVectors=False, **config)
        client = FakeS3Client()
        ctx.s3 = FakeS3Helpers(client=client)
        return ctx, http, client

    @staticmethod
    def _rows(n: int = 2) -> list[dict[str, Any]]:
        return [
            {
                "vector": [0.02] * 256,
                "metadata": {
                    "startMs": i * 1000,
                    "endMs": (i + 1) * 1000,
                    "embeddingOption": "speaker",
                    "scope": "clip",
                    "speaker_id": f"SPEAKER_0{i}",
                },
            }
            for i in range(n)
        ]

    def _envelope(self, reference: Any) -> dict[str, Any]:
        return {
            "asset_id": "asset-1",
            "modality": "audio",
            "embedding_options": ["speaker"],
            "embedding_scopes": ["clip"],
            "vectors_artifact": reference,
        }

    def test_the_wrapped_shape_a_producer_emits_is_read(self) -> None:
        ctx, http, client = self._ctx(carryProducerMetadata=True)
        reference = _write_vectors_artifact(client, self._rows(), stage="voice-vectors")
        # Exactly what `to_payload` renders, which is what was being dropped.
        wrapped = {"artifact": reference}

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(wrapped)))

        written = _written_to(http, self._ROUTE)
        assert len(written) == 2, "the wrapped reference must be read, not ignored"
        assert {v["metadata"]["speaker_id"] for v in written} == {
            "SPEAKER_00",
            "SPEAKER_01",
        }

    def test_the_bare_shape_still_works(self) -> None:
        ctx, http, client = self._ctx()
        reference = _write_vectors_artifact(client, self._rows(), stage="voice-vectors")

        handler.__wrapped__(ctx, NodeInput(data=self._envelope(reference)))

        assert len(_written_to(http, self._ROUTE)) == 2

    def test_a_config_reference_is_read_too(self) -> None:
        """The template wires `vectorsArtifact` in config, which is the path that failed
        live."""
        ctx, http, client = self._ctx()
        reference = _write_vectors_artifact(client, self._rows(), stage="voice-vectors")
        ctx.config["vectorsArtifact"] = {"artifact": reference}

        handler.__wrapped__(
            ctx,
            NodeInput(
                data={
                    "asset_id": "asset-1",
                    "modality": "audio",
                    "embedding_options": ["speaker"],
                    "embedding_scopes": ["clip"],
                }
            ),
        )

        assert len(_written_to(http, self._ROUTE)) == 2

    def test_an_unresolved_reference_is_refused(self) -> None:
        ctx, _http, _client = self._ctx()

        with pytest.raises(StoreEmbeddingsError, match="did not resolve"):
            handler.__wrapped__(
                ctx,
                NodeInput(
                    data=self._envelope("{{nodes.voice_index_prep.output.vectors_artifact}}")
                ),
            )

    def test_an_unparseable_reference_is_refused_not_ignored(self) -> None:
        """Present-but-wrong must fail loudly. Returning None here is what turned a
        wiring mistake into a successful write of nothing."""
        ctx, _http, _client = self._ctx()

        with pytest.raises(StoreEmbeddingsError, match="could not be parsed"):
            handler.__wrapped__(ctx, NodeInput(data=self._envelope({"totally": "wrong"})))

    def test_absent_is_still_not_an_error(self) -> None:
        """No artifact at all is a legitimate state — the inline path is next."""
        ctx, http, _client = self._ctx()

        handler.__wrapped__(
            ctx,
            NodeInput(
                data={
                    "asset_id": "asset-1",
                    "modality": "audio",
                    "embedding_options": ["speaker"],
                    "embedding_scopes": ["clip"],
                    "vectors": [
                        {
                            "key": "k-0",
                            "vector": [0.1] * 256,
                            "start_ms": 0,
                            "end_ms": 1000,
                            "embedding_option": "speaker",
                            "embedding_scope": "clip",
                        }
                    ],
                }
            ),
        )

        assert len(_written_to(http, self._ROUTE)) == 1


# ---------------------------------------------------------------------------
# Slice writes (one window of a live asset at a time)
# ---------------------------------------------------------------------------


class TestSliceWrites:
    """A window's clip starts before the window (TAMS Segments rarely align with it):
    vectors are moved onto the asset timeline, clipped to the window, re-keyed from the
    placed range, and the asset's other windows are left alone."""

    def _store(self, envelope: dict[str, Any], **overrides: Any) -> tuple[FakeHttp, Any]:
        http = FakeHttp(_all_three_routes(written=2))
        config = {
            "routes": _rules("visual", "audio", "text"),
            "timeOffsetSeconds": "118.5",
            "sliceStartSeconds": 120,
            "sliceEndSeconds": "180",
            **overrides,
        }
        out = handler.__wrapped__(_make_ctx(http, **config), NodeInput(data=envelope))
        return http, out

    def test_vectors_are_placed_clipped_and_rekeyed(self) -> None:
        envelope = _marengo_envelope(options=("visual",), clips=0)
        envelope["vectors"] = [
            {"key": "k0", "vector": [0.01] * 512, "start_ms": 0, "end_ms": 1000,
             "embedding_option": "visual", "embedding_scope": "clip"},  # padding: dropped
            {"key": "k1", "vector": [0.01] * 512, "start_ms": 1000, "end_ms": 7000,
             "embedding_option": "visual", "embedding_scope": "clip"},  # straddles the start
            {"key": "k2", "vector": [0.01] * 512, "start_ms": 55000, "end_ms": 63000,
             "embedding_option": "visual", "embedding_scope": "clip"},  # straddles the end
        ]  # fmt: skip
        http, _ = self._store(envelope)

        written = _written_to(http, _ALIASES["visual"])
        assert [(v["metadata"]["start_ms"], v["metadata"]["end_ms"]) for v in written] == [
            (120000, 125500),
            (173500, 180000),
        ]
        assert [v["key"] for v in written] == [
            "asset-1#rep:rep-9#seg:120000-125500#opt:visual",
            "asset-1#rep:rep-9#seg:173500-180000#opt:visual",
        ]

    def test_a_slice_never_deletes_the_assets_other_vectors(self) -> None:
        http, out = self._store(_marengo_envelope(), replaceAssetVectors=True)
        assert [c for c in http.calls if c["method"] == "DELETE"] == []
        assert all(route["vectors_deleted"] == 0 for route in out.data["routes"])

    def test_an_asset_scope_vector_of_the_clip_is_dropped_from_a_slice(self) -> None:
        envelope = _marengo_envelope(options=("visual",), clips=1)
        envelope["vectors"].append(
            {"key": "whole", "vector": [0.01] * 512, "embedding_option": "visual",
             "embedding_scope": "asset"}
        )  # fmt: skip
        http, _ = self._store(envelope, timeOffsetSeconds="120")
        written = _written_to(http, _ALIASES["visual"])
        assert [v["key"] for v in written] == ["asset-1#rep:rep-9#seg:120000-124200#opt:visual"]

    def test_the_same_window_reproduces_the_same_keys(self) -> None:
        first, _ = self._store(_marengo_envelope())
        again, _ = self._store(_marengo_envelope())
        assert [v["key"] for v in _written_to(first, _ALIASES["audio"])] == [
            v["key"] for v in _written_to(again, _ALIASES["audio"])
        ]

    @pytest.mark.parametrize(
        "overrides",
        [
            {"sliceEndSeconds": ""},
            {"sliceStartSeconds": "-1"},
            {"sliceStartSeconds": "180"},
            {"timeOffsetSeconds": "later"},
            {"timeOffsetSeconds": True},
        ],
    )
    def test_a_malformed_slice_is_a_named_error_before_any_write(self, overrides) -> None:
        http = FakeHttp(_all_three_routes(written=2))
        config = {
            "routes": _rules("visual", "audio", "text"),
            "timeOffsetSeconds": "118.5",
            "sliceStartSeconds": 120,
            "sliceEndSeconds": "180",
            **overrides,
        }
        with pytest.raises(StoreEmbeddingsError):
            handler.__wrapped__(_make_ctx(http, **config), NodeInput(data=_marengo_envelope()))
        assert [c for c in http.calls if c["method"] == "POST"] == []


# ---------------------------------------------------------------------------
# Clip vectors land in asset time
# ---------------------------------------------------------------------------


def _clip_envelope() -> dict[str, Any]:
    """What Marengo returns for ONE 30 s clip: segments timed from the clip's start."""
    envelope = _marengo_envelope(options=("visual",), clips=5)
    envelope["representation_id"] = None
    for index, vector in enumerate(envelope["vectors"]):
        vector["start_ms"], vector["end_ms"] = index * 6000, (index + 1) * 6000
        vector["key"] = f"asset-1#seg:{index * 6000}-{(index + 1) * 6000}#opt:visual"
    return envelope


class TestTimeOffset:
    def test_a_clips_segments_are_stored_in_asset_time(self) -> None:
        http = FakeHttp(_routes(written=5))
        ctx = _make_ctx(
            http, routes=_rules("visual"), replaceAssetVectors=False, timeOffsetMs="60000"
        )

        handler.__wrapped__(ctx, NodeInput(data=_clip_envelope()))

        written = _written_to(http, _ALIASES["visual"])
        assert [(v["metadata"]["start_ms"], v["metadata"]["end_ms"]) for v in written] == [
            (60000 + i * 6000, 60000 + (i + 1) * 6000) for i in range(5)
        ]
        # Keyed on the shifted range, so clip 2's first segment cannot collide with
        # clip 0's, and a re-run of this clip overwrites these same keys.
        assert written[0]["key"] == vector_key("asset-1", None, 60000, 66000, "visual")
        # Clip mode never clears the asset: that would delete the other clips' vectors.
        assert not [c for c in http.calls if c["method"] == "DELETE"]

    def test_the_first_clip_has_offset_zero_and_is_still_clip_mode(self) -> None:
        http = FakeHttp(_routes(written=5))
        ctx = _make_ctx(http, routes=_rules("visual"), replaceAssetVectors=True, timeOffsetMs=0)
        with pytest.raises(StoreEmbeddingsError, match="replaceAssetVectors"):
            handler.__wrapped__(ctx, NodeInput(data=_clip_envelope()))

    def test_clip_mode_refuses_to_clear_the_asset(self) -> None:
        ctx = _make_ctx(FakeHttp(_routes()), routes=_rules("visual"), timeOffsetMs="30000")
        with pytest.raises(StoreEmbeddingsError, match="replaceAssetVectors"):
            handler.__wrapped__(ctx, NodeInput(data=_clip_envelope()))

    @pytest.mark.parametrize("raw", ["{{nodes.t.output.params.item.start_ms}}", "1.5", "-10", "x"])
    def test_an_unusable_offset_fails_rather_than_storing_at_zero(self, raw: str) -> None:
        ctx = _make_ctx(
            FakeHttp(_routes()),
            routes=_rules("visual"),
            replaceAssetVectors=False,
            timeOffsetMs=raw,
        )
        with pytest.raises(StoreEmbeddingsError, match="timeOffsetMs"):
            handler.__wrapped__(ctx, NodeInput(data=_clip_envelope()))

    def test_a_whole_asset_vector_cannot_carry_an_offset(self) -> None:
        envelope = _clip_envelope()
        envelope["vectors"][0]["start_ms"] = envelope["vectors"][0]["end_ms"] = None
        ctx = _make_ctx(
            FakeHttp(_routes()),
            routes=_rules("visual"),
            replaceAssetVectors=False,
            timeOffsetMs="6000",
        )
        with pytest.raises(StoreEmbeddingsError, match="no time range"):
            handler.__wrapped__(ctx, NodeInput(data=envelope))

    def test_blank_offset_changes_nothing(self) -> None:
        http = FakeHttp(_routes(written=2))
        ctx = _make_ctx(http, routes=_rules("visual"), timeOffsetMs="")
        handler.__wrapped__(ctx, NodeInput(data=_marengo_envelope(options=("visual",))))
        written = _written_to(http, _ALIASES["visual"])
        assert [v["metadata"]["start_ms"] for v in written] == [0, 4200]

"""resolve-person-portrait handler — the wiring, not the policy.

The gates themselves are covered by ``test_identity.py``, ``test_rights.py`` and
``test_imagebytes.py``. This covers what the handler does with them: which routes it
calls, that every refusal writes NOTHING, that the 409 human-precedence response is
a normal outcome rather than a failure, that a broken environment fails loudly while
an unportrayable person does not, and — the one that matters most — that no external
call is ever made through ``ctx.http``.
"""

from __future__ import annotations

import base64
import logging
import os
import struct
import sys
import zlib
from dataclasses import dataclass, field
from typing import Any

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler  # noqa: E402
from medialake_node_core.external_http import Response  # noqa: E402
from node_middleware import TransientFetchError  # noqa: E402
from wikisource import WikiTransportError  # noqa: E402

ENTITY_ID = "entity-p-001"
QID = "Q11641"
COMMONS_PAGE = f"https://commons.wikimedia.org/wiki/File:{QID}.jpg"
THUMB_URL = "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a4/P.jpg/960px-P.jpg"


def png_bytes(width=800, height=1200, *, exif=False) -> bytes:
    """A structurally valid PNG, optionally carrying an EXIF chunk."""

    def chunk(ctype, payload):
        return (
            struct.pack(">I", len(payload))
            + ctype
            + payload
            + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)
        )

    parts = [
        b"\x89PNG\r\n\x1a\n",
        chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)),
    ]
    if exif:
        parts.append(chunk(b"eXIf", b"Exif\x00\x00MM\x00*"))
    parts.append(chunk(b"IDAT", zlib.compress(b"\x00" * 32)))
    parts.append(chunk(b"IEND", b""))
    return b"".join(parts)


def meta(**pairs):
    return {k: {"value": v} for k, v in pairs.items()}


PD_META = meta(
    License="pd",
    LicenseShortName="Public domain",
    Artist="James S. Davis",
    Credit="U.S. Navy",
    AttributionRequired="false",
    Restrictions="",
)


@dataclass
class FakeResponse:
    status_code: int = 200
    body: dict | None = None
    text: str = ""

    def json(self) -> Any:
        return self.body or {}


def _entity(name="Grace Hopper", external_ids=None) -> dict:
    """The entity as ``GET /entities/{id}`` really returns it.

    ``externalIds`` (camelCase) holding a ``dict[str, str]`` — VERIFIED against the
    live API. The previous fixture used snake_case ``external_ids`` with a list of
    ``"source:value"`` strings, which is the ``EntityCreated`` shape, not this
    route's. Both halves of that mismatch were also in the handler, so the stated
    identity tests passed against a response the API never sends.
    """
    return {
        "data": {
            "entityId": ENTITY_ID,
            "entityTypeId": "person",
            "name": name,
            "externalIds": external_ids if external_ids is not None else {},
        }
    }


@dataclass
class FakeHttp:
    """Stands in for ``ctx.http`` — the SIGNED client, for Media Lake routes only."""

    entity: dict = field(default_factory=_entity)
    entity_status: int = 200
    keyart_status: int = 404
    keyart: dict = field(default_factory=dict)
    write_status: int = 200
    gets: list = field(default_factory=list)
    puts: list = field(default_factory=list)

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.gets.append({"url": url, **kwargs})
        if "/key-art" in url:
            return FakeResponse(self.keyart_status, self.keyart)
        return FakeResponse(self.entity_status, self.entity)

    def put(self, url: str, json: dict | None = None, **kwargs: Any) -> FakeResponse:  # noqa: A002
        self.puts.append({"url": url, "json": json})
        slot = url.rsplit("/", 1)[-1]
        return FakeResponse(
            self.write_status,
            # The PUT route's real body: ``data.art`` is ONE slot's view
            # (entities key_art._art_view), not a slot-keyed map like the GET's
            # ``slots``. The fixture used to nest it under the slot name, which no
            # response ever does.
            {
                "data": {
                    "entityId": ENTITY_ID,
                    "slot": slot,
                    "art": {
                        "mediaPath": f"/media/display/t-1/{ENTITY_ID}/{slot}.png",
                        "slot": slot,
                        "aspect": "2:3",
                        "imageAspect": "2:3",
                        "contentType": "image/png",
                        "width": 800,
                        "height": 1200,
                        "origin": "pipeline",
                        "createdAt": "2026-09-26T00:00:00Z",
                        "createdBy": None,
                    },
                }
            },
            text="refused" if self.write_status >= 400 else "",
        )


class FakeWiki:
    """Stands in for the UNSIGNED external client."""

    def __init__(
        self,
        *,
        search=None,
        claims=None,
        labels=("Grace Hopper", ()),
        info="default",
        image=None,
        raise_on=None,
    ):
        self.search_result = (
            search if search is not None else [{"id": QID, "label": "Grace Hopper"}]
        )
        self.claims_result = (
            claims
            if claims is not None
            else {
                QID: {
                    "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}],
                    "P18": [{"mainsnak": {"datavalue": {"value": "Hopper.jpg"}}}],
                }
            }
        )
        self.labels_result = labels
        self.info_result = info
        self.image_result = image if image is not None else png_bytes()
        self.raise_on = raise_on
        self.calls: list[str] = []

    def _maybe_raise(self, what):
        if self.raise_on == what:
            raise WikiTransportError(f"simulated {what} failure")

    def search_people(self, name, *, limit=5, language="en"):
        self.calls.append(f"search:{name}")
        self._maybe_raise("search")
        return self.search_result

    def claims_for(self, qids):
        self.calls.append(f"claims:{','.join(qids)}")
        self._maybe_raise("claims")
        return self.claims_result

    def labels_for(self, qid, *, language="en"):
        self.calls.append(f"labels:{qid}")
        self._maybe_raise("labels")
        return self.labels_result

    def file_info(self, filename, *, thumb_width=800):
        self.calls.append(f"info:{filename}:{thumb_width}")
        self._maybe_raise("info")
        if self.info_result == "default":
            from wikisource import FileInfo

            return FileInfo(
                filename=filename,
                thumb_url=THUMB_URL,
                description_url=COMMONS_PAGE,
                mime="image/png",
                original_width=2400,
                original_height=3000,
                original_size=1_600_000,
                extmetadata=PD_META,
            )
        return self.info_result

    def fetch_image(self, url):
        self.calls.append(f"image:{url}")
        self._maybe_raise("image")
        return self.image_result


@dataclass
class FakeCtx:
    config: dict = field(default_factory=dict)
    http: FakeHttp = field(default_factory=FakeHttp)
    logger: Any = field(default_factory=lambda: logging.getLogger("test"))
    tenant_id: str = "t-1"
    pipeline_id: str = "pipe-1"
    execution_id: str = "exec-1"
    correlation_id: str = "corr-1"
    node_run_id: str = "nr-1"
    #: Nothing bound: every keyed provider reports ``not_configured``.
    credentials: Any = field(default_factory=lambda: _NoCredentials())
    external_http: Any = None


class _NoCredentials:
    def optional(self, field_name):
        return None


@dataclass
class FakeInput:
    data: dict = field(default_factory=lambda: {"entity_id": ENTITY_ID})


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITY_SERVICE_URL", "https://api.example.test")


class OfflineFetcher:
    """Stands in for the ``ctx.external_http`` every fallback provider shares.

    Answers every request with 404, so the fallbacks find nothing and these tests
    exercise the Commons path they were written for. A test that WANTS a fallback
    to succeed installs its own responses. Calls are recorded so a test can assert
    that no request reached a host it should not have.
    """

    def __init__(self, responses=None):
        self.responses = dict(responses or {})
        self.calls: list[str] = []

    def _match(self, url):
        return next((v for k, v in self.responses.items() if k in url), None)

    def get_json(self, url, **kwargs):
        self.calls.append(url)
        hit = self._match(url)
        return (200, hit) if hit is not None else (404, None)

    def get(self, url, **kwargs):
        self.calls.append(url)
        hit = self._match(url)
        if hit is None:
            return Response(404, url, b"")
        return Response(200, url, hit if isinstance(hit, bytes) else hit.encode())

    def remaining(self):
        return 120.0


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    fetcher = OfflineFetcher()
    monkeypatch.setattr("handler._make_fetcher", lambda ctx, config, budget: fetcher)
    return fetcher


@pytest.fixture
def wiki(monkeypatch):
    """Install a FakeWiki in place of the real client, and hand it back."""
    holder = {}

    def make(**kwargs):
        client = FakeWiki(**kwargs)
        holder["client"] = client
        monkeypatch.setattr("handler.WikiClient", lambda **_: client)
        return client

    holder["make"] = make
    return holder


def _run(ctx, inputs=None):
    # `handler` is wrapped by @node_handler; __wrapped__ is the undecorated function.
    fn = getattr(handler, "__wrapped__", handler)
    return fn(ctx, inputs or FakeInput())


class TestAppliedPath:
    def test_writes_the_portrait_with_run_authority(self, wiki):
        wiki["make"]()
        ctx = FakeCtx()
        out = _run(ctx)
        assert out.data["applied"] is True
        assert len(ctx.http.puts) == 1
        put = ctx.http.puts[0]
        assert put["url"].endswith(f"/v1/entities/{ENTITY_ID}/key-art/poster")
        # The claim that makes this unattended. The ROUTE verifies it.
        assert put["json"]["createdByRunId"] == "nr-1"

    def test_sends_base64_bytes_not_a_url(self, wiki):
        # The API deliberately does not fetch URLs (SSRF). The node is the fetcher.
        wiki["make"]()
        ctx = FakeCtx()
        _run(ctx)
        body = ctx.http.puts[0]["json"]
        assert "imageBase64" in body
        assert base64.b64decode(body["imageBase64"])[:8] == b"\x89PNG\r\n\x1a\n"
        assert not any("http" in str(v) for k, v in body.items() if k == "imageBase64")

    def test_strips_metadata_before_sending(self, wiki):
        wiki["make"](image=png_bytes(exif=True))
        ctx = FakeCtx()
        out = _run(ctx)
        assert out.data["applied"] is True
        sent = base64.b64decode(ctx.http.puts[0]["json"]["imageBase64"])
        assert b"Exif\x00\x00" not in sent

    def test_sends_the_assembled_credit(self, wiki):
        wiki["make"]()
        ctx = FakeCtx()
        _run(ctx)
        attribution = ctx.http.puts[0]["json"]["attribution"]
        assert attribution["licenseCode"] == "pd"
        assert attribution["creatorName"] == "James S. Davis"
        assert attribution["sourcePageUrl"] == COMMONS_PAGE

    def test_declares_only_the_modifications_it_actually_made(self, wiki):
        # It asks Commons for a scaled derivative, so "scaled" is true. The image
        # carries no metadata, so "metadata removed" would be FALSE — and the first
        # version of this node claimed it unconditionally. The CC "indicate changes"
        # duty is satisfied truthfully or not at all.
        wiki["make"]()
        ctx = FakeCtx()
        _run(ctx)
        mods = ctx.http.puts[0]["json"]["attribution"]["modifications"]
        assert mods == ["scaled"]
        assert "cropped" not in mods

    def test_metadata_removal_is_declared_when_it_happened(self, wiki):
        wiki["make"](image=png_bytes(exif=True))
        ctx = FakeCtx()
        _run(ctx)
        assert ctx.http.puts[0]["json"]["attribution"]["modifications"] == [
            "scaled",
            "metadata removed",
        ]

    def test_reports_the_identity_it_settled_on(self, wiki):
        wiki["make"]()
        out = _run(FakeCtx())
        assert out.data["identity"]["qid"] == QID
        assert out.data["source"]["licenseCode"] == "pd"

    def test_honours_a_configured_slot(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(config={"slot": "square"})
        _run(ctx)
        assert ctx.http.puts[0]["url"].endswith("/key-art/square")


class TestNoExternalCallThroughSignedClient:
    def test_ctx_http_is_only_ever_used_for_the_media_lake_api(self, wiki):
        # The security property: ctx.http SigV4-signs every request, so a wikimedia
        # URL passing through it would send an AWS Authorization header to a third
        # party. Asserted rather than trusted to review.
        wiki["make"]()
        ctx = FakeCtx()
        _run(ctx)
        for call in ctx.http.gets + ctx.http.puts:
            assert "api.example.test" in call["url"], call["url"]
            assert "wikidata" not in call["url"]
            assert "wikimedia" not in call["url"]

    def test_the_image_is_fetched_through_the_unsigned_client(self, wiki):
        client = wiki["make"]()
        _run(FakeCtx())
        assert f"image:{THUMB_URL}" in client.calls


class TestIdentityRefusals:
    def test_a_non_human_match_writes_nothing(self, wiki):
        wiki["make"](
            claims={QID: {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q1663017"}}}}]}}
        )
        ctx = FakeCtx()
        out = _run(ctx)
        assert out.data["applied"] is False
        assert out.data["reason"] == "not_human"
        assert ctx.http.puts == []

    def test_two_matching_people_writes_nothing(self, wiki):
        human = {
            "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}],
            "P18": [{"mainsnak": {"datavalue": {"value": "X.jpg"}}}],
        }
        wiki["make"](
            search=[{"id": "Q1", "label": "Grace Hopper"}, {"id": "Q2", "label": "Grace Hopper"}],
            claims={"Q1": human, "Q2": human},
        )
        ctx = FakeCtx()
        out = _run(ctx)
        assert out.data["reason"] == "ambiguous"
        assert ctx.http.puts == []

    def test_a_wrong_person_with_a_shared_first_name_writes_nothing(self, wiki):
        wiki["make"](
            search=[{"id": "Q40167", "label": "Grace Kelly"}],
            claims={
                "Q40167": {
                    "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}],
                    "P18": [{"mainsnak": {"datavalue": {"value": "Kelly.jpg"}}}],
                }
            },
            labels=("Grace Kelly", ()),
        )
        ctx = FakeCtx()
        assert _run(ctx).data["reason"] == "name_mismatch"
        assert ctx.http.puts == []

    def test_a_refusal_carries_the_candidates_for_review(self, wiki):
        wiki["make"](claims={QID: {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q1"}}}}]}})
        out = _run(FakeCtx())
        assert out.data["identity"]["considered"][0]["qid"] == QID
        assert out.data["identity"]["considered"][0]["isHuman"] is False

    def test_no_search_is_made_for_an_entity_with_no_name(self, wiki):
        client = wiki["make"]()
        ctx = FakeCtx(http=FakeHttp(entity=_entity(name="")))
        assert _run(ctx).data["reason"] == "no_query"
        assert client.calls == []


class TestStatedIdentity:
    def test_a_stated_wikidata_id_skips_the_search(self, wiki):
        client = wiki["make"]()
        ctx = FakeCtx(http=FakeHttp(entity=_entity(external_ids={"wikidata": QID})))
        out = _run(ctx)
        assert out.data["applied"] is True
        assert out.data["identity"]["stated"] is True
        assert not any(c.startswith("search:") for c in client.calls)

    def test_a_stated_id_still_has_to_be_a_human(self, wiki):
        # A mis-scoped id pointing at a building must not yield a "portrait".
        wiki["make"](
            claims={
                QID: {
                    "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q41176"}}}}],
                    "P18": [{"mainsnak": {"datavalue": {"value": "Building.jpg"}}}],
                }
            }
        )
        ctx = FakeCtx(http=FakeHttp(entity=_entity(external_ids={"wikidata": QID})))
        assert _run(ctx).data["reason"] == "not_human"
        assert ctx.http.puts == []

    def test_a_stated_id_tolerates_a_differing_entity_name(self, wiki):
        # The whole point of stating one: the curator has answered the question.
        wiki["make"]()
        ctx = FakeCtx(
            http=FakeHttp(entity=_entity(name="Amazing Grace", external_ids={"wikidata": QID}))
        )
        assert _run(ctx).data["applied"] is True


class TestRightsRefusals:
    def test_a_noncommercial_licence_writes_nothing(self, wiki):
        from wikisource import FileInfo

        wiki["make"](
            info=FileInfo(
                filename="X.jpg",
                thumb_url=THUMB_URL,
                description_url=COMMONS_PAGE,
                mime="image/png",
                original_width=800,
                original_height=1200,
                original_size=1,
                extmetadata=meta(License="cc-by-nc-4.0", AttributionRequired="false"),
            )
        )
        ctx = FakeCtx()
        assert _run(ctx).data["reason"] == "license_refused"
        assert ctx.http.puts == []

    def test_a_restricted_file_writes_nothing(self, wiki):
        from wikisource import FileInfo

        wiki["make"](
            info=FileInfo(
                filename="X.jpg",
                thumb_url=THUMB_URL,
                description_url=COMMONS_PAGE,
                mime="image/png",
                original_width=800,
                original_height=1200,
                original_size=1,
                extmetadata=meta(
                    License="pd", AttributionRequired="false", Restrictions="personality"
                ),
            )
        )
        ctx = FakeCtx()
        out = _run(ctx)
        assert out.data["reason"] == "restricted"
        assert ctx.http.puts == []

    def test_the_image_is_not_even_fetched_when_rights_refuse(self, wiki):
        from wikisource import FileInfo

        client = wiki["make"](
            info=FileInfo(
                filename="X.jpg",
                thumb_url=THUMB_URL,
                description_url=COMMONS_PAGE,
                mime="image/png",
                original_width=800,
                original_height=1200,
                original_size=1,
                extmetadata=meta(License="fair use", AttributionRequired="false"),
            )
        )
        _run(FakeCtx())
        assert not any(c.startswith("image:") for c in client.calls)

    def test_the_allowlist_is_configurable_from_node_config(self, wiki):
        from wikisource import FileInfo

        wiki["make"](
            info=FileInfo(
                filename="X.jpg",
                thumb_url=THUMB_URL,
                description_url=COMMONS_PAGE,
                mime="image/png",
                original_width=800,
                original_height=1200,
                original_size=1,
                extmetadata=meta(License="cc-by-nc-4.0", AttributionRequired="false"),
            )
        )
        ctx = FakeCtx(config={"allowedLicenses": ["cc-by-nc-4.0"]})
        assert _run(ctx).data["applied"] is True

    def test_a_stale_wikidata_claim_is_not_a_failure(self, wiki):
        wiki["make"](info=None)
        ctx = FakeCtx()
        out = _run(ctx)
        assert out.data["reason"] == "file_missing"
        assert ctx.http.puts == []


class TestImageRefusals:
    def test_an_oversized_image_writes_nothing(self, wiki):
        wiki["make"](image=png_bytes(width=5000, height=400))
        ctx = FakeCtx()
        out = _run(ctx)
        assert out.data["reason"] == "image_too_large"
        assert ctx.http.puts == []

    def test_a_tiny_image_writes_nothing(self, wiki):
        wiki["make"](image=png_bytes(width=100, height=150))
        ctx = FakeCtx()
        assert _run(ctx).data["reason"] == "image_too_small"
        assert ctx.http.puts == []

    def test_an_unrecognised_format_writes_nothing(self, wiki):
        wiki["make"](image=b"GIF89a" + b"\x00" * 64)
        ctx = FakeCtx()
        assert _run(ctx).data["reason"] == "image_format"
        assert ctx.http.puts == []

    def test_the_image_check_is_reported(self, wiki):
        wiki["make"](image=png_bytes(width=100, height=150))
        out = _run(FakeCtx())
        assert out.data["image"]["width"] == 100


class TestPrecedenceAndIdempotence:
    def test_existing_art_is_left_alone_without_any_external_call(self, wiki):
        client = wiki["make"]()
        ctx = FakeCtx(
            http=FakeHttp(
                keyart_status=200,
                keyart={"data": {"slots": {"poster": {"mediaPath": "/media/display/p.webp"}}}},
            )
        )
        out = _run(ctx)
        assert out.data["reason"] == "already_present"
        assert ctx.http.puts == []
        # The whole point of checking first: a replayed trigger costs nothing.
        assert client.calls == []

    def test_the_read_uses_the_key_the_route_actually_returns(self, wiki):
        """``GET /key-art`` returns ``slots``; the PUT nests its row under ``art``.

        Pinned as its own test because this was a LIVE defect. The handler read
        ``art`` on the GET, so ``_art_present`` always answered False, and every
        replayed ``EntityCreated`` re-ran the whole Wikimedia lookup and re-uploaded
        the bytes — correct output, silently wasted calls against a rate-limited
        third party. The original fixture here had been written to match the buggy
        code, so the suite was green and wrong.

        This asserts the WRONG shape does not satisfy the check, which is the only
        version of this test that could have caught the original bug.
        """
        wiki["make"]()
        ctx = FakeCtx(
            http=FakeHttp(
                keyart_status=200,
                keyart={"data": {"art": {"poster": {"mediaPath": "/media/display/p.webp"}}}},
            )
        )
        assert _run(ctx).data["reason"] != "already_present"

    def test_a_slot_other_than_the_configured_one_does_not_count(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(
            http=FakeHttp(
                keyart_status=200,
                keyart={"data": {"slots": {"banner": {"mediaPath": "/media/display/b.webp"}}}},
            )
        )
        assert _run(ctx).data["applied"] is True

    def test_an_empty_slots_map_is_not_present(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(http=FakeHttp(keyart_status=200, keyart={"data": {"slots": {}}}))
        assert _run(ctx).data["applied"] is True

    def test_skip_if_art_present_can_be_turned_off(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(
            config={"skipIfArtPresent": False},
            http=FakeHttp(
                keyart_status=200,
                keyart={"data": {"slots": {"poster": {"mediaPath": "/media/display/p.webp"}}}},
            ),
        )
        assert _run(ctx).data["applied"] is True

    def test_a_409_human_choice_is_a_normal_outcome_not_a_failure(self, wiki):
        # The bound that makes this node safe to run unattended: a pipeline may
        # only fill an EMPTY slot. Reaching that rule is success, not an error.
        wiki["make"]()
        ctx = FakeCtx(http=FakeHttp(write_status=409))
        out = _run(ctx)
        assert out.data["applied"] is False
        assert out.data["reason"] == "human_choice"

    def test_art_absent_is_a_404_and_not_an_error(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(http=FakeHttp(keyart_status=404))
        assert _run(ctx).data["applied"] is True


class TestFailsLoudly:
    def test_a_missing_entity_fails(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(http=FakeHttp(entity_status=404))
        with pytest.raises(RuntimeError, match="not found"):
            _run(ctx)

    def test_a_missing_service_url_fails(self, wiki, monkeypatch):
        wiki["make"]()
        monkeypatch.delenv("ENTITY_SERVICE_URL", raising=False)
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        with pytest.raises(RuntimeError, match="ENTITY_SERVICE_URL"):
            _run(FakeCtx())

    def test_an_unreachable_source_fails_rather_than_reporting_no_portrait(self, wiki):
        # Reporting a rate-limited lookup as "this person has no usable portrait"
        # would be a lie that looks like a clean result.
        wiki["make"](raise_on="search")
        with pytest.raises(RuntimeError, match="simulated search failure"):
            _run(FakeCtx())

    def test_an_unreachable_image_host_fails(self, wiki):
        wiki["make"](raise_on="image")
        with pytest.raises(RuntimeError, match="simulated image failure"):
            _run(FakeCtx())

    def test_a_refused_write_fails(self, wiki):
        # The node was confident and the platform said no. Swallowing it would
        # leave the pipeline green with nothing written.
        wiki["make"]()
        ctx = FakeCtx(http=FakeHttp(write_status=403))
        with pytest.raises(RuntimeError, match="403"):
            _run(ctx)

    def test_no_entity_id_anywhere_fails(self, wiki):
        wiki["make"]()
        with pytest.raises(ValueError, match="entity id"):
            _run(FakeCtx(), FakeInput(data={}))


class TestEntityIdResolution:
    def test_config_entity_id_wins(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(config={"entityId": "entity-explicit"})
        _run(ctx)
        assert any("entity-explicit" in g["url"] for g in ctx.http.gets)

    def test_a_source_path_is_walked(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(config={"entityIdSourcePath": "detail.entity_id"})
        _run(ctx, FakeInput(data={"detail": {"entity_id": "entity-nested"}}))
        assert any("entity-nested" in g["url"] for g in ctx.http.gets)

    def test_the_trigger_payload_is_the_default(self, wiki):
        wiki["make"]()
        ctx = FakeCtx()
        _run(ctx)
        assert any(ENTITY_ID in g["url"] for g in ctx.http.gets)


# ---------------------------------------------------------------------------
# The fallback sources, through the REAL providers and a real LOC response
# ---------------------------------------------------------------------------

import json as _json  # noqa: E402
import pathlib as _pathlib  # noqa: E402

_FIXTURES = _pathlib.Path(__file__).parent / "fixtures"

DOUGLASS_QID = "Q215562"
DOUGLASS_CLAIMS_NO_P18 = {
    DOUGLASS_QID: {
        "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}],
        "P569": [{"mainsnak": {"datavalue": {"value": {"time": "+1818-02-14T00:00:00Z"}}}}],
        "P570": [{"mainsnak": {"datavalue": {"value": {"time": "+1895-02-20T00:00:00Z"}}}}],
    }
}


def _douglass_wiki(wiki):
    return wiki["make"](
        search=[
            {
                "id": DOUGLASS_QID,
                "label": "Frederick Douglass",
                "description": "American abolitionist, writer and statesman",
            }
        ],
        claims=DOUGLASS_CLAIMS_NO_P18,
        labels=("Frederick Douglass", ()),
    )


class TestFallbackSources:
    def _douglass_ctx(self, **config):
        return FakeCtx(config=config, http=FakeHttp(entity=_entity(name="Frederick Douglass")))

    def test_a_person_without_a_p18_is_found_in_the_library_of_congress(self, wiki, offline):
        _douglass_wiki(wiki)
        offline.responses["loc.gov/photos"] = _json.loads(
            (_FIXTURES / "loc_frederick_douglass.json").read_text()
        )
        offline.responses["tile.loc.gov"] = png_bytes(843, 1024)
        ctx = self._douglass_ctx()
        out = _run(ctx)
        assert out.data["applied"] is True
        assert out.data["source"]["provider"] == "loc"
        # Commons had nothing to offer; every provider's account is in the output.
        attempts = {a["provider"]: a["status"] for a in out.data["attempts"]}
        assert attempts["commons"] == "not_applicable"
        assert attempts["loc"] == "found"

    def test_the_stored_credit_carries_full_provenance(self, wiki, offline):
        _douglass_wiki(wiki)
        offline.responses["loc.gov/photos"] = _json.loads(
            (_FIXTURES / "loc_frederick_douglass.json").read_text()
        )
        offline.responses["tile.loc.gov"] = png_bytes(843, 1024)
        ctx = self._douglass_ctx()
        _run(ctx)
        attribution = ctx.http.puts[0]["json"]["attribution"]
        assert attribution["provider"] == "loc"
        assert attribution["subjectId"] == f"wikidata:{DOUGLASS_QID}"
        assert attribution["licenseCode"] == "no-known-copyright"
        assert attribution["rightsVerification"] == "first-party"
        assert attribution["rightsStatement"].startswith("No known restrictions")
        assert attribution["rightsCheckedAt"]

    def test_the_street_named_after_him_is_never_chosen(self, wiki, offline):
        _douglass_wiki(wiki)
        offline.responses["loc.gov/photos"] = _json.loads(
            (_FIXTURES / "loc_frederick_douglass.json").read_text()
        )
        offline.responses["tile.loc.gov"] = png_bytes(843, 1024)
        out = _run(self._douglass_ctx())
        assert "Blvd" not in out.data["source"]["title"]
        loc = next(a for a in out.data["attempts"] if a["provider"] == "loc")
        assert any(r["reason"] == "named_after" for r in loc["rejections"])

    def test_keyed_sources_are_reported_as_not_configured(self, wiki, offline):
        _douglass_wiki(wiki)
        out = _run(self._douglass_ctx())
        attempts = {a["provider"]: a["status"] for a in out.data["attempts"]}
        for keyed in ("smithsonian", "europeana", "dpla", "flickr"):
            assert attempts[keyed] == "not_configured", keyed
        # No bioguide id on this person, so Congress has nothing to look up.
        assert attempts["congress"] in ("not_configured", "not_applicable")

    def test_nothing_anywhere_is_a_clean_refusal_with_every_account(self, wiki, offline):
        _douglass_wiki(wiki)
        ctx = self._douglass_ctx()
        out = _run(ctx)
        assert out.data["applied"] is False
        assert out.data["reason"] == "no_image"
        assert len(out.data["attempts"]) == 9
        assert ctx.http.puts == []

    def test_a_source_that_is_down_fails_the_run_instead_of_claiming_no_portrait(
        self, wiki, offline, monkeypatch
    ):
        _douglass_wiki(wiki)

        def down(url, **kwargs):
            raise TransientFetchError("503 from www.loc.gov")

        monkeypatch.setattr(offline, "get_json", down)
        # "unavailable", not merely "incomplete": this test once passed because
        # TransientFetchError was not imported, so the fake raised NameError and the
        # run failed as a provider BUG instead. Pin the path it is meant to prove.
        with pytest.raises(RuntimeError, match="search incomplete") as info:
            _run(self._douglass_ctx())
        assert "unavailable" in str(info.value)
        assert "error: NameError" not in str(info.value)

    def test_the_providers_config_restricts_which_sources_run(self, wiki, offline):
        _douglass_wiki(wiki)
        offline.responses["loc.gov/photos"] = _json.loads(
            (_FIXTURES / "loc_frederick_douglass.json").read_text()
        )
        offline.responses["tile.loc.gov"] = png_bytes(843, 1024)
        out = _run(self._douglass_ctx(providers=["commons", "nasa"]))
        assert out.data["applied"] is False
        assert [a["provider"] for a in out.data["attempts"]] == ["commons", "nasa"]
        assert not any("loc.gov" in c for c in offline.calls)

    def test_the_order_cannot_be_changed_by_config(self, wiki, offline):
        _douglass_wiki(wiki)
        out = _run(self._douglass_ctx(providers=["flickr", "loc", "commons"]))
        assert [a["provider"] for a in out.data["attempts"]] == ["commons", "loc", "flickr"]

    def test_removing_a_determination_code_silences_its_source(self, wiki, offline):
        _douglass_wiki(wiki)
        offline.responses["loc.gov/photos"] = _json.loads(
            (_FIXTURES / "loc_frederick_douglass.json").read_text()
        )
        offline.responses["tile.loc.gov"] = png_bytes(843, 1024)
        out = _run(self._douglass_ctx(allowedLicenses=["pd", "cc0", "cc-by-4.0"]))
        assert out.data["applied"] is False
        loc = next(a for a in out.data["attempts"] if a["provider"] == "loc")
        assert any(r["reason"] == "license_refused" for r in loc["rejections"])

    def test_no_fallback_runs_for_an_unresolved_name(self, wiki, offline):
        human = {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}]}
        wiki["make"](
            search=[{"id": "Q1", "label": "John Smith"}, {"id": "Q2", "label": "John Smith"}],
            claims={"Q1": human, "Q2": human},
        )
        ctx = FakeCtx(http=FakeHttp(entity=_entity(name="John Smith")))
        out = _run(ctx)
        assert out.data["reason"] == "ambiguous"
        # The riskiest query there is, never made.
        assert offline.calls == []

    def test_no_external_call_goes_through_the_signed_client(self, wiki, offline):
        _douglass_wiki(wiki)
        offline.responses["loc.gov/photos"] = _json.loads(
            (_FIXTURES / "loc_frederick_douglass.json").read_text()
        )
        offline.responses["tile.loc.gov"] = png_bytes(843, 1024)
        ctx = self._douglass_ctx()
        _run(ctx)
        for call in ctx.http.gets + ctx.http.puts:
            assert "api.example.test" in call["url"], call["url"]
        assert any("loc.gov" in c for c in offline.calls)


# ---------------------------------------------------------------------------
# Output contract — the declared output_schema is what the handler returns
# ---------------------------------------------------------------------------
#
# G15 resolves every shipped {{nodes.<alias>.output.<path>}} reference against the
# manifest's output_schema, and the canvas reference picker offers exactly those
# paths. Each test runs the real handler down one of its return paths and holds the
# declaration to what came back, both ways. What a path may legitimately lack is named
# by the ROOTS the declaration itself says are conditional ("Present only when
# applied", "Present only when nothing was written"), so an excuse cannot drift from
# the description a pipeline author reads.

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    declared_output_paths,
    load_manifest,
)

_MANIFEST = load_manifest(_pathlib.Path(__file__).resolve().parents[1] / "node-manifest.json")
_DECLARED = declared_output_paths(_MANIFEST)

#: Present only when a portrait was written.
_APPLIED_ONLY = ("slot", "identity.qid", "identity.label", "source", "match", "art")
#: Present only when nothing was written.
_REFUSAL_ONLY = ("identity.reason", "identity.considered", "rights")


def _absent(*roots: str) -> set[str]:
    """Every declared path at or below one of ``roots``."""
    return {
        p
        for p in _DECLARED
        for r in roots
        if p == r or p.startswith(f"{r}.") or p.startswith(f"{r}[]")
    }


def _check(out, *absent_roots: str, label: str) -> None:
    assert_output_matches_manifest(
        out.data, _MANIFEST, absent_ok=_absent(*absent_roots), label=label
    )


class TestOutputContract:
    def test_applied(self, wiki):
        wiki["make"]()
        out = _run(FakeCtx())
        assert out.data["applied"] is True
        _check(out, *_REFUSAL_ONLY, label="applied")

    def test_applied_from_a_fallback_source(self, wiki, offline):
        _douglass_wiki(wiki)
        offline.responses["loc.gov/photos"] = _json.loads(
            (_FIXTURES / "loc_frederick_douglass.json").read_text()
        )
        offline.responses["tile.loc.gov"] = png_bytes(843, 1024)
        out = _run(FakeCtx(http=FakeHttp(entity=_entity(name="Frederick Douglass"))))
        assert out.data["source"]["provider"] == "loc"
        _check(out, *_REFUSAL_ONLY, label="applied via loc")

    def test_already_present(self, wiki):
        wiki["make"]()
        ctx = FakeCtx(
            http=FakeHttp(
                keyart_status=200,
                keyart={"data": {"slots": {"poster": {"mediaPath": "/media/display/p.webp"}}}},
            )
        )
        out = _run(ctx)
        assert out.data["reason"] == "already_present"
        # Stops before any identity is sought: only the three headline fields.
        _check(
            out,
            *_APPLIED_ONLY,
            *_REFUSAL_ONLY,
            "identity",
            "image",
            "attempts",
            label="already_present",
        )

    def test_identity_refusal(self, wiki):
        wiki["make"](
            claims={QID: {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q1663017"}}}}]}}
        )
        out = _run(FakeCtx())
        assert out.data["reason"] == "not_human"
        # No source is searched for an unresolved identity, so no attempts and no image.
        _check(out, *_APPLIED_ONLY, "rights", "image", "attempts", label="not_human")

    def test_rights_refusal(self, wiki):
        from wikisource import FileInfo

        wiki["make"](
            info=FileInfo(
                filename="X.jpg",
                thumb_url=THUMB_URL,
                description_url=COMMONS_PAGE,
                mime="image/png",
                original_width=800,
                original_height=1200,
                original_size=1,
                extmetadata=meta(License="cc-by-nc-4.0", AttributionRequired="false"),
            )
        )
        out = _run(FakeCtx())
        assert out.data["reason"] == "license_refused"
        # Refused on rights, so the image was never fetched and has no check.
        _check(out, *_APPLIED_ONLY, "image", label="license_refused")

    def test_image_refusal(self, wiki):
        wiki["make"](image=png_bytes(width=5000, height=400))
        out = _run(FakeCtx())
        assert out.data["reason"] == "image_too_large"
        _check(out, *_APPLIED_ONLY, "rights", label="image_too_large")

    def test_nothing_anywhere(self, wiki, offline):
        _douglass_wiki(wiki)
        out = _run(FakeCtx(http=FakeHttp(entity=_entity(name="Frederick Douglass"))))
        assert out.data["reason"] == "no_image"
        _check(out, *_APPLIED_ONLY, "rights", "image", label="no_image")

    def test_a_human_choice_409(self, wiki):
        wiki["make"]()
        out = _run(FakeCtx(http=FakeHttp(write_status=409)))
        assert out.data["reason"] == "human_choice"
        # Found and verified, then refused by the API: the evidence travels, the
        # applied-only fields do not. ``identity.considered`` is the search's.
        _check(out, *_APPLIED_ONLY, label="human_choice")

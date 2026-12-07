"""External-source client tests — transport, parsing and the host allowlist.

No network: the opener and sleep are injected. The cases here are the ones a live
run actually produced, including the host split that made the node look flaky.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
from io import BytesIO

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from wikisource import (  # noqa: E402
    DEFAULT_USER_AGENT,
    WikiClient,
    WikiTransportError,
)


class FakeBody:
    """Minimal response object supporting the context-manager read protocol."""

    def __init__(self, payload: bytes):
        self._buf = BytesIO(payload)

    def read(self, size=-1):
        return self._buf.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def opener_for(*responses):
    """An opener returning each response in turn, recording the requests seen."""
    seen: list = []
    remaining = list(responses)

    def opener(request, timeout=None):
        seen.append(request)
        item = remaining.pop(0) if remaining else responses[-1]
        if isinstance(item, Exception):
            raise item
        payload = item if isinstance(item, bytes) else json.dumps(item).encode()
        return FakeBody(payload)

    opener.seen = seen
    return opener


def http_error(code, retry_after=None):
    headers = {"Retry-After": str(retry_after)} if retry_after else {}
    return urllib.error.HTTPError("https://x/y", code, "err", headers, None)


class TestUserAgent:
    def test_a_descriptive_agent_is_sent(self):
        # Wikimedia blocks generic and absent agents, so this is functional.
        opener = opener_for({"search": []})
        WikiClient(opener=opener).search_people("x")
        assert opener.seen[0].get_header("User-agent") == DEFAULT_USER_AGENT

    def test_the_agent_is_overridable_for_a_contact_address(self):
        opener = opener_for({"search": []})
        WikiClient(opener=opener, user_agent="Mine/1.0 (me@example.test)").search_people("x")
        assert "me@example.test" in opener.seen[0].get_header("User-agent")

    def test_env_var_supplies_the_agent(self, monkeypatch):
        monkeypatch.setenv("WIKI_USER_AGENT", "FromEnv/2.0 (ops@example.test)")
        assert "FromEnv" in WikiClient().user_agent

    def test_identity_encoding_is_requested(self):
        # Keeps the response byte ceiling meaningful; a gzipped body would be
        # counted compressed.
        opener = opener_for({"search": []})
        WikiClient(opener=opener).search_people("x")
        assert opener.seen[0].get_header("Accept-encoding") == "identity"


class TestRetries:
    def test_429_is_retried_then_succeeds(self):
        # Observed live after a handful of sequential requests.
        opener = opener_for(http_error(429), {"search": [{"id": "Q1"}]})
        slept: list = []
        client = WikiClient(opener=opener, sleep=slept.append)
        assert client.search_people("x")[0]["id"] == "Q1"
        assert len(slept) == 1

    def test_retry_after_is_honoured(self):
        opener = opener_for(http_error(429, retry_after=7), {"search": []})
        slept: list = []
        WikiClient(opener=opener, sleep=slept.append).search_people("x")
        assert slept == [7.0]

    def test_an_absurd_retry_after_is_capped(self):
        # A server asking us to sleep past the Lambda timeout is better handled by
        # failing than by being killed mid-sleep.
        opener = opener_for(http_error(429, retry_after=9999), {"search": []})
        slept: list = []
        WikiClient(opener=opener, sleep=slept.append).search_people("x")
        assert slept == [30.0]

    def test_5xx_is_retried(self):
        opener = opener_for(http_error(503), {"search": []})
        slept: list = []
        WikiClient(opener=opener, sleep=slept.append).search_people("x")
        assert len(slept) == 1

    def test_a_4xx_that_is_not_429_is_not_retried(self):
        # e.g. 400 "Use thumbnail sizes listed on ..." — retrying cannot help.
        opener = opener_for(http_error(400))
        slept: list = []
        with pytest.raises(WikiTransportError, match="HTTP 400"):
            WikiClient(opener=opener, sleep=slept.append).search_people("x")
        assert slept == []

    def test_exhausting_retries_raises_rather_than_returning_empty(self):
        # Reporting a rate-limited lookup as "no portrait exists" would be a lie
        # that looks like a clean result.
        opener = opener_for(http_error(429), http_error(429), http_error(429), http_error(429))
        with pytest.raises(WikiTransportError, match="unreachable"):
            WikiClient(opener=opener, sleep=lambda _: None, max_retries=3).search_people("x")

    def test_a_mediawiki_api_error_is_surfaced(self):
        # Not a 4xx at the HTTP layer, so it must be checked for explicitly.
        opener = opener_for({"error": {"code": "badvalue"}})
        with pytest.raises(WikiTransportError, match="badvalue"):
            WikiClient(opener=opener).search_people("x")

    def test_non_json_is_surfaced(self):
        opener = opener_for(b"<html>502 Bad Gateway</html>")
        with pytest.raises(WikiTransportError, match="non-JSON"):
            WikiClient(opener=opener).search_people("x")


class TestImageHostAllowlist:
    """The split that made the node look flaky on a live run."""

    def test_the_thumbnail_host_is_permitted(self):
        # Wikimedia serves SCALED derivatives from thumb.wikimedia.org. With only
        # `upload` allowlisted, every image smaller than its original was refused —
        # Ada Lovelace, Grace Hopper and Yann LeCun all failed while Alan Turing
        # passed, because his original is below the requested width.
        opener = opener_for(b"\x89PNG\r\n\x1a\n")
        got = WikiClient(opener=opener).fetch_image(
            "https://thumb.wikimedia.org/wikipedia/commons/thumb/8/87/A.jpg/960px-A.jpg"
        )
        assert got.startswith(b"\x89PNG")

    def test_the_upload_host_is_permitted(self):
        # Originals come from here, which is what a request at or above the
        # original's width returns.
        opener = opener_for(b"\x89PNG\r\n\x1a\n")
        assert WikiClient(opener=opener).fetch_image(
            "https://upload.wikimedia.org/wikipedia/commons/6/66/A.jpg"
        )

    def test_utm_query_parameters_do_not_break_the_check(self):
        # The API appends its own analytics parameters to the URL it hands back.
        opener = opener_for(b"\x89PNG\r\n\x1a\n")
        assert WikiClient(opener=opener).fetch_image(
            "https://thumb.wikimedia.org/x/960px-A.jpg?utm_source=commons.wikimedia.org"
        )

    def test_another_host_is_refused(self):
        # Without this, a compromised or spoofed API response turns the node into
        # an SSRF vector against anything its role can reach.
        with pytest.raises(WikiTransportError, match="refusing to fetch"):
            WikiClient(opener=opener_for(b"x")).fetch_image("https://evil.example/pic.jpg")

    def test_a_link_local_address_is_refused(self):
        with pytest.raises(WikiTransportError, match="refusing to fetch"):
            WikiClient(opener=opener_for(b"x")).fetch_image(
                "http://169.254.169.254/latest/meta-data/"
            )

    def test_plain_http_is_refused_even_on_an_allowed_host(self):
        with pytest.raises(WikiTransportError, match="refusing to fetch"):
            WikiClient(opener=opener_for(b"x")).fetch_image(
                "http://upload.wikimedia.org/wikipedia/commons/6/66/A.jpg"
            )

    def test_a_lookalike_host_is_refused(self):
        with pytest.raises(WikiTransportError, match="refusing to fetch"):
            WikiClient(opener=opener_for(b"x")).fetch_image(
                "https://upload.wikimedia.org.evil.example/A.jpg"
            )


class TestResponseCeiling:
    def test_an_oversized_body_is_refused(self):
        opener = opener_for(b"\x00" * (9 * 1024 * 1024))
        with pytest.raises(WikiTransportError, match="exceeded"):
            WikiClient(opener=opener).fetch_image(
                "https://upload.wikimedia.org/wikipedia/commons/6/66/A.jpg"
            )


class TestParsing:
    def test_file_info_reads_the_thumb_url_and_metadata(self):
        payload = {
            "query": {
                "pages": {
                    "-1": {
                        "imageinfo": [
                            {
                                "thumburl": "https://thumb.wikimedia.org/x/960px-A.jpg",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:A.jpg",
                                "url": "https://upload.wikimedia.org/x/A.jpg",
                                "mime": "image/jpeg",
                                "width": 2400,
                                "height": 3000,
                                "size": 1600,
                                "extmetadata": {"License": {"value": "pd"}},
                            }
                        ]
                    }
                }
            }
        }
        info = WikiClient(opener=opener_for(payload)).file_info("A.jpg")
        assert info.thumb_url.startswith("https://thumb.")
        assert info.extmetadata["License"]["value"] == "pd"
        assert info.original_width == 2400

    def test_a_missing_file_returns_none(self):
        payload = {"query": {"pages": {"-1": {"missing": ""}}}}
        assert WikiClient(opener=opener_for(payload)).file_info("Nope.jpg") is None

    def test_file_info_by_pageid_queries_by_page_id(self):
        payload = {
            "query": {
                "pages": {
                    "140844521": {
                        "title": "File:Porträt von Nora Hallstrom 2023 (cropped).jpg",
                        "imageinfo": [
                            {
                                "url": "https://upload.wikimedia.org/x/F.jpg",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:F.jpg",
                                "mime": "image/jpeg",
                                "extmetadata": {"License": {"value": "cc-by-sa-4.0"}},
                            }
                        ],
                    }
                }
            }
        }
        opener = opener_for(payload)
        info = WikiClient(opener=opener).file_info_by_pageid("140844521")
        assert "pageids=140844521" in opener.seen[0].full_url
        assert info.filename == "Porträt von Nora Hallstrom 2023 (cropped).jpg"
        assert info.extmetadata["License"]["value"] == "cc-by-sa-4.0"

    def test_file_info_by_pageid_refuses_a_non_numeric_id(self):
        opener = opener_for({"query": {"pages": {}}})
        assert WikiClient(opener=opener).file_info_by_pageid("1|2") is None
        assert opener.seen == []

    def test_underscores_in_a_filename_are_normalised(self):
        opener = opener_for({"query": {"pages": {}}})
        WikiClient(opener=opener).file_info("Ada_Lovelace.jpg")
        assert "Ada+Lovelace.jpg" in opener.seen[0].full_url

    def test_the_original_url_is_used_when_there_is_no_thumb(self):
        payload = {
            "query": {
                "pages": {
                    "-1": {
                        "imageinfo": [
                            {
                                "url": "https://upload.wikimedia.org/x/A.jpg",
                                "descriptionurl": "https://commons.wikimedia.org/wiki/File:A.jpg",
                                "mime": "image/jpeg",
                                "width": 100,
                                "height": 100,
                                "size": 10,
                            }
                        ]
                    }
                }
            }
        }
        info = WikiClient(opener=opener_for(payload)).file_info("A.jpg")
        assert info.thumb_url.startswith("https://upload.")

    def test_an_empty_search_term_makes_no_request(self):
        opener = opener_for({"search": []})
        assert WikiClient(opener=opener).search_people("   ") == []
        assert opener.seen == []

    def test_claims_are_batched_into_one_request(self):
        # 50 ids per request is the API ceiling; batching keeps a five-candidate
        # disambiguation to two requests instead of six.
        opener = opener_for({"entities": {"Q1": {"claims": {}}, "Q2": {"claims": {}}}})
        WikiClient(opener=opener).claims_for(["Q1", "Q2", "Q1"])
        assert len(opener.seen) == 1
        assert "Q1%7CQ2" in opener.seen[0].full_url

    def test_no_qids_makes_no_request(self):
        opener = opener_for({})
        assert WikiClient(opener=opener).claims_for([]) == {}
        assert opener.seen == []

    def test_labels_and_aliases_are_read(self):
        payload = {
            "entities": {
                "Q1": {
                    "labels": {"en": {"value": "Stella Garnier"}},
                    "aliases": {"en": [{"value": "Lady Zora"}]},
                }
            }
        }
        label, aliases = WikiClient(opener=opener_for(payload)).labels_for("Q1")
        assert label == "Stella Garnier"
        assert aliases == ("Lady Zora",)

    def test_the_default_for_all_languages_label_is_used_when_en_has_none(self):
        # Q7186 (Marie Curie) as Wikidata serves it now: a `mul` label, no `en` one.
        payload = {
            "entities": {
                "Q7186": {
                    "labels": {"mul": {"language": "mul", "value": "Marie Curie"}},
                    "aliases": {
                        "en": [{"value": "Maria Skłodowska-Curie"}],
                        "mul": [
                            {"value": "Marie Skłodowska Curie"},
                            {"value": "Maria Skłodowska-Curie"},
                        ],
                    },
                }
            }
        }
        opener = opener_for(payload)
        label, aliases = WikiClient(opener=opener).labels_for("Q7186")
        assert label == "Marie Curie"
        assert aliases == ("Maria Skłodowska-Curie", "Marie Skłodowska Curie")
        assert "languages=en%7Cmul" in opener.seen[0].full_url

    def test_an_en_label_wins_over_mul(self):
        payload = {
            "entities": {
                "Q1": {
                    "labels": {
                        "en": {"value": "Stella Garnier"},
                        "mul": {"value": "Stefani Joanne Angelina Garnier"},
                    }
                }
            }
        }
        label, _ = WikiClient(opener=opener_for(payload)).labels_for("Q1")
        assert label == "Stella Garnier"

    def test_thumb_width_is_clamped(self):
        opener = opener_for({"query": {"pages": {}}})
        WikiClient(opener=opener).file_info("A.jpg", thumb_width=99999)
        assert "iiurlwidth=4096" in opener.seen[0].full_url

    def test_search_limit_is_clamped(self):
        opener = opener_for({"search": []})
        WikiClient(opener=opener).search_people("x", limit=500)
        assert "limit=20" in opener.seen[0].full_url

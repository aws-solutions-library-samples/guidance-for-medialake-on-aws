"""Landing-page verification: an aggregator's licence claim, checked at the source.

The fetch policy these pages are read under (https only, public addresses, bounded
redirects, byte caps) is the node middleware's ``ctx.external_http`` and is tested in
the layer (``layers/node-middleware-python/tests/test_external_http.py``); so is the
credential handling that used to live beside it.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from medialake_node_core.external_http import Response  # noqa: E402
from node_middleware import FetchRefusedError, TransientFetchError  # noqa: E402
from verify import (  # noqa: E402
    REASON_LANDING_BLOCKED,
    REASON_LANDING_UNREACHABLE,
    REASON_RIGHTS_DISAGREE,
    verify_landing,
)


class FakePageFetcher:
    def __init__(self, status=200, body=b"", raise_with=None):
        self.status, self.body, self.raise_with = status, body, raise_with

    def get(self, url, **kwargs):
        if self.raise_with:
            raise self.raise_with
        return Response(self.status, url, self.body)


class TestVerifyLanding:
    FLICKR = "https://www.flickr.com/photos/51035608727@N01/2236111019"

    def test_a_page_linking_the_same_licence_agrees(self):
        page = b'<a href="https://creativecommons.org/licenses/by-sa/2.0/">Some rights reserved</a>'
        v = verify_landing(
            landing_url=self.FLICKR, license_code="cc-by-sa-2.0", fetcher=FakePageFetcher(body=page)
        )
        assert v.ok and v.method == "landing-page" and v.checked_at

    def test_a_page_linking_a_different_licence_disagrees(self):
        page = b'<a href="https://creativecommons.org/licenses/by-nc/2.0/">x</a>'
        v = verify_landing(
            landing_url=self.FLICKR, license_code="cc-by-sa-2.0", fetcher=FakePageFetcher(body=page)
        )
        assert not v.ok and v.reason == REASON_RIGHTS_DISAGREE

    def test_a_rights_uri_in_embedded_json_agrees(self):
        # CONTENTdm's record viewer, captured live: the item's metadata is JSON in
        # the page, so the URI's slashes arrive escaped.
        page = (
            b'{"key":"standa","label":"Standardized Rights Statement",'
            b'"value":"http:\\/\\/rightsstatements.org\\/vocab\\/NoC-US\\/1.0\\/"}'
        )
        v = verify_landing(
            landing_url="https://cplorg.contentdm.oclc.org/digital/collection/p4014coll10/id/14",
            license_code="no-copyright-us",
            fetcher=FakePageFetcher(body=page),
        )
        assert v.ok

    def test_an_escaped_different_licence_still_disagrees(self):
        page = b'"value":"http:\\/\\/rightsstatements.org\\/vocab\\/InC\\/1.0\\/"'
        v = verify_landing(
            landing_url="https://cplorg.contentdm.oclc.org/digital/collection/p4014coll10/id/14",
            license_code="no-copyright-us",
            fetcher=FakePageFetcher(body=page),
        )
        assert not v.ok and v.reason == REASON_RIGHTS_DISAGREE

    def test_an_unreachable_page_is_a_refusal_not_a_pass(self):
        v = verify_landing(
            landing_url=self.FLICKR,
            license_code="cc-by-sa-2.0",
            fetcher=FakePageFetcher(status=404),
        )
        assert not v.ok and v.reason == REASON_LANDING_UNREACHABLE

    def test_a_down_page_is_transient(self):
        v = verify_landing(
            landing_url=self.FLICKR,
            license_code="cc-by-sa-2.0",
            fetcher=FakePageFetcher(raise_with=TransientFetchError("down")),
        )
        assert not v.ok and v.transient

    def test_a_refused_url_is_not_transient(self):
        v = verify_landing(
            landing_url=self.FLICKR,
            license_code="cc-by-sa-2.0",
            fetcher=FakePageFetcher(raise_with=FetchRefusedError("private")),
        )
        assert not v.ok and not v.transient

    def test_a_code_no_page_could_confirm_is_refused(self):
        v = verify_landing(
            landing_url=self.FLICKR,
            license_code="us-government-work",
            fetcher=FakePageFetcher(body=b"anything"),
        )
        assert not v.ok

    def test_a_commons_landing_uses_the_rights_record_itself(self):
        class Wiki:
            def file_info(self, name):
                from wikisource import FileInfo

                return FileInfo(
                    filename=name,
                    thumb_url="t",
                    description_url="d",
                    mime="image/jpeg",
                    original_width=1,
                    original_height=1,
                    original_size=1,
                    extmetadata={"License": {"value": "cc-by-sa-3.0"}},
                )

        v = verify_landing(
            landing_url="https://commons.wikimedia.org/wiki/File:Linus_Torvalds.jpg",
            license_code="cc-by-sa-3.0",
            fetcher=FakePageFetcher(raise_with=AssertionError),
            wiki=Wiki(),
        )
        assert v.ok and v.method == "commons-api"
        assert v.authoritative_rights is not None

    def test_a_commons_record_refused_on_its_own_terms_is_refused_here(self):
        class Wiki:
            def file_info(self, name):
                from wikisource import FileInfo

                return FileInfo(
                    filename=name,
                    thumb_url="t",
                    description_url="d",
                    mime="image/jpeg",
                    original_width=1,
                    original_height=1,
                    original_size=1,
                    extmetadata={
                        "License": {"value": "cc-by-sa-4.0"},
                        "Restrictions": {"value": "personality"},
                    },
                )

        v = verify_landing(
            landing_url="https://commons.wikimedia.org/wiki/File:Rolf_Veldkamp.jpg",
            license_code="cc-by-sa-4.0",
            fetcher=FakePageFetcher(raise_with=AssertionError),
            wiki=Wiki(),
        )
        assert not v.ok
        assert v.reason == "restricted"
        assert not v.transient

    def _recording_wiki(self, extmetadata):
        calls = []

        class Wiki:
            def _info(self, name):
                from wikisource import FileInfo

                return FileInfo(
                    filename=name,
                    thumb_url="t",
                    description_url="d",
                    mime="image/jpeg",
                    original_width=1,
                    original_height=1,
                    original_size=1,
                    extmetadata=extmetadata,
                )

            def file_info(self, name):
                calls.append(("title", name))
                return self._info(name)

            def file_info_by_pageid(self, pageid):
                calls.append(("pageid", pageid))
                return self._info(f"page-{pageid}")

        return Wiki(), calls

    def test_openverses_curid_form_is_read_through_the_api(self):
        # Live Openverse landing for Nora Hallstrom's portrait. The HTML page links the
        # CC deed whatever the Restrictions field says, so it must never be scraped.
        wiki, calls = self._recording_wiki(
            {"License": {"value": "cc-by-sa-4.0"}, "Restrictions": {"value": "personality"}}
        )
        v = verify_landing(
            landing_url="https://commons.wikimedia.org/w/index.php?curid=140844521",
            license_code="cc-by-sa-4.0",
            fetcher=FakePageFetcher(raise_with=AssertionError),
            wiki=wiki,
        )
        assert calls == [("pageid", "140844521")]
        assert not v.ok and v.reason == "restricted" and v.method == "commons-api"

    def test_the_index_php_title_form_is_read_through_the_api(self):
        wiki, calls = self._recording_wiki({"License": {"value": "cc-by-4.0"}})
        v = verify_landing(
            landing_url="https://commons.wikimedia.org/w/index.php?title=File:A_b.jpg",
            license_code="cc-by-4.0",
            fetcher=FakePageFetcher(raise_with=AssertionError),
            wiki=wiki,
        )
        assert calls == [("title", "A_b.jpg")]
        assert v.ok

    @pytest.mark.parametrize(
        "url",
        [
            "https://commons.wikimedia.org/wiki/Category:Portraits",
            "https://commons.wikimedia.org/w/index.php?search=hallstrom",
        ],
    )
    def test_a_commons_page_that_is_not_a_file_is_refused_not_scraped(self, url):
        wiki, calls = self._recording_wiki({"License": {"value": "cc-by-4.0"}})
        v = verify_landing(
            landing_url=url,
            license_code="cc-by-4.0",
            fetcher=FakePageFetcher(raise_with=AssertionError),
            wiki=wiki,
        )
        assert not v.ok and calls == []

    def test_a_commons_landing_with_no_api_client_is_refused_not_scraped(self):
        v = verify_landing(
            landing_url="https://commons.wikimedia.org/wiki/File:A.jpg",
            license_code="cc-by-4.0",
            fetcher=FakePageFetcher(raise_with=AssertionError),
            wiki=None,
        )
        assert not v.ok


class TestBotWalls:
    """A challenge page is not the record, so it can neither confirm nor contradict."""

    NYPL = "https://digitalcollections.nypl.org/items/2d51fbe0-c6d9-012f-c3ea-58d385a7bc34"
    INCAPSULA = (
        b'<html><head><META NAME="ROBOTS" CONTENT="NOINDEX, NOFOLLOW"></head><body>'
        b'<iframe id="main-iframe" src="/_Incapsula_Resource?SWUDNSAI=31">Request unsuccessful. '
        b"Incapsula incident ID: 1</iframe></body></html>"
    )

    def test_an_incapsula_challenge_is_blocked_not_a_disagreement(self):
        v = verify_landing(
            landing_url=self.NYPL,
            license_code="no-copyright-us",
            fetcher=FakePageFetcher(body=self.INCAPSULA),
        )
        assert (v.ok, v.reason, v.transient) == (False, REASON_LANDING_BLOCKED, False)

    @pytest.mark.parametrize("status", [401, 403, 429])
    def test_a_refusing_status_is_blocked(self, status):
        v = verify_landing(
            landing_url=self.NYPL,
            license_code="no-copyright-us",
            fetcher=FakePageFetcher(status=status),
        )
        assert v.reason == REASON_LANDING_BLOCKED

    def test_a_404_is_still_unreachable(self):
        v = verify_landing(
            landing_url=self.NYPL,
            license_code="no-copyright-us",
            fetcher=FakePageFetcher(status=404),
        )
        assert v.reason == REASON_LANDING_UNREACHABLE

    def test_a_real_page_that_links_the_licence_still_agrees_despite_a_marker(self):
        page = (
            b'<a href="http://rightsstatements.org/vocab/NoC-US/1.0/">No Copyright - US</a>'
            b'<script src="/cdn-cgi/challenge-platform/scripts/x.js"></script>'
        )
        v = verify_landing(
            landing_url=self.NYPL,
            license_code="no-copyright-us",
            fetcher=FakePageFetcher(body=page),
        )
        assert v.ok

"""Every provider against a real (or, for DPLA and Flickr, documented) response.

Fixtures under ``fixtures/`` were captured from the live services and trimmed; each
carries a ``_fixture_note`` saying where it came from. The assertions check both the
provider's parsing AND what the shared gates then decide, because a parser that
yields a well-formed candidate for a street named after someone is only half right.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from matching import Subject, evaluate_match  # noqa: E402
from node_middleware import TransientFetchError  # noqa: E402
from providers import PROVIDER_ORDER, all_providers  # noqa: E402
from providers.authority import heading_matches, sitter_matches  # noqa: E402
from providers.base import (  # noqa: E402
    VERIFY_FIRST_PARTY,
    VERIFY_LANDING,
    ProviderAuthError,
    ProviderContext,
)
from providers.flickr import license_codes_by_id  # noqa: E402
from providers.openverse import openverse_license_filter  # noqa: E402
from rights import DEFAULT_ALLOWED_LICENSES, evaluate_candidate_rights  # noqa: E402

FIXTURES = pathlib.Path(__file__).parent / "fixtures"

DOUGLASS = Subject(
    qid="Q215562",
    label="Frederick Douglass",
    description="American abolitionist, writer and statesman",
    birth_year=1818,
    death_year=1895,
)
RIDE = Subject(
    qid="Q228786",
    label="Sally Ride",
    description="American physicist and astronaut",
    birth_year=1951,
    death_year=2012,
)
CURIE = Subject(
    qid="Q7186",
    label="Marie Curie",
    description="Polish-French physicist and chemist (1867–1934)",
    birth_year=1867,
    death_year=1934,
)
TORVALDS = Subject(
    qid="Q34253",
    label="Linus Torvalds",
    description="Finnish-American software engineer, creator of Linux",
    birth_year=1969,
)


def load(name):
    return json.loads((FIXTURES / name).read_text())


class RecordingFetcher:
    """Returns canned JSON and records every request, including headers."""

    def __init__(self, *payloads, status=200):
        self.payloads = list(payloads)
        self.status = status
        self.calls: list[dict] = []

    def get_json(self, url, params=None, headers=None, auth=None, **kwargs):
        self.calls.append(
            {
                "url": url,
                "params": dict(params or {}),
                "headers": dict(headers or {}),
                "auth": auth,
            }
        )
        payload = self.payloads.pop(0) if len(self.payloads) > 1 else self.payloads[0]
        return self.status, (payload if 200 <= self.status < 300 else None)

    def remaining(self):
        return None


#: Stands in for the ``Auth`` a provider builds from its credential. Providers pass it
#: through untouched as ``auth=``; the middleware places the key (tests/test_external_http
#: in the layer covers that), so no test here ever sees a key value.
AUTH = object()


def ctx_for(fetcher, auth=AUTH, **kwargs):
    return ProviderContext(
        fetcher=fetcher, auth=auth, allowed_licenses=DEFAULT_ALLOWED_LICENSES, **kwargs
    )


class FakeCredential:
    """Records where a provider asks for its key to go."""

    def as_header(self, name, prefix=""):
        return ("header", name)

    def as_query(self, param):
        return ("query", param)


def verdicts(subject, candidates):
    """(accepted?, reason) for each candidate, through BOTH shared gates."""
    out = []
    for c in candidates:
        match = evaluate_match(subject, c.text())
        if not match.accepted:
            out.append((False, match.reason, c.title))
            continue
        rights = evaluate_candidate_rights(
            license_code=c.license_code,
            license_url=c.license_url,
            creator_name=c.creator_name,
            credit_line=c.credit_line,
            source_page_url=c.source_page_url,
            restrictions=c.restrictions,
            rights_statement=c.rights_statement,
            allowed_licenses=DEFAULT_ALLOWED_LICENSES,
        )
        out.append((rights.allowed, rights.reason if not rights.allowed else "ok", c.title))
    return out


PROVIDERS = all_providers()


class TestRegistry:
    def test_order_puts_first_party_sources_before_aggregators(self):
        assert PROVIDER_ORDER == (
            "commons",
            "congress",
            "smithsonian",
            "loc",
            "nasa",
            "europeana",
            "openverse",
            "dpla",
            "flickr",
        )

    def test_tmdb_is_deliberately_absent(self):
        assert "tmdb" not in PROVIDER_ORDER

    def test_keyed_providers_name_their_integration_field(self):
        keyed = {p.id: p.key_field for p in PROVIDERS.values() if p.key_field}
        assert keyed == {
            "congress": "congressIntegration",
            "smithsonian": "smithsonianIntegration",
            "europeana": "europeanaIntegration",
            "dpla": "dplaIntegration",
            "flickr": "flickrIntegration",
        }


class TestLibraryOfCongress:
    """Live: real portraits mixed with streets, quotations, restricted prints."""

    def search(self):
        return PROVIDERS["loc"].search(
            DOUGLASS, ctx_for(RecordingFetcher(load("loc_frederick_douglass.json")), auth=None)
        )

    def test_only_the_real_portraits_survive_both_gates(self):
        accepted = [t for ok, _, t in verdicts(DOUGLASS, self.search()) if ok]
        assert accepted == ["Frederick Douglass", "[Frederick Douglass]"]

    def test_streets_are_refused_by_identity(self):
        reasons = {t: r for _, r, t in verdicts(DOUGLASS, self.search())}
        assert reasons["2074 Frederick Douglass Blvd., Harlem, 2014"] == "named_after"

    def test_restricted_prints_carry_no_licence(self):
        restricted = [c for c in self.search() if c.restrictions]
        assert restricted and all(c.license_code is None for c in restricted)

    def test_no_known_restrictions_maps_to_the_determination_code(self):
        portrait = next(c for c in self.search() if c.license_code)
        assert portrait.license_code == "no-known-copyright"
        assert portrait.rights_statement.startswith("No known restrictions on publication")

    def test_subject_heading_with_life_years_is_an_authority_match(self):
        portrait = next(c for c in self.search() if c.license_code)
        assert portrait.authority_match
        assert "1818-1895" in portrait.authority_evidence

    def test_quotation_subdivision_is_not_an_authority_match(self):
        quote = next(c for c in self.search() if c.title.startswith("If there is no struggle"))
        assert not quote.authority_match

    def test_largest_rendition_first_and_fragments_stripped(self):
        portrait = next(c for c in self.search() if c.license_code)
        assert portrait.image_urls[0].endswith("v.jpg")
        assert all("#" not in u for u in portrait.image_urls)

    def test_is_first_party_and_keyless(self):
        assert PROVIDERS["loc"].key_field is None
        assert all(c.verification == VERIFY_FIRST_PARTY for c in self.search())

    def test_asks_for_images_only(self):
        fetcher = RecordingFetcher(load("loc_frederick_douglass.json"))
        PROVIDERS["loc"].search(DOUGLASS, ctx_for(fetcher, auth=None))
        assert fetcher.calls[0]["params"]["fa"] == "online-format:image"


class TestSmithsonian:
    def search(self, fetcher=None):
        fetcher = fetcher or RecordingFetcher(load("smithsonian_frederick_douglass.json"))
        return PROVIDERS["smithsonian"].search(DOUGLASS, ctx_for(fetcher))

    def test_cc0_npg_portraits_are_accepted(self):
        assert all(ok for ok, _, _ in verdicts(DOUGLASS, self.search()))

    def test_sitter_role_is_an_authority_match(self):
        assert all(c.authority_match for c in self.search())
        assert "Sitter" in self.search()[0].authority_evidence

    def test_artist_role_never_counts(self):
        # A work BY the person is not a portrait OF them.
        assert not sitter_matches(DOUGLASS, "George Kendall Warren, 1834 - 29 Nov 1884")

    def test_scaled_delivery_urls(self):
        urls = self.search()[0].image_urls
        assert urls[0].endswith("&max=1200") and urls[1].endswith("&max=800")

    def test_creator_has_life_dates_stripped(self):
        assert self.search()[0].creator_name == "George Kendall Warren"

    def test_key_travels_in_a_header_not_the_url(self):
        fetcher = RecordingFetcher(load("smithsonian_frederick_douglass.json"))
        self.search(fetcher)
        call = fetcher.calls[0]
        assert call["auth"] is AUTH
        assert call["headers"] == {}
        assert PROVIDERS["smithsonian"].auth_for(FakeCredential()) == ("header", "X-Api-Key")

    def test_a_non_cc0_media_file_gets_no_licence(self):
        data = load("smithsonian_frederick_douglass.json")
        media = data["response"]["rows"][0]["content"]["descriptiveNonRepeating"]
        media["online_media"]["media"][0]["usage"]["access"] = "Usage conditions apply"
        (first, *_) = self.search(RecordingFetcher(data))
        assert first.license_code is None

    def test_markup_in_a_title_is_flattened(self):
        # Live NMAAHC record: title "<I>Frederick Douglass</I>".
        data = load("smithsonian_frederick_douglass.json")
        data["response"]["rows"][0]["title"] = "<I>Frederick Douglass</I>"
        (first, *_) = self.search(RecordingFetcher(data))
        assert first.title == "Frederick Douglass"

    def test_the_sitter_years_must_be_the_subjects_real_ones(self):
        # The live failure this guards: reading Wikidata's first-listed (normal-rank)
        # birth year, 1817, instead of the preferred 1818 made every NPG record fail
        # the sitter's "Feb 1818" and be refused. With the right year they match.
        wrong = Subject(qid="Q215562", label="Frederick Douglass", birth_year=1817)
        assert not any(
            c.authority_match
            for c in PROVIDERS["smithsonian"].search(
                wrong, ctx_for(RecordingFetcher(load("smithsonian_frederick_douglass.json")))
            )
        )

    def test_a_refused_key_is_an_auth_error(self):
        with pytest.raises(ProviderAuthError):
            self.search(RecordingFetcher({}, status=403))


class TestNasa:
    def search(self):
        return PROVIDERS["nasa"].search(
            RIDE, ctx_for(RecordingFetcher(load("nasa_sally_ride.json")), auth=None)
        )

    def test_only_her_own_portrait_survives(self):
        accepted = [t for ok, _, t in verdicts(RIDE, self.search()) if ok]
        assert accepted == ["Portrait - Ride, Sally K."]

    def test_asks_for_the_portrait_before_the_bare_name(self):
        # Live, the bare name's first page is eleven "Sally Ride Tribute" podium
        # photos and not one of her; the portrait query is what surfaces S84-37256.
        tribute_page = {
            "collection": {
                "items": [
                    item
                    for item in load("nasa_sally_ride.json")["collection"]["items"]
                    if item["data"][0]["title"] == "Sally Ride Tribute"
                ]
            }
        }
        fetcher = RecordingFetcher(load("nasa_sally_ride.json"), tribute_page)
        found = PROVIDERS["nasa"].search(RIDE, ctx_for(fetcher, auth=None))
        assert [c["params"]["q"] for c in fetcher.calls] == ["Sally Ride portrait", "Sally Ride"]
        ids = [c.provider_asset_id for c in found]
        assert ids[0] == "S84-37256"
        assert len(ids) == len(set(ids)), "a hit returned by both queries is kept once"

    def test_stops_asking_once_the_page_is_full(self):
        fetcher = RecordingFetcher(load("nasa_sally_ride.json"))
        found = PROVIDERS["nasa"].search(RIDE, ctx_for(fetcher, auth=None, max_results=2))
        assert len(found) == 2
        assert len(fetcher.calls) == 1

    def test_the_tribute_after_her_death_is_refused(self):
        reasons = {t: r for _, r, t in verdicts(RIDE, self.search())}
        assert reasons["Sally Ride Tribute"] in ("named_after", "after_death")

    def test_scaled_renditions_only(self):
        for c in self.search():
            assert all(("~medium" in u or "~small" in u) for u in c.image_urls)
            assert not any("~orig" in u for u in c.image_urls)

    def test_government_work_with_the_guidelines_url(self):
        c = self.search()[0]
        assert c.license_code == "us-government-work"
        assert c.license_url.startswith("https://www.nasa.gov/")

    def test_a_third_party_credit_is_a_restriction(self):
        data = load("nasa_sally_ride.json")
        data["collection"]["items"][0]["data"][0]["description"] += " (c) 1984 Getty Images"
        c = PROVIDERS["nasa"].search(RIDE, ctx_for(RecordingFetcher(data), auth=None))[0]
        assert c.restrictions
        assert not evaluate_candidate_rights(
            license_code=c.license_code,
            restrictions=c.restrictions,
            source_page_url=c.source_page_url,
        ).allowed


class TestEuropeana:
    def search(self, fetcher=None):
        fetcher = fetcher or RecordingFetcher(load("europeana_marie_curie.json"))
        return PROVIDERS["europeana"].search(CURIE, ctx_for(fetcher))

    def test_nothing_survives_this_real_result_page(self):
        # The rose, two group portraits, and two genuine portraits whose CC BY
        # licence cannot be honoured because no creator is recorded.
        assert not [t for ok, _, t in verdicts(CURIE, self.search()) if ok]

    def test_why_each_one_was_refused(self):
        reasons = [r for _, r, _ in verdicts(CURIE, self.search())]
        assert reasons.count("group_image") == 2
        assert reasons.count("credit_incomplete") == 2
        assert reasons.count("named_after") == 1

    def test_edm_rights_are_normalized(self):
        assert {c.license_code for c in self.search()} == {"cc-by-4.0", "cc-by-sa-3.0"}

    def test_tracking_parameters_are_stripped_from_the_source_page(self):
        assert all("utm_" not in c.source_page_url for c in self.search())

    def test_searches_titles_with_open_reusability(self):
        fetcher = RecordingFetcher(load("europeana_marie_curie.json"))
        self.search(fetcher)
        params = fetcher.calls[0]["params"]
        assert params["query"] == 'title:"Marie Curie"'
        assert params["reusability"] == "open"
        assert fetcher.calls[0]["auth"] is AUTH
        assert PROVIDERS["europeana"].auth_for(FakeCredential()) == ("header", "X-Api-Key")
        assert "wskey" not in params


class TestOpenverse:
    def search(self, fetcher=None):
        fetcher = fetcher or RecordingFetcher(load("openverse_linus_torvalds.json"))
        return PROVIDERS["openverse"].search(TORVALDS, ctx_for(fetcher, auth=None))

    def test_every_result_needs_landing_verification(self):
        assert all(c.verification == VERIFY_LANDING for c in self.search())

    def test_the_auditorium_and_the_beard_are_refused(self):
        reasons = {t: r for _, r, t in verdicts(TORVALDS, self.search())}
        assert reasons["Linus Torvalds Auditorium, University of Helsinki"] == "named_after"
        assert reasons["Linus Torvalds Shaves Bdale Garbee's beard for charity"] == ("group_image")

    def test_licence_version_is_part_of_the_code(self):
        assert {c.license_code for c in self.search()} <= {
            "cc-by-sa-2.0",
            "cc-by-sa-3.0",
            "cc-by-sa-4.0",
            "cc-by-2.0",
        }

    def test_original_then_openverse_thumbnail(self):
        c = self.search()[0]
        assert c.image_urls[0].startswith("https://live.staticflickr.com/")
        assert c.image_urls[1].endswith("/thumb/")

    def test_search_is_filtered_to_admissible_licences(self):
        fetcher = RecordingFetcher(load("openverse_linus_torvalds.json"))
        self.search(fetcher)
        # "pd" is Commons' umbrella code and has no Openverse spelling; the
        # determinations do not exist there at all.
        assert set(fetcher.calls[0]["params"]["license"].split(",")) == {
            "cc0",
            "pdm",
            "by",
            "by-sa",
        }
        assert fetcher.calls[0]["params"]["mature"] == "false"

    def test_license_filter_mapping(self):
        assert set(openverse_license_filter(DEFAULT_ALLOWED_LICENSES).split(",")) == {
            "pdm",
            "cc0",
            "by",
            "by-sa",
        }
        assert openverse_license_filter(("no-known-copyright",)) == ""

    def test_no_admissible_licence_means_no_request(self):
        fetcher = RecordingFetcher(load("openverse_linus_torvalds.json"))
        ctx = ProviderContext(fetcher=fetcher, allowed_licenses=("us-government-work",))
        assert PROVIDERS["openverse"].search(TORVALDS, ctx) == []
        assert fetcher.calls == []


class TestCongress:
    def search(self, member, fetcher=None):
        data = load("congress_members.json")[member]
        subject = Subject(
            qid="Qx",
            label=data["directOrderName"],
            bioguide_id=data["bioguideId"],
            birth_year=int(data["birthYear"]),
        )
        fetcher = fetcher or RecordingFetcher({"member": data})
        return PROVIDERS["congress"].search(subject, ctx_for(fetcher)), fetcher

    def test_senate_historical_office_photo_is_a_government_work(self):
        (c,), _ = self.search("senate_member")
        assert c.license_code == "us-government-work"
        assert c.authority_match

    def test_member_supplied_photo_has_no_verifiable_licence(self):
        (c,), _ = self.search("house_member")
        assert c.license_code is None
        assert c.rights_statement == "Image courtesy of the Member"

    def test_looks_up_by_id_never_by_name(self):
        _, fetcher = self.search("house_member")
        assert fetcher.calls[0]["url"].endswith("/member/P000197")
        assert "Castellan" not in json.dumps(fetcher.calls[0]["params"])

    def test_key_travels_in_a_header(self):
        _, fetcher = self.search("house_member")
        assert fetcher.calls[0]["auth"] is AUTH
        assert PROVIDERS["congress"].auth_for(FakeCredential()) == ("header", "X-Api-Key")

    def test_not_applicable_without_a_bioguide_id(self):
        assert not PROVIDERS["congress"].applicable(DOUGLASS, ctx_for(RecordingFetcher({})))

    def test_a_malformed_bioguide_id_makes_no_request(self):
        fetcher = RecordingFetcher({})
        subject = Subject(qid="Qx", label="X", bioguide_id="../../admin")
        assert PROVIDERS["congress"].search(subject, ctx_for(fetcher)) == []
        assert fetcher.calls == []


class TestDpla:
    """Documented shape only — see the fixture note."""

    def search(self, fetcher=None):
        fetcher = fetcher or RecordingFetcher(load("dpla_frederick_douglass.json"))
        return PROVIDERS["dpla"].search(DOUGLASS, ctx_for(fetcher))

    def test_rights_uris_are_normalized(self):
        codes = [c.license_code for c in self.search()]
        assert codes == ["no-copyright-us", None, "pdm"]

    def test_key_goes_as_the_documented_query_parameter_via_auth(self):
        fetcher = RecordingFetcher(load("dpla_frederick_douglass.json"))
        PROVIDERS["dpla"].search(DOUGLASS, ctx_for(fetcher))
        assert fetcher.calls[0]["auth"] is AUTH
        assert "api_key" not in fetcher.calls[0]["params"]
        assert PROVIDERS["dpla"].auth_for(FakeCredential()) == ("query", "api_key")

    def test_only_the_portrait_survives(self):
        accepted = [t for ok, _, t in verdicts(DOUGLASS, self.search()) if ok]
        assert accepted == ["Frederick Douglass, portrait"]

    def test_school_named_after_him_is_refused(self):
        reasons = {t: r for _, r, t in verdicts(DOUGLASS, self.search())}
        assert reasons["Frederick Douglass High School, class of 1935"] == "named_after"

    def test_subject_heading_authority(self):
        portrait, monuments, _ = self.search()
        assert portrait.authority_match
        assert not monuments.authority_match  # "--Monuments" subdivision

    def test_every_result_needs_landing_verification(self):
        assert all(c.verification == VERIFY_LANDING for c in self.search())

    @staticmethod
    def _doc(landing, thumb):
        return {
            "docs": [
                {
                    "id": "d1",
                    "isShownAt": landing,
                    "object": thumb,
                    "rights": "http://rightsstatements.org/vocab/NoC-US/1.0/",
                    "dataProvider": {"name": "Cleveland Public Library"},
                    "sourceResource": {"title": ["Frederick Douglass, portrait"]},
                }
            ]
        }

    def test_http_links_are_upgraded_for_the_https_only_fetcher(self):
        # Captured live: a Cleveland Public Library record, both links http://.
        (c,) = self.search(
            RecordingFetcher(
                self._doc(
                    "http://cplorg.contentdm.oclc.org/cdm/ref/collection/p4014coll10/id/14",
                    "http://cplorg.contentdm.oclc.org/utils/getthumbnail/collection/p4014coll10/id/14",
                )
            )
        )
        assert c.source_page_url.startswith("https://cplorg.contentdm.oclc.org/")
        assert all(u.startswith("https://") for u in c.image_urls)

    def test_a_contentdm_record_asks_the_holders_iiif_first(self):
        # The DPLA thumbnail measured 91x120 — unusable; the holder's IIIF is not.
        (c,) = self.search(
            RecordingFetcher(
                self._doc(
                    "https://cplorg.contentdm.oclc.org/digital/collection/p4014coll10/id/14",
                    "https://cplorg.contentdm.oclc.org/utils/getthumbnail/collection/p4014coll10/id/14",
                )
            )
        )
        assert c.image_urls == (
            "https://cplorg.contentdm.oclc.org/iiif/2/p4014coll10:14/full/800,/0/default.jpg",
            "https://cplorg.contentdm.oclc.org/utils/getthumbnail/collection/p4014coll10/id/14",
        )

    def test_any_other_holder_keeps_only_the_thumbnail(self):
        (c,) = self.search(
            RecordingFetcher(
                self._doc(
                    "https://digitalcollections.nypl.org/items/abc", "https://t.example/1.jpg"
                )
            )
        )
        assert c.image_urls == ("https://t.example/1.jpg",)

    def test_invalid_key_is_an_auth_error(self):
        with pytest.raises(ProviderAuthError):
            self.search(RecordingFetcher({"error": "invalid_api_key"}, status=401))


class TestFlickr:
    """Documented shape only, except the invalid-key body, which was captured live."""

    def search(self, *payloads):
        fx = load("flickr_linus_torvalds.json")
        fetcher = RecordingFetcher(*(payloads or (fx["licenses"], fx["search"])))
        return PROVIDERS["flickr"].search(TORVALDS, ctx_for(fetcher)), fetcher

    def test_key_goes_as_the_query_parameter_via_auth(self):
        _, fetcher = self.search()
        assert all(call["auth"] is AUTH for call in fetcher.calls)
        assert all("api_key" not in call["params"] for call in fetcher.calls)
        assert PROVIDERS["flickr"].auth_for(FakeCredential()) == ("query", "api_key")

    def test_licence_ids_are_resolved_not_assumed(self):
        codes = license_codes_by_id(load("flickr_linus_torvalds.json")["licenses"])
        assert codes == {
            "1": "cc-by-nc-sa-2.0",
            "4": "cc-by-2.0",
            "5": "cc-by-sa-2.0",
            "7": "no-known-copyright",
            "8": "us-government-work",
            "9": "cc0",
            "10": "pdm",
        }

    def test_only_admissible_licences_are_requested(self):
        _, fetcher = self.search()
        requested = set(fetcher.calls[1]["params"]["license"].split(","))
        assert "1" not in requested  # NonCommercial
        assert "0" not in requested  # All Rights Reserved
        assert {"4", "5", "9", "10"} <= requested

    def test_two_people_are_refused_and_the_solo_photo_accepted(self):
        candidates, _ = self.search()
        results = {t: (ok, r) for ok, r, t in verdicts(TORVALDS, candidates[:2])}
        assert results["Linus Torvalds and Arthur Moreland"] == (False, "group_image")

    def test_first_party_rights_and_landing(self):
        candidates, _ = self.search()
        c = candidates[0]
        assert c.verification == VERIFY_FIRST_PARTY
        assert c.source_page_url == "https://www.flickr.com/photos/51035608727@N01/2236111019"
        assert c.license_code == "cc-by-sa-2.0"

    def test_invalid_key_is_an_auth_error_despite_http_200(self):
        with pytest.raises(ProviderAuthError):
            self.search(load("flickr_linus_torvalds.json")["invalid_key"])

    def test_service_unavailable_is_transient(self):
        with pytest.raises(TransientFetchError):
            self.search({"stat": "fail", "code": 105, "message": "Service currently unavailable"})


class TestAuthorityHeadings:
    @pytest.mark.parametrize(
        "heading",
        [
            "Douglass, Frederick,--1818-1895",
            "Douglass, Frederick, 1818-1895",
            "Douglass, Frederick, 1818-1895--Portraits",
        ],
    )
    def test_accepted(self, heading):
        assert heading_matches(DOUGLASS, heading)

    @pytest.mark.parametrize(
        "heading",
        [
            "Douglass, Frederick,--1818-1895--Quotations",
            "Douglass, Frederick,--1818-1895--Homes & haunts--Washington (D.C.)",
            "Douglass, Frederick,--1818-1895--Public appearances",
            "Douglass, Frederick",  # no years: could be any namesake
            "Douglass, Frederick, 1900-1970",  # a different person
            "Douglass, Frederick Augustus, 1818-1895",  # extra given name
            "",
        ],
    )
    def test_refused(self, heading):
        assert not heading_matches(DOUGLASS, heading)

    def test_sitter_years_must_agree(self):
        assert sitter_matches(DOUGLASS, "Frederick Douglass, Feb 1818 - 20 Feb 1895")
        assert not sitter_matches(DOUGLASS, "Frederick Douglass, 1901 - 1980")
        assert not sitter_matches(DOUGLASS, "Frederick Douglass")

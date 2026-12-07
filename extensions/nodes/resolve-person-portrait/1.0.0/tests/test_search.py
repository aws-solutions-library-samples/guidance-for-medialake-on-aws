"""The orchestrator: order, credentials, gates, verification, bytes, and honesty.

The last one matters most. "Nothing was found" and "the search could not finish"
are different outcomes, and a run must never report the second as the first.
"""

from __future__ import annotations

import os
import struct
import sys
import zlib

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from matching import Subject  # noqa: E402
from medialake_node_core.external_http import Response  # noqa: E402
from node_middleware import (  # noqa: E402
    FetchRefusedError,
    NodeCredentialError,
    TransientFetchError,
)
from provider_errors import ProviderNoResult  # noqa: E402
from providers.base import (  # noqa: E402
    VERIFY_FIRST_PARTY,
    VERIFY_LANDING,
    ImageCandidate,
    Provider,
    ProviderAuthError,
)
from rights import DEFAULT_ALLOWED_LICENSES  # noqa: E402
from search import (  # noqa: E402
    MAX_EXAMINED_PER_PROVIDER,
    find_portrait,
)

DOUGLASS = Subject(
    qid="Q215562",
    label="Frederick Douglass",
    description="American abolitionist, writer and statesman",
    birth_year=1818,
    death_year=1895,
)


def png(width=800, height=1200, *, exif=False):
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
    parts += [chunk(b"IDAT", zlib.compress(b"\x00" * 32)), chunk(b"IEND", b"")]
    return b"".join(parts)


def candidate(
    asset="a1",
    title="Frederick Douglass, portrait",
    *,
    provider="loc",
    urls=("https://img.example/a1.jpg",),
    license_code="no-known-copyright",
    verification=VERIFY_FIRST_PARTY,
    date_year=1870,
    authority=False,
    **kwargs,
):
    return ImageCandidate(
        provider=provider,
        provider_asset_id=asset,
        title=title,
        image_urls=tuple(urls),
        source_page_url=f"https://src.example/{asset}",
        license_code=license_code,
        verification=verification,
        date_year=date_year,
        authority_match=authority,
        rights_statement="No known restrictions on publication.",
        **kwargs,
    )


class FakeProvider(Provider):
    def __init__(
        self, pid, *, candidates=(), key_field=None, raises=None, images=None, applicable=True
    ):
        self.id = pid
        self.label = pid
        self.key_field = key_field
        self.key_header = "X-Api-Key" if key_field else None
        self.seen_auth = None
        self._candidates = list(candidates)
        self._raises = raises
        self._images = images or {}
        self._applicable = applicable
        self.searched = False
        self.fetched: list[str] = []

    def applicable(self, subject, ctx):
        return self._applicable

    def search(self, subject, ctx):
        self.searched = True
        self.seen_auth = ctx.auth
        if self._raises:
            raise self._raises
        return self._candidates

    def fetch_image(self, url, ctx, max_bytes):
        self.fetched.append(url)
        value = self._images.get(url, png())
        if isinstance(value, Exception):
            raise value
        return value


class FakeFetcher:
    """Serves landing pages; carries the budget."""

    def __init__(self, pages=None, remaining=120.0):
        self.pages = pages or {}
        self._remaining = remaining

    def get(self, url, **kwargs):
        body = self.pages.get(url)
        if isinstance(body, Exception):
            raise body
        return Response(200 if body is not None else 404, url, body or b"")

    def remaining(self):
        return self._remaining


class FakeCredential:
    def as_header(self, name, prefix=""):
        return ("header", name)

    def as_query(self, param):
        return ("query", param)


class FakeCredentials:
    """Stands in for ``ctx.credentials``: bound, unbound, or bound-but-broken fields."""

    def __init__(self, bound=(), broken=()):
        self.bound = set(bound)
        self.broken = set(broken)
        self.asked: list[str] = []

    def optional(self, field_name):
        self.asked.append(field_name)
        if field_name in self.broken:
            raise NodeCredentialError(f"integration {field_name!r} could not be read")
        return FakeCredential() if field_name in self.bound else None


def run(providers, *, fetcher=None, credentials=None, image_filename=None):
    return find_portrait(
        DOUGLASS,
        providers,
        fetcher=fetcher or FakeFetcher(),
        wiki=None,
        credentials=credentials or FakeCredentials(),
        allowed_licenses=DEFAULT_ALLOWED_LICENSES,
        image_filename=image_filename,
    )


def statuses(outcome):
    return {a.provider: a.status for a in outcome.attempts}


class TestOrder:
    def test_the_first_provider_with_an_image_wins_and_the_rest_are_not_reached(self):
        first = FakeProvider("loc", candidates=[candidate()])
        second = FakeProvider("nasa", candidates=[candidate(provider="nasa")])
        outcome = run([first, second])
        assert outcome.found.candidate.provider == "loc"
        assert statuses(outcome) == {"loc": "found", "nasa": "not_reached"}
        assert not second.searched

    def test_an_empty_provider_falls_through_to_the_next(self):
        outcome = run(
            [
                FakeProvider("loc"),
                FakeProvider(
                    "nasa",
                    candidates=[candidate(provider="nasa", license_code="us-government-work")],
                ),
            ]
        )
        assert outcome.found.candidate.provider == "nasa"


class TestCredentials:
    def test_a_keyed_provider_without_a_binding_is_skipped_not_failed(self):
        keyed = FakeProvider("dpla", key_field="dplaIntegration", candidates=[candidate()])
        outcome = run([keyed])
        assert statuses(outcome) == {"dpla": "not_configured"}
        assert not keyed.searched
        # A deployment decision, not a fault: the search is still conclusive.
        assert not outcome.incomplete

    def test_a_broken_binding_is_misconfigured_and_still_conclusive(self):
        outcome = run(
            [FakeProvider("dpla", key_field="dplaIntegration")],
            credentials=FakeCredentials(broken={"dplaIntegration"}),
        )
        assert statuses(outcome) == {"dpla": "misconfigured"}
        assert not outcome.incomplete

    def test_a_refused_key_is_misconfigured(self):
        outcome = run(
            [
                FakeProvider(
                    "flickr", key_field="flickrIntegration", raises=ProviderAuthError("bad key")
                )
            ],
            credentials=FakeCredentials(bound={"flickrIntegration"}),
        )
        assert statuses(outcome) == {"flickr": "misconfigured"}

    def test_a_bound_key_reaches_the_provider_only_as_its_placement(self):
        keyed = FakeProvider("dpla", key_field="dplaIntegration")
        credentials = FakeCredentials(bound={"dplaIntegration"})
        run([keyed, FakeProvider("loc")], credentials=credentials)
        assert keyed.seen_auth == ("header", "X-Api-Key")
        # Keyless providers are never asked about, and get no auth.
        assert credentials.asked == ["dplaIntegration"]


class TestHonestyAboutAnIncompleteSearch:
    def test_an_unavailable_source_makes_an_empty_search_incomplete(self):
        outcome = run(
            [FakeProvider("loc", raises=TransientFetchError("503")), FakeProvider("nasa")]
        )
        assert outcome.found is None
        assert outcome.incomplete
        assert "loc" in " ".join(outcome.failing_providers())

    def test_a_provider_bug_makes_it_incomplete_rather_than_silent(self):
        outcome = run([FakeProvider("loc", raises=KeyError("surprise"))])
        assert statuses(outcome) == {"loc": "error"}
        assert outcome.incomplete

    def test_an_unavailable_source_does_not_block_a_later_find(self):
        outcome = run(
            [
                FakeProvider("loc", raises=TransientFetchError("503")),
                FakeProvider(
                    "nasa",
                    candidates=[candidate(provider="nasa", license_code="us-government-work")],
                ),
            ]
        )
        assert outcome.found is not None
        assert not outcome.incomplete

    def test_a_down_image_host_makes_an_empty_search_incomplete(self):
        c = candidate()
        outcome = run(
            [
                FakeProvider(
                    "loc", candidates=[c], images={c.image_urls[0]: TransientFetchError("timeout")}
                )
            ]
        )
        assert outcome.found is None
        assert outcome.incomplete

    def test_a_down_landing_page_makes_an_empty_search_incomplete(self):
        c = candidate(provider="openverse", license_code="cc0", verification=VERIFY_LANDING)
        outcome = run(
            [FakeProvider("openverse", candidates=[c])],
            fetcher=FakeFetcher({c.source_page_url: TransientFetchError("down")}),
        )
        assert outcome.incomplete

    def test_the_budget_running_out_is_incomplete(self):
        outcome = run(
            [FakeProvider("loc"), FakeProvider("nasa")], fetcher=FakeFetcher(remaining=2.0)
        )
        assert set(statuses(outcome).values()) == {"budget_exhausted"}
        assert outcome.incomplete

    def test_genuinely_nothing_is_conclusive(self):
        outcome = run([FakeProvider("loc"), FakeProvider("nasa")])
        assert outcome.found is None
        assert not outcome.incomplete


class TestGatesAreAppliedToEverySource:
    def test_identity_refusals_are_recorded(self):
        street = candidate(title="2074 Frederick Douglass Blvd., Harlem, 2014", date_year=2014)
        outcome = run([FakeProvider("loc", candidates=[street])])
        (attempt,) = outcome.attempts
        assert attempt.rejections[0]["stage"] == "identity"
        assert outcome.first_reason() == "named_after"

    def test_rights_refusals_are_recorded(self):
        outcome = run([FakeProvider("loc", candidates=[candidate(license_code="cc-by-nc-4.0")])])
        assert outcome.attempts[0].rejections[0]["stage"] == "rights"
        assert outcome.first_reason() == "license_refused"

    def test_a_curated_commons_depiction_skips_the_text_gates(self):
        # Its title is a FILENAME — the text gates would refuse it for no reason.
        from rights import evaluate_candidate_rights

        commons = candidate(
            provider="commons",
            title="DSC_0042.jpg",
            license_code="pd",
            curated_depiction=True,
            precomputed_rights=evaluate_candidate_rights(
                license_code="pd", source_page_url="https://c/x"
            ),
        )
        assert run([FakeProvider("commons", candidates=[commons])]).found is not None

    def test_the_best_evidenced_candidate_is_preferred(self):
        plain = candidate("plain", "Frederick Douglass, portrait")
        stronger = candidate("strong", "Frederick Douglass, portrait", authority=True)
        outcome = run([FakeProvider("loc", candidates=[plain, stronger])])
        assert outcome.found.candidate.provider_asset_id == "strong"

    def test_only_a_bounded_number_are_downloaded(self):
        many = [
            candidate(f"c{i}", urls=(f"https://img.example/{i}.jpg",))
            for i in range(MAX_EXAMINED_PER_PROVIDER + 3)
        ]
        provider = FakeProvider(
            "loc",
            candidates=many,
            images={f"https://img.example/{i}.jpg": png(50, 50) for i in range(len(many))},
        )
        run([provider])
        assert len(provider.fetched) == MAX_EXAMINED_PER_PROVIDER


class TestVerificationAndBytes:
    def test_an_aggregator_claim_the_landing_page_confirms(self):
        c = candidate(provider="openverse", license_code="cc0", verification=VERIFY_LANDING)
        page = b'<a href="https://creativecommons.org/publicdomain/zero/1.0/">CC0</a>'
        outcome = run(
            [FakeProvider("openverse", candidates=[c])],
            fetcher=FakeFetcher({c.source_page_url: page}),
        )
        assert outcome.found.verification.method == "landing-page"

    def test_an_aggregator_claim_the_page_contradicts_is_refused(self):
        c = candidate(provider="openverse", license_code="cc0", verification=VERIFY_LANDING)
        page = b"All rights reserved"
        outcome = run(
            [FakeProvider("openverse", candidates=[c])],
            fetcher=FakeFetcher({c.source_page_url: page}),
        )
        assert outcome.found is None
        assert outcome.attempts[0].rejections[0]["stage"] == "verification"
        assert not outcome.incomplete  # the page answered; it just disagreed

    def test_the_accepted_candidates_fate_is_reported_even_after_many_refusals(self):
        # Twelve-plus screening refusals used to fill the report, so why the one
        # candidate that passed every gate was dropped was never recorded.
        refused = [
            candidate(asset=f"r{i}", title=f"Frederick Douglass High School {i}") for i in range(15)
        ]
        accepted = candidate(
            asset="ok", provider="dpla", license_code="cc0", verification=VERIFY_LANDING
        )
        outcome = run(
            [FakeProvider("dpla", candidates=[*refused, accepted])],
            fetcher=FakeFetcher({accepted.source_page_url: b"All rights reserved"}),
        )
        rejections = outcome.attempts[0].rejections
        assert sum(1 for r in rejections if r["stage"] == "identity") == 12
        (late,) = [r for r in rejections if r["stage"] == "verification"]
        assert late["assetId"] == "ok"

    def test_the_top_level_reason_is_the_closest_miss(self):
        # A candidate that cleared identity and rights and then failed verification
        # explains the empty result better than the first licence-less result did.
        unlicensed = candidate(asset="u", provider="dpla", license_code="")
        accepted = candidate(
            asset="ok", provider="dpla", license_code="cc0", verification=VERIFY_LANDING
        )
        outcome = run(
            [FakeProvider("dpla", candidates=[unlicensed, accepted])],
            fetcher=FakeFetcher({accepted.source_page_url: b"All rights reserved"}),
        )
        stages = [r["stage"] for r in outcome.attempts[0].rejections]
        assert stages == ["rights", "verification"]
        assert outcome.first_reason() == outcome.attempts[0].rejections[1]["reason"]

    def test_a_too_small_rendition_falls_back_to_the_next(self):
        c = candidate(urls=("https://img.example/small.jpg", "https://img.example/big.jpg"))
        outcome = run(
            [
                FakeProvider(
                    "loc",
                    candidates=[c],
                    images={
                        "https://img.example/small.jpg": png(120, 150),
                        "https://img.example/big.jpg": png(800, 1200),
                    },
                )
            ]
        )
        assert outcome.found.image_url == "https://img.example/big.jpg"
        assert outcome.attempts[0].rejections[0]["reason"] == "image_too_small"

    def test_a_refused_url_falls_back_to_the_next(self):
        c = candidate(urls=("http://insecure.example/a.jpg", "https://img.example/b.jpg"))
        outcome = run(
            [
                FakeProvider(
                    "loc",
                    candidates=[c],
                    images={"http://insecure.example/a.jpg": FetchRefusedError("non-https")},
                )
            ]
        )
        assert outcome.found.image_url == "https://img.example/b.jpg"

    def test_metadata_is_stripped_and_declared(self):
        c = candidate()
        outcome = run(
            [FakeProvider("loc", candidates=[c], images={c.image_urls[0]: png(exif=True)})]
        )
        assert b"Exif\x00\x00" not in outcome.found.image
        assert "metadata removed" in outcome.found.rights.attribution.modifications

    def test_nothing_is_claimed_that_was_not_done(self):
        outcome = run([FakeProvider("loc", candidates=[candidate()])])
        assert outcome.found.rights.attribution.modifications == ()

    def test_a_iiif_rendition_at_a_width_is_declared_scaled(self):
        url = "https://h.example/iiif/2/coll:14/full/800,/0/default.jpg"
        c = candidate(urls=(url,))
        outcome = run([FakeProvider("loc", candidates=[c], images={url: png(800, 1050)})])
        assert outcome.found.rights.attribution.modifications == ("scaled",)


class TestProvenance:
    def test_the_credit_carries_where_it_came_from_and_how_it_was_checked(self):
        outcome = run([FakeProvider("loc", candidates=[candidate("item-7")])])
        a = outcome.found.rights.attribution
        assert a.provider == "loc"
        assert a.providerAssetId == "item-7"
        assert a.rightsVerification == VERIFY_FIRST_PARTY
        assert a.rightsCheckedAt.endswith("Z")
        assert a.rightsStatement == "No known restrictions on publication."


class TestApplicability:
    def test_commons_without_a_p18_reports_no_image(self):
        outcome = run([FakeProvider("commons", applicable=False)])
        assert outcome.attempts[0].reason == "no_image"
        assert outcome.first_reason() == "no_image"

    def test_a_provider_can_name_why_it_has_nothing(self):
        outcome = run([FakeProvider("commons", raises=ProviderNoResult("file_missing"))])
        assert outcome.first_reason() == "file_missing"
        assert not outcome.incomplete


@pytest.mark.parametrize(
    "status",
    [
        "found",
        "none",
        "not_configured",
        "not_applicable",
        "misconfigured",
        "unavailable",
        "error",
        "budget_exhausted",
        "not_reached",
    ],
)
def test_every_status_is_reportable(status):
    from search import Attempt

    assert Attempt("x", status).as_report()["status"] == status


def test_a_generic_note_never_becomes_the_headline_reason():
    # Regression: an empty provider's "no candidates" note displaced `no_image`.
    outcome = run([FakeProvider("commons", applicable=False), FakeProvider("loc")])
    assert outcome.attempts[1].reason == "no candidates"
    assert outcome.first_reason() == "no_image"


class _CommonsRecord:
    """A ``wiki`` whose ``file_info`` returns one Commons file's extmetadata."""

    def __init__(self, extmetadata):
        self.extmetadata = extmetadata

    def file_info(self, name, *, thumb_width=800):
        from wikisource import FileInfo

        return FileInfo(
            filename=name,
            thumb_url="https://upload.wikimedia.org/x.jpg",
            description_url=f"https://commons.wikimedia.org/wiki/File:{name}",
            mime="image/jpeg",
            original_width=1600,
            original_height=2000,
            original_size=900_000,
            extmetadata=self.extmetadata,
        )


def _meta(**pairs):
    return {k: {"value": v} for k, v in pairs.items()}


class TestAnAggregatorCopyOfACommonsFile:
    """Openverse re-serves Commons files; the Commons record decides, not the copy."""

    LANDING = "https://commons.wikimedia.org/wiki/File:Frederick_Douglass_portrait.jpg"

    def _run(self, extmetadata, *, creator="M. Kraft"):
        c = ImageCandidate(
            provider="openverse",
            provider_asset_id="ov-1",
            title="Frederick Douglass, portrait",
            image_urls=("https://img.example/ov-1.jpg",),
            source_page_url=self.LANDING,
            license_code="cc-by-sa-4.0",
            license_url="https://creativecommons.org/licenses/by-sa/4.0/",
            creator_name=creator,
            verification=VERIFY_LANDING,
            date_year=1870,
        )
        return find_portrait(
            DOUGLASS,
            [FakeProvider("openverse", candidates=[c])],
            fetcher=FakeFetcher(),
            wiki=_CommonsRecord(extmetadata),
            credentials=FakeCredentials(),
            allowed_licenses=DEFAULT_ALLOWED_LICENSES,
            image_filename=None,
        )

    def test_a_restriction_on_commons_is_not_laundered_through_openverse(self):
        # Live: Rolf Veldkamp's P18 carries a personality-rights notice and is refused
        # on Commons as "restricted"; Openverse serves the same file without it.
        outcome = self._run(
            _meta(
                License="cc-by-sa-4.0",
                LicenseShortName="CC BY-SA 4.0",
                Artist="Marvin Kroft",
                AttributionRequired="true",
                LicenseUrl="https://creativecommons.org/licenses/by-sa/4.0",
                Restrictions="personality",
            )
        )
        assert outcome.found is None
        (attempt,) = outcome.attempts
        assert attempt.rejections[0]["stage"] == "verification"
        assert attempt.rejections[0]["reason"] == "restricted"

    def test_the_commons_credit_replaces_what_the_aggregator_scraped(self):
        # Openverse's `creator` is its own scrape of the page ("M. Kraft" here);
        # the Commons `Artist` field is the credit the licence requires.
        outcome = self._run(
            _meta(
                License="cc-by-sa-4.0",
                LicenseShortName="CC BY-SA 4.0",
                Artist="Marvin Kroft",
                AttributionRequired="true",
                LicenseUrl="https://creativecommons.org/licenses/by-sa/4.0",
            )
        )
        attribution = outcome.found.rights.attribution
        assert attribution.creatorName == "Marvin Kroft"
        assert attribution.provider == "openverse"
        assert attribution.rightsVerification == "commons-api"

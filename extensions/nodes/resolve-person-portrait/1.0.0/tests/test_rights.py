"""Rights gate tests.

The metadata shapes here are real ``extmetadata`` blocks observed against the live
Commons API while building the node, which is why several look untidy.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest  # noqa: E402
from rights import (  # noqa: E402
    DEFAULT_ALLOWED_LICENSES,
    REASON_CREDIT_INCOMPLETE,
    REASON_LICENSE_REFUSED,
    REASON_LICENSE_UNKNOWN,
    REASON_RESTRICTED,
    Attribution,
    attribution_required_for,
    compose_credit_line,
    evaluate_candidate_rights,
    evaluate_rights,
    licence_evidence_fragments,
    license_code_from_openverse,
    license_code_from_url,
    plain_text,
)

COMMONS_PAGE = "https://commons.wikimedia.org/wiki/File:Example.jpg"


def meta(**pairs):
    """Wrap values in the ``{value: ...}`` envelope Commons returns."""
    return {k: {"value": v} for k, v in pairs.items()}


# Live: Grace Hopper's portrait — public domain, no licence URL, no credit due.
PUBLIC_DOMAIN = meta(
    License="pd",
    LicenseShortName="Public domain",
    Artist="James S. Davis",
    Credit='<table class="layouttemplate"><tr><td>U.S. Navy</td></tr></table>',
    AttributionRequired="false",
    Restrictions="",
)

# Live: Yann LeCun's portrait — CC BY-SA 2.0, credit required and available.
CC_BY_SA = meta(
    License="cc-by-sa-2.0",
    LicenseShortName="CC BY-SA 2.0",
    LicenseUrl="https://creativecommons.org/licenses/by-sa/2.0",
    Artist="<bdi>Ecole polytechnique from Paris</bdi>",
    Credit='<a href="https://flickr.com/x">Flickr</a>',
    AttributionRequired="true",
    Restrictions="",
)


class TestPlainText:
    def test_strips_tags(self):
        assert plain_text("<bdi><a href='x'>Ecole polytechnique</a></bdi>") == (
            "Ecole polytechnique"
        )

    def test_unescapes_entities_before_stripping(self):
        assert plain_text("Foo &amp; Bar") == "Foo & Bar"

    def test_an_escaped_tag_is_removed_not_preserved_as_text(self):
        # The order (unescape, THEN strip) is the security-relevant one. Stripping
        # first would leave "<script>" surviving as literal text in a credit line
        # that is rendered on the entity detail page and the credits register.
        # React escapes it today, so this is defence in depth rather than a live
        # hole — but a credit line is displayed markup-adjacent content sourced
        # from a third-party wiki, and it should not carry a tag out of this
        # function under any renderer.
        assert plain_text("&lt;script&gt;alert(1)&lt;/script&gt;") == "alert(1)"
        assert "<" not in plain_text("&lt;b&gt;bold&lt;/b&gt;")

    def test_collapses_an_exactly_doubled_value(self):
        # Live: Linus Torvalds' Artist field flattens to this.
        assert plain_text("Unknown authorUnknown author") == "Unknown author"

    def test_collapses_a_space_separated_doubled_value(self):
        """The form that actually reached production.

        Tags are replaced with a SPACE, so the halves arrive space-joined and the
        total length is ODD — which the first version's midpoint check skipped, and
        "Unknown author Unknown author" shipped to the credits register. Verified
        against the live m2/dev register before this was fixed.
        """
        assert plain_text("<a>Unknown author</a><span>Unknown author</span>") == ("Unknown author")
        assert plain_text("Unknown author Unknown author") == "Unknown author"

    def test_does_not_collapse_a_single_repeated_word(self):
        # "John John" is an exact adjacent repetition AND a plausible name. Only a
        # multi-word unit is collapsed, so a real name cannot be corrupted.
        assert plain_text("John John") == "John John"
        assert plain_text("Ford Ford") == "Ford Ford"

    def test_does_not_collapse_a_merely_repetitive_name(self):
        assert plain_text("Ford Madox Ford") == "Ford Madox Ford"

    def test_does_not_collapse_two_different_people(self):
        assert plain_text("Ada Lovelace Grace Hopper") == "Ada Lovelace Grace Hopper"

    def test_collapses_whitespace(self):
        assert plain_text("a\n\n  b") == "a b"

    def test_truncates(self):
        assert len(plain_text("x" * 500, limit=10)) == 10

    def test_none_and_empty(self):
        assert plain_text(None) == ""
        assert plain_text("") == ""

    def test_a_layout_table_flattens_to_its_text(self):
        got = plain_text(PUBLIC_DOMAIN["Credit"]["value"])
        assert got == "U.S. Navy"


class TestLicenceGate:
    def test_public_domain_is_allowed(self):
        decision = evaluate_rights(PUBLIC_DOMAIN, source_page_url=COMMONS_PAGE)
        assert decision.allowed
        assert decision.license_code == "pd"

    def test_cc_by_sa_is_allowed(self):
        assert evaluate_rights(CC_BY_SA, source_page_url=COMMONS_PAGE).allowed

    def test_an_absent_licence_is_refused_not_assumed_public_domain(self):
        # The most dangerous possible default.
        decision = evaluate_rights(meta(Artist="X"), source_page_url=COMMONS_PAGE)
        assert not decision.allowed
        assert decision.reason == REASON_LICENSE_UNKNOWN

    def test_noncommercial_is_refused_by_default(self):
        decision = evaluate_rights(
            meta(License="cc-by-nc-4.0", AttributionRequired="false"),
            source_page_url=COMMONS_PAGE,
        )
        assert decision.reason == REASON_LICENSE_REFUSED

    def test_noderivatives_is_refused_by_default(self):
        decision = evaluate_rights(
            meta(License="cc-by-nd-4.0", AttributionRequired="false"),
            source_page_url=COMMONS_PAGE,
        )
        assert decision.reason == REASON_LICENSE_REFUSED

    def test_fair_use_is_refused(self):
        decision = evaluate_rights(
            meta(License="fair use", AttributionRequired="false"),
            source_page_url=COMMONS_PAGE,
        )
        assert decision.reason == REASON_LICENSE_REFUSED

    def test_an_unknown_template_fails_closed(self):
        decision = evaluate_rights(
            meta(License="some-new-template-2031", AttributionRequired="false"),
            source_page_url=COMMONS_PAGE,
        )
        assert decision.reason == REASON_LICENSE_REFUSED

    def test_the_allowlist_is_configurable(self):
        decision = evaluate_rights(
            meta(License="cc-by-nc-4.0", AttributionRequired="false"),
            source_page_url=COMMONS_PAGE,
            allowed_licenses=("cc-by-nc-4.0",),
        )
        assert decision.allowed

    def test_licence_code_is_matched_case_insensitively(self):
        assert evaluate_rights(
            meta(License="CC-BY-4.0", AttributionRequired="false"),
            source_page_url=COMMONS_PAGE,
        ).allowed

    def test_default_allowlist_excludes_every_nc_and_nd_variant(self):
        assert not [c for c in DEFAULT_ALLOWED_LICENSES if "-nc" in c or "-nd" in c]


class TestRestrictionsGate:
    def test_a_non_empty_restriction_refuses(self):
        # The only machine-readable signal about the SUBJECT's rights, so it is a
        # refusal rather than a warning.
        decision = evaluate_rights(
            meta(
                License="cc-by-4.0",
                AttributionRequired="false",
                Restrictions="trademarked|personality",
            ),
            source_page_url=COMMONS_PAGE,
        )
        assert decision.reason == REASON_RESTRICTED
        assert "trademarked" in decision.restrictions

    def test_an_empty_restriction_is_fine(self):
        assert evaluate_rights(PUBLIC_DOMAIN, source_page_url=COMMONS_PAGE).allowed

    def test_restrictions_outrank_an_allowed_licence(self):
        decision = evaluate_rights(
            meta(License="pd", AttributionRequired="false", Restrictions="personality"),
            source_page_url=COMMONS_PAGE,
        )
        assert not decision.allowed


class TestCreditGate:
    def test_credit_required_and_complete(self):
        decision = evaluate_rights(CC_BY_SA, source_page_url=COMMONS_PAGE)
        assert decision.allowed
        assert decision.attribution.attributionRequired is True
        assert decision.attribution.creatorName == "Ecole polytechnique from Paris"
        assert decision.attribution.licenseUrl
        assert decision.attribution.sourcePageUrl == COMMONS_PAGE

    def test_credit_required_but_no_licence_url(self):
        incomplete = dict(CC_BY_SA)
        del incomplete["LicenseUrl"]
        decision = evaluate_rights(incomplete, source_page_url=COMMONS_PAGE)
        assert decision.reason == REASON_CREDIT_INCOMPLETE

    def test_credit_required_but_no_artist(self):
        incomplete = dict(CC_BY_SA)
        del incomplete["Artist"]
        decision = evaluate_rights(incomplete, source_page_url=COMMONS_PAGE)
        assert decision.reason == REASON_CREDIT_INCOMPLETE

    def test_credit_required_but_no_source_page(self):
        decision = evaluate_rights(CC_BY_SA, source_page_url="")
        assert decision.reason == REASON_CREDIT_INCOMPLETE

    def test_public_domain_needs_no_licence_url(self):
        # Live: PD files have no LicenseUrl at all. Refusing them for that would
        # discard the single most common case for historical figures.
        assert "LicenseUrl" not in PUBLIC_DOMAIN
        assert evaluate_rights(PUBLIC_DOMAIN, source_page_url=COMMONS_PAGE).allowed

    def test_a_refusal_still_reports_what_it_assembled(self):
        decision = evaluate_rights(CC_BY_SA, source_page_url="")
        assert decision.attribution is not None
        assert "sourcePageUrl" in decision.attribution.missing_required()

    def test_commons_string_booleans_are_read(self):
        assert evaluate_rights(CC_BY_SA, source_page_url=COMMONS_PAGE).attribution
        relaxed = dict(CC_BY_SA)
        relaxed["AttributionRequired"] = {"value": "false"}
        decision = evaluate_rights(relaxed, source_page_url="")
        assert decision.allowed  # nothing is due, so the missing page is not fatal


class TestAttributionBody:
    def test_omits_unset_fields_rather_than_sending_null(self):
        body = Attribution(creatorName="X", licenseCode="pd").as_body()
        assert "creatorUrl" not in body
        assert body["creatorName"] == "X"

    def test_always_carries_the_required_flag_and_modifications(self):
        body = Attribution(modifications=("scaled",)).as_body()
        assert body["attributionRequired"] is False
        assert body["modifications"] == ["scaled"]

    def test_modifications_are_recorded_for_the_cc_obligation(self):
        decision = evaluate_rights(
            CC_BY_SA,
            source_page_url=COMMONS_PAGE,
            modifications=("scaled", "metadata removed"),
        )
        assert decision.attribution.as_body()["modifications"] == [
            "scaled",
            "metadata removed",
        ]

    def test_missing_required_is_empty_when_nothing_is_due(self):
        assert Attribution(attributionRequired=False).missing_required() == []


class TestTolerance:
    def test_non_dict_metadata(self):
        assert evaluate_rights(None, source_page_url=COMMONS_PAGE).reason == (
            REASON_LICENSE_UNKNOWN
        )

    def test_bare_values_without_the_envelope(self):
        decision = evaluate_rights(
            {"License": "pd", "AttributionRequired": "false"}, source_page_url=COMMONS_PAGE
        )
        assert decision.allowed


# ---------------------------------------------------------------------------
# Normalizing every provider's rights vocabulary
# ---------------------------------------------------------------------------


class TestLicenseCodeFromUrl:
    @pytest.mark.parametrize(
        "url,code",
        [
            ("https://creativecommons.org/licenses/by-sa/2.0/", "cc-by-sa-2.0"),
            ("http://creativecommons.org/licenses/by/4.0/", "cc-by-4.0"),
            ("https://creativecommons.org/licenses/by/4.0/deed.en", "cc-by-4.0"),
            ("http://creativecommons.org/licenses/by/3.0/us/", "cc-by-3.0"),  # jurisdiction port
            ("https://creativecommons.org/licenses/by-nc-nd/4.0/", "cc-by-nc-nd-4.0"),
            ("https://creativecommons.org/publicdomain/zero/1.0/", "cc0"),
            ("http://creativecommons.org/publicdomain/mark/1.0/", "pdm"),
            ("http://rightsstatements.org/vocab/NoC-US/1.0/", "no-copyright-us"),
            ("http://rightsstatements.org/vocab/NKC/1.0/", "no-known-copyright"),
            ("https://rightsstatements.org/page/NoC-US/1.0/", "no-copyright-us"),
        ],
    )
    def test_recognised(self, url, code):
        assert license_code_from_url(url) == code

    @pytest.mark.parametrize(
        "url",
        [
            # "Copyright not evaluated" and "in copyright" are NOT permission.
            "http://rightsstatements.org/vocab/CNE/1.0/",
            "http://rightsstatements.org/vocab/InC/1.0/",
            "http://rightsstatements.org/vocab/UND/1.0/",
            "https://example.org/our-terms",
            "",
            None,
        ],
    )
    def test_unrecognised_is_none_and_therefore_refused(self, url):
        assert license_code_from_url(url) is None


class TestLicenseCodeFromOpenverse:
    def test_versioned_cc(self):
        assert license_code_from_openverse("by-sa", "2.0") == "cc-by-sa-2.0"

    def test_public_domain_tools(self):
        assert license_code_from_openverse("cc0", "1.0") == "cc0"
        assert license_code_from_openverse("pdm", "1.0") == "pdm"

    def test_a_cc_licence_without_a_version_cannot_be_credited(self):
        assert license_code_from_openverse("by", None) is None

    def test_missing(self):
        assert license_code_from_openverse(None, "2.0") is None


class TestAttributionRequiredFor:
    @pytest.mark.parametrize("code", ["cc-by-2.0", "cc-by-sa-4.0", "CC-BY-4.0"])
    def test_every_by_variant(self, code):
        assert attribution_required_for(code)

    @pytest.mark.parametrize(
        "code", ["cc0", "pdm", "pd", "us-government-work", "no-known-copyright", None]
    )
    def test_nothing_else(self, code):
        assert not attribution_required_for(code)


class TestEvaluateCandidateRights:
    def test_credit_obligation_comes_from_the_licence_not_the_provider(self):
        decision = evaluate_candidate_rights(
            license_code="cc-by-4.0",
            source_page_url="https://example.org/x",
            license_url="https://creativecommons.org/licenses/by/4.0/",
        )
        assert decision.reason == REASON_CREDIT_INCOMPLETE  # no creator

    def test_a_complete_cc_by_credit(self):
        decision = evaluate_candidate_rights(
            license_code="cc-by-sa-2.0",
            creator_name="theducks",
            license_url="https://creativecommons.org/licenses/by-sa/2.0/",
            source_page_url="https://www.flickr.com/photos/x/1",
        )
        assert decision.allowed
        assert decision.attribution.attributionRequired

    def test_government_work_needs_no_licence_url(self):
        assert evaluate_candidate_rights(
            license_code="us-government-work",
            source_page_url="https://images.nasa.gov/x",
        ).allowed

    def test_a_restriction_refuses(self):
        decision = evaluate_candidate_rights(
            license_code="us-government-work",
            restrictions="third-party rights noted: ©",
        )
        assert decision.reason == REASON_RESTRICTED

    def test_no_code_is_refused(self):
        assert evaluate_candidate_rights(license_code=None).reason == REASON_LICENSE_UNKNOWN

    def test_the_rights_statement_is_kept_as_evidence(self):
        decision = evaluate_candidate_rights(
            license_code="no-known-copyright",
            rights_statement="No known restrictions on publication.",
        )
        assert decision.attribution.rightsStatement == "No known restrictions on publication."

    def test_the_determinations_are_in_the_default_allowlist(self):
        # Each is there because a requested source depends on it; see the list.
        for code in ("pdm", "us-government-work", "no-copyright-us", "no-known-copyright"):
            assert code in DEFAULT_ALLOWED_LICENSES


class TestProvenance:
    def test_provenance_is_sent_when_set(self):
        body = (
            Attribution(licenseCode="pd")
            .with_provenance(
                provider="loc",
                subjectId="wikidata:Q215562",
                rightsVerification="first-party",
            )
            .as_body()
        )
        assert body["provider"] == "loc"
        assert body["subjectId"] == "wikidata:Q215562"

    def test_with_provenance_cannot_rewrite_the_credit(self):
        with pytest.raises(ValueError):
            Attribution(licenseCode="pd").with_provenance(creatorName="someone else")


class TestLicenceEvidenceFragments:
    def test_cc(self):
        assert licence_evidence_fragments("cc-by-sa-2.0") == (
            "creativecommons.org/licenses/by-sa/2.0",
        )

    def test_public_domain_tools(self):
        assert licence_evidence_fragments("cc0") == ("creativecommons.org/publicdomain/zero/1.0",)
        assert licence_evidence_fragments("pdm") == ("creativecommons.org/publicdomain/mark/1.0",)

    def test_a_code_no_page_can_confirm(self):
        assert licence_evidence_fragments("us-government-work") == ()


class TestComposeCreditLine:
    """The UI shows ``creditLine`` INSTEAD of the creator, so it must name them."""

    def test_link_labels_alone_are_not_a_credit(self):
        # Live value for Sally Ride's P18, after plain_text strips the two anchors.
        assert compose_credit_line("NASA", "Description page ( direct image link )") is None

    def test_an_institution_credit_is_prefixed_with_the_creator(self):
        # Openverse / Flickr: CC BY requires the photographer to be named.
        assert (
            compose_credit_line("eschipul", "Flickr via Openverse")
            == "eschipul / Flickr via Openverse"
        )

    def test_a_credit_that_already_names_the_creator_is_kept_verbatim(self):
        line = "Photo by Jane Example, courtesy of Example News"
        assert compose_credit_line("Jane Example", line) == line

    def test_no_creator_keeps_the_credit_as_is(self):
        assert compose_credit_line(None, "U.S. Navy") == "U.S. Navy"

    def test_no_credit_lets_the_ui_compose_from_the_creator(self):
        assert compose_credit_line("Jane Example", "") is None

    def test_both_evaluators_apply_it(self):
        commons = evaluate_rights(
            meta(
                License="pd",
                Artist="NASA; retouched by Coffeeandcrumbs",
                Credit='<a href="x">Description page</a> (<a href="y">direct image link</a>)',
            ),
            source_page_url=COMMONS_PAGE,
        )
        assert commons.attribution.creditLine is None
        assert commons.attribution.creatorName == "NASA; retouched by Coffeeandcrumbs"

        fallback = evaluate_candidate_rights(
            license_code="cc-by-2.0",
            license_url="https://creativecommons.org/licenses/by/2.0/",
            creator_name="eschipul",
            credit_line="Flickr via Openverse",
            source_page_url="https://www.flickr.com/photos/16638697@N00/8564955009",
        )
        assert fallback.attribution.creditLine == "eschipul / Flickr via Openverse"


class TestCommonsCreditIsItsSourceField:
    """Commons ``Credit`` is where a file came from, not how to credit it."""

    NAVY_TAG = (
        "This image was released by the United States Navy with the ID DN-SC-84-05971 "
        "(next) . This tag does not indicate the copyright status of the attached work. "
        "A normal copyright tag is still required. See Commons:Licensing . العربية ∙ বাংলা"
    )

    def test_with_an_artist_no_credit_line_is_sent(self):
        # Live, Grace Hopper's P18: this template message was shown as her credit.
        d = evaluate_rights(
            meta(License="pd", Artist="James S. Davis", Credit=self.NAVY_TAG),
            source_page_url=COMMONS_PAGE,
        )
        assert d.attribution.creditLine is None
        assert d.attribution.creatorName == "James S. Davis"

    def test_without_an_artist_a_short_plain_credit_is_kept(self):
        d = evaluate_rights(meta(License="pd", Credit="U.S. Navy"), source_page_url=COMMONS_PAGE)
        assert d.attribution.creditLine == "U.S. Navy"

    def test_without_an_artist_template_text_is_still_dropped(self):
        d = evaluate_rights(meta(License="pd", Credit=self.NAVY_TAG), source_page_url=COMMONS_PAGE)
        assert d.attribution.creditLine is None

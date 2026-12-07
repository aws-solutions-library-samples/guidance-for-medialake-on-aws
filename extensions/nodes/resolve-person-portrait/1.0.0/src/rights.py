"""Whether a Commons file may be republished, and with what credit.

Pure: no network. Reads the ``extmetadata`` block Commons returns and decides.

## Two rights, not one

A Commons licence covers the PHOTOGRAPH. It says nothing about the person in it.
Personality, publicity and privacy rights sit with the subject and survive any
licence the photographer chose, and they vary by jurisdiction and by use — an
editorial use that is fine can become a violation when the same image implies
endorsement. Nothing in this module, and nothing in this node, can clear that.

What this module does is narrower and worth stating exactly: it refuses files
whose *copyright* terms do not permit republication, and it refuses files whose
required credit we cannot fully assemble. A pass here means "the photograph is
licensed for reuse and we can display its credit", not "publishing this picture of
this person is lawful in your jurisdiction". The second question belongs to whoever
installs the pipeline, which is why the template ships un-hydrated and says so.

``Restrictions`` is the one field Commons uses to flag exactly this class of
problem — trademark, personality rights, non-free insignia — and a non-empty value
is treated as a refusal rather than a warning. It is the only machine-readable
signal available about the subject's rights, so it is not optional.

## Why an allowlist and not a denylist

Commons carries dozens of licence templates and gains more. A denylist fails open
on every template nobody has classified yet; an allowlist fails closed. For a
photograph of a real person, closed is the only defensible default.

"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, replace
from typing import Any

__all__ = [
    "DEFAULT_ALLOWED_LICENSES",
    "REASON_CREDIT_INCOMPLETE",
    "REASON_LICENSE_REFUSED",
    "REASON_LICENSE_UNKNOWN",
    "REASON_RESTRICTED",
    "Attribution",
    "RightsDecision",
    "attribution_required_for",
    "compose_credit_line",
    "evaluate_candidate_rights",
    "evaluate_rights",
    "licence_evidence_fragments",
    "license_code_from_openverse",
    "license_code_from_url",
    "plain_text",
]

REASON_LICENSE_UNKNOWN = "license_unknown"
REASON_LICENSE_REFUSED = "license_refused"
REASON_RESTRICTED = "restricted"
REASON_CREDIT_INCOMPLETE = "credit_incomplete"

#: Licence codes permitted by default, as Commons spells them in
#: ``extmetadata.License``.
#:
#: These are the terms that permit commercial reuse and redistribution with (at
#: most) attribution and share-alike. Deliberately EXCLUDED, each for a reason a
#: deployer should have to overrule on purpose:
#:
#: * ``*-nc-*`` — NonCommercial. Whether a media platform's use is commercial is a
#:   question about the deployment, not about the file, so it cannot be answered
#:   here and must not be assumed.
#: * ``*-nd-*`` — NoDerivatives. The presentation-art path may re-encode and a
#:   viewer may crop; a no-derivatives file cannot safely enter it.
#: * ``fair use`` / ``non-free`` — not a licence grant at all.
#: * bare ``cc-by-1.0`` / ``2.0`` variants ARE included: the obligations are the
#:   same shape and the credit fields are populated identically.
#:
#: ``pd`` covers Commons' public-domain umbrella (PD-old, PD-USGov, …). It is the
#: single most common case for historical figures and carries no obligation, which
#: is why ``AttributionRequired`` is false on those files and the credit gate below
#: does not demand a licence URL for them.
DEFAULT_ALLOWED_LICENSES: tuple[str, ...] = (
    "pd",
    "pdm",
    "cc0",
    "cc-by-1.0",
    "cc-by-2.0",
    "cc-by-2.5",
    "cc-by-3.0",
    "cc-by-4.0",
    "cc-by-sa-1.0",
    "cc-by-sa-2.0",
    "cc-by-sa-2.5",
    "cc-by-sa-3.0",
    "cc-by-sa-4.0",
    # ---- Not licences. Each is a rights DETERMINATION by a named party, and each
    # is on the list only because a source the report asks for depends on it. A
    # deployer who does not accept a determination as permission removes the code
    # and that source falls silent; nothing else changes.
    #
    # A work of the US federal government is not copyrighted in the US by statute
    # (17 U.S.C.). US-ONLY: other jurisdictions may treat it differently. What
    # NASA and the Senate Historical Office photographs arrive as.
    "us-government-work",
    # rightsstatements.org ``NoC-US``: the holding institution has determined the
    # work is free of copyright in the United States. US-only, like the above.
    "no-copyright-us",
    # The holding institution is unaware of any restriction — the Library of
    # Congress's "No known restrictions on publication", Flickr Commons' "No known
    # copyright restrictions", rightsstatements.org ``NKC``. The weakest of the
    # three: it is an absence of known claims, not a finding that none exist.
    "no-known-copyright",
)

#: Fields the key-art API makes mandatory when ``attributionRequired`` is set. Kept
#: here as well so the node refuses BEFORE fetching bytes and reports a reason,
#: rather than downloading an image and taking a 422 it cannot explain.
_REQUIRED_WHEN_CREDIT_DUE = ("creatorName", "licenseCode", "licenseUrl", "sourcePageUrl")

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")


def plain_text(value: Any, *, limit: int = 300) -> str:
    """Flatten a Commons HTML metadata value to displayable plain text.

    Commons returns ``Artist`` and ``Credit`` as HTML fragments — anchors, ``bdi``
    wrappers, sometimes an entire layout table. Three things have to happen and
    the order matters: unescape entities, drop tags, then collapse whitespace.
    Dropping tags first would turn ``&lt;b&gt;`` into a tag on the second pass.

    The de-duplication at the end is not cosmetic. Commons frequently nests the
    same text twice for its own display purposes (``<a>Foo</a><span>Foo</span>``),
    which flattens to "FooFoo" — observed live on *Linus Torvalds*, whose ``Artist``
    renders as "Unknown authorUnknown author". A credit line is shown to users, so
    it has to read correctly.
    """
    if value is None:
        return ""
    text = _TAG.sub(" ", html.unescape(str(value)))
    text = _WS.sub(" ", text).strip()
    text = _collapse_doubled(text)
    return text[:limit].strip()


def _collapse_doubled(text: str) -> str:
    """Collapse an exactly-doubled credit string.

    Commons nests the same text in two sibling elements for its own display
    purposes — ``<a>Unknown author</a><span>Unknown author</span>`` — and flattening
    that yields the value twice. **Measured live** on *Linus Torvalds*, whose
    ``Artist`` field reaches the credits register as
    ``"Unknown author Unknown author"``.

    Two separator cases, and the first version of this function only handled one.
    Because tags are replaced with a SPACE, the halves usually arrive space-joined
    and the total length is odd, so a plain midpoint split skipped it entirely and
    the doubled value shipped to the UI. Both the joined and the space-separated
    form are handled now.

    **Only a MULTI-WORD unit is collapsed.** ``"John John"`` is an exact adjacent
    repetition too, and it is a plausible human name; ``"Unknown author Unknown
    author"`` is not a name anybody has. Requiring the repeated unit to contain a
    space keeps the rule narrow enough that it cannot corrupt a real name, which
    matters because this text is displayed as an attribution.
    """
    stripped = text.strip()
    n = len(stripped)
    if n < 6:
        return text

    # "XX" — no separator.
    if n % 2 == 0:
        half = stripped[: n // 2]
        if half == stripped[n // 2 :] and " " in half.strip():
            return half.strip()

    # "X X" — a single separator character, which is the common case here.
    if n % 2 == 1:
        mid = n // 2
        if stripped[mid].isspace():
            half = stripped[:mid]
            if half == stripped[mid + 1 :] and " " in half.strip():
                return half.strip()

    return text


#: A Commons ``Credit`` value (the Information template's *Source*) that is nothing
#: but the labels of links ``plain_text`` has already stripped. Measured live on
#: *Sally Ride*: ``<a>Description page</a> (<a>direct image link</a>)`` reached the
#: credits register as "Description page ( direct image link )" — and because a
#: credit line is displayed INSTEAD of the creator, it hid "NASA" entirely.
_LINK_LABELS_ONLY = re.compile(
    r"^[\s()\[\].,;:|/\-–—]*(?:(?:description\s+page|direct\s+image\s+link|image\s+link|"
    r"direct\s+link|source|link|original|here)[\s()\[\].,;:|/\-–—]*)+$",
    re.IGNORECASE,
)


def compose_credit_line(creator: str | None, credit: str | None) -> str | None:
    """The credit line to send, or ``None`` to let the UI compose one from the creator.

    The UI shows ``creditLine`` VERBATIM and in place of ``creatorName`` (a source's
    pre-composed line must not be recomposed). Sources, though, fill their credit
    field with the HOLDING institution or the channel — "Flickr via Openverse",
    "NASA / JSC", "Library of Congress, Prints & Photographs Division …" — so sent
    as-is it would drop the creator a CC BY licence requires to be named. Hence:

    * a credit that is only link labels is dropped;
    * a credit that does not already name the creator is prefixed with them;
    * anything else is kept verbatim.
    """
    line = (credit or "").strip()
    if not line or _LINK_LABELS_ONLY.match(line):
        return None
    name = (creator or "").strip()
    if name and name.casefold() not in line.casefold():
        line = f"{name} / {line}"
    return line[:500]


#: Longest Commons ``Credit`` value still read as a credit rather than a template.
_MAX_COMMONS_CREDIT = 120


def _commons_credit_line(creator: str | None, credit: str | None) -> str | None:
    """Commons' ``Credit`` as a credit line — only when it is one.

    ``Credit`` is the Information template's *Source* field: where the file came
    from, not how to credit it. Measured live on *Grace Hopper*'s P18, it flattens to
    a U.S. Navy licence-tag message ("… This tag does not indicate the copyright
    status of the attached work … العربية ∙ বাংলা ∙ …" — the template's language
    menu) that was being displayed as her portrait's credit. Commons' own guidance
    is to credit the ``Artist`` with the licence and a link, which the UI composes
    from the other fields. So when there is an ``Artist``, no credit line is sent;
    when there is not, a short, plain ``Credit`` ("U.S. Navy") is still the best
    credit available and is kept.
    """
    if creator:
        return None
    line = (credit or "").strip()
    if len(line) > _MAX_COMMONS_CREDIT or "∙" in line or "commons:" in line.casefold():
        return None
    return compose_credit_line(None, line)


@dataclass(frozen=True)
class Attribution:
    """The credit to send to the key-art API, plus the provenance behind it.

    The first block is the CREDIT: what a viewer is shown and what the licence
    obliges. The second block is PROVENANCE: what the report calls "a durable
    provenance record" — which provider, which of its assets, which person, when the
    rights were checked, how, and the verbatim rights statement the decision rested
    on. It is stored with the art so a later revalidation can explain why a file was
    accepted, and so a takedown can find everything that came from one source.
    """

    creatorName: str | None = None  # noqa: N815 — mirrors the API's wire names
    creatorUrl: str | None = None  # noqa: N815
    creditLine: str | None = None  # noqa: N815
    licenseCode: str | None = None  # noqa: N815
    licenseUrl: str | None = None  # noqa: N815
    sourcePageUrl: str | None = None  # noqa: N815
    attributionRequired: bool = False  # noqa: N815
    modifications: tuple[str, ...] = ()
    # ---- provenance -------------------------------------------------------
    provider: str | None = None
    providerAssetId: str | None = None  # noqa: N815
    subjectId: str | None = None  # noqa: N815
    rightsCheckedAt: str | None = None  # noqa: N815
    rightsVerification: str | None = None  # noqa: N815
    rightsStatement: str | None = None  # noqa: N815

    def as_body(self) -> dict[str, Any]:
        """The request body fragment, omitting unset fields.

        ``None`` values are dropped rather than sent: the API's model forbids
        unknown keys and stores what it is given, so an explicit null would record
        "we looked and there is none" where the truth is "not applicable".
        """
        body: dict[str, Any] = {
            "attributionRequired": self.attributionRequired,
            "modifications": list(self.modifications),
        }
        for name in _BODY_FIELDS:
            value = getattr(self, name)
            if value:
                body[name] = value
        return body

    def missing_required(self) -> list[str]:
        """Which obligatory credit fields are absent. Empty when none are due."""
        if not self.attributionRequired:
            return []
        return [f for f in _REQUIRED_WHEN_CREDIT_DUE if not getattr(self, f, None)]

    def with_provenance(self, **fields: Any) -> Attribution:
        """A copy with provenance fields set. Credit fields cannot be changed here."""
        unknown = set(fields) - set(_PROVENANCE_FIELDS)
        if unknown:
            raise ValueError(f"not provenance fields: {sorted(unknown)}")
        return replace(self, **fields)


#: Every optional string field, in the order sent.
_BODY_FIELDS = (
    "creatorName",
    "creatorUrl",
    "creditLine",
    "licenseCode",
    "licenseUrl",
    "sourcePageUrl",
    "provider",
    "providerAssetId",
    "subjectId",
    "rightsCheckedAt",
    "rightsVerification",
    "rightsStatement",
)

_PROVENANCE_FIELDS = (
    "provider",
    "providerAssetId",
    "subjectId",
    "rightsCheckedAt",
    "rightsVerification",
    "rightsStatement",
)


@dataclass(frozen=True)
class RightsDecision:
    """Whether the file may be used, and the credit to publish with it."""

    allowed: bool
    reason: str
    attribution: Attribution | None = None
    #: Echoed for the run's output so a refusal names the licence it refused.
    license_code: str = ""
    restrictions: str = ""

    def as_report(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "licenseCode": self.license_code,
            "restrictions": self.restrictions,
        }


def _meta(extmetadata: Any, key: str) -> Any:
    """One ``extmetadata`` value, unwrapped from its ``{value, source}`` envelope."""
    if not isinstance(extmetadata, dict):
        return None
    entry = extmetadata.get(key)
    if isinstance(entry, dict):
        return entry.get("value")
    return entry


def _truthy(value: Any) -> bool:
    """Commons reports booleans as the strings ``"true"``/``"false"``."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().casefold() in {"true", "1", "yes"}


def _decide(
    code: str,
    *,
    restrictions: str,
    attribution: Attribution,
    allowed_licenses: tuple[str, ...],
) -> RightsDecision:
    """The four gates every source passes through, in cheapest-to-fail order.

    1. A licence code must be PRESENT. An absent one is refused, never assumed
       public domain — the most dangerous possible default.
    2. The code must be on the allowlist.
    3. No restriction may be flagged (see the module doc).
    4. If credit is obligatory, every required field must be assembled.

    Shared by Commons and every fallback provider, so no source can be admitted
    under a softer rule than another.
    """
    code = (code or "").strip().casefold()
    if not code:
        return RightsDecision(False, REASON_LICENSE_UNKNOWN, restrictions=restrictions)

    permitted = {str(c).strip().casefold() for c in allowed_licenses}
    if code not in permitted:
        return RightsDecision(
            False, REASON_LICENSE_REFUSED, license_code=code, restrictions=restrictions
        )

    if restrictions:
        # Trademark, personality rights, non-free insignia, a third-party copyright
        # notice. The only machine-readable signal about the SUBJECT's rights (or a
        # rights holder other than the provider), so it is a refusal.
        return RightsDecision(
            False, REASON_RESTRICTED, license_code=code, restrictions=restrictions
        )

    if attribution.missing_required():
        return RightsDecision(
            False,
            REASON_CREDIT_INCOMPLETE,
            attribution=attribution,
            license_code=code,
            restrictions=restrictions,
        )

    return RightsDecision(True, "allowed", attribution, license_code=code)


def evaluate_rights(
    extmetadata: Any,
    *,
    source_page_url: str = "",
    allowed_licenses: tuple[str, ...] = DEFAULT_ALLOWED_LICENSES,
    modifications: tuple[str, ...] = (),
) -> RightsDecision:
    """Decide whether a Commons file may be republished, and assemble its credit.

    Args:
        extmetadata: The ``imageinfo[0].extmetadata`` block.
        source_page_url: The file's Commons description page
            (``imageinfo[0].descriptionurl``), which is the attribution target.
        allowed_licenses: Permitted licence codes, lowercased.
        modifications: What we did to the original, for the CC "indicate changes"
            obligation. The node passes what it actually did.
    """
    code = str(_meta(extmetadata, "License") or "").strip().casefold()
    creator = plain_text(_meta(extmetadata, "Artist")) or None
    attribution = Attribution(
        creatorName=creator,
        creditLine=_commons_credit_line(
            creator, plain_text(_meta(extmetadata, "Credit"), limit=500)
        ),
        licenseCode=code or None,
        licenseUrl=str(_meta(extmetadata, "LicenseUrl") or "").strip() or None,
        sourcePageUrl=source_page_url.strip() or None,
        attributionRequired=_truthy(_meta(extmetadata, "AttributionRequired")),
        modifications=modifications,
        rightsStatement=plain_text(_meta(extmetadata, "LicenseShortName"), limit=200) or None,
    )
    return _decide(
        code,
        restrictions=plain_text(_meta(extmetadata, "Restrictions"), limit=200),
        attribution=attribution,
        allowed_licenses=allowed_licenses,
    )


def evaluate_candidate_rights(
    *,
    license_code: str | None,
    license_url: str | None = None,
    creator_name: str | None = None,
    creator_url: str | None = None,
    credit_line: str | None = None,
    source_page_url: str | None = None,
    restrictions: str = "",
    rights_statement: str | None = None,
    allowed_licenses: tuple[str, ...] = DEFAULT_ALLOWED_LICENSES,
    modifications: tuple[str, ...] = (),
) -> RightsDecision:
    """The same decision for a fallback provider's already-normalized fields.

    Whether credit is obligatory is derived from the LICENCE, never taken from the
    provider: ``attributionRequired`` on an aggregator's record is a claim about
    somebody else's licence, and CC BY requires credit regardless of what any API
    says about it.
    """
    code = (license_code or "").strip().casefold()
    creator = plain_text(creator_name) or None
    attribution = Attribution(
        creatorName=creator,
        creatorUrl=(creator_url or "").strip() or None,
        creditLine=compose_credit_line(creator, plain_text(credit_line, limit=500)),
        licenseCode=code or None,
        licenseUrl=(license_url or "").strip() or None,
        sourcePageUrl=(source_page_url or "").strip() or None,
        attributionRequired=attribution_required_for(code),
        modifications=modifications,
        rightsStatement=plain_text(rights_statement, limit=500) or None,
    )
    return _decide(
        code,
        restrictions=plain_text(restrictions, limit=200),
        attribution=attribution,
        allowed_licenses=allowed_licenses,
    )


# ---------------------------------------------------------------------------
# Normalizing every provider's rights vocabulary onto one set of codes
# ---------------------------------------------------------------------------

_CC_LICENSE_PATH = re.compile(
    r"creativecommons\.org/licenses/([a-z-]+)/(\d+(?:\.\d+)?)", re.IGNORECASE
)
_CC_PUBLIC_DOMAIN_PATH = re.compile(
    r"creativecommons\.org/publicdomain/(zero|mark)/(\d+(?:\.\d+)?)", re.IGNORECASE
)
_RIGHTS_STATEMENT_PATH = re.compile(
    r"rightsstatements\.org/(?:vocab|page)/([A-Za-z-]+)/", re.IGNORECASE
)

#: rightsstatements.org statements that assert there is no copyright to clear.
#: Every other statement there — ``InC``, ``InC-EDU``, ``InC-NC``, ``CNE``
#: ("copyright not evaluated"), ``UND`` ("undetermined") — maps to nothing, and
#: nothing is refused as ``license_unknown``. That is the point: "not evaluated"
#: is not permission.
_RIGHTS_STATEMENTS = {
    "noc-us": "no-copyright-us",
    "nkc": "no-known-copyright",
}


def license_code_from_url(url: str | None) -> str | None:
    """A licence or rights URI as one of this node's codes, or ``None``.

    Tolerant of every spelling live data uses: ``http``/``https``, a trailing
    slash or ``deed.en``, a jurisdiction port (``/licenses/by/3.0/us/`` is read as
    ``cc-by-3.0``, the family whose obligations it shares). A URI this does not
    recognise returns ``None``, and ``None`` is refused — an unrecognised rights
    statement is never read as permission.
    """
    if not url:
        return None
    text = str(url).strip()
    match = _CC_LICENSE_PATH.search(text)
    if match:
        return f"cc-{match.group(1).casefold()}-{match.group(2)}"
    match = _CC_PUBLIC_DOMAIN_PATH.search(text)
    if match:
        return "cc0" if match.group(1).casefold() == "zero" else "pdm"
    match = _RIGHTS_STATEMENT_PATH.search(text)
    if match:
        return _RIGHTS_STATEMENTS.get(match.group(1).casefold())
    return None


def license_code_from_openverse(license_name: str | None, version: str | None) -> str | None:
    """Openverse's ``license`` + ``license_version`` as one of this node's codes."""
    name = (license_name or "").strip().casefold()
    if not name:
        return None
    if name == "cc0":
        return "cc0"
    if name == "pdm":
        return "pdm"
    if not version:
        # A CC licence without a version cannot be credited correctly — which
        # licence text applies is exactly what the version says.
        return None
    return f"cc-{name}-{str(version).strip()}"


def attribution_required_for(code: str | None) -> bool:
    """Whether the licence obliges a credit. Every CC ``BY`` variant does."""
    return str(code or "").casefold().startswith("cc-by")


def licence_evidence_fragments(code: str | None) -> tuple[str, ...]:
    """Strings a landing page must contain to AGREE with an aggregator's claim.

    Used by landing-page verification: the doc's rights gate requires that "the
    rights statement agrees with the aggregator", and the cheapest honest test of
    agreement is that the original page links the same licence. Case-insensitive
    and scheme-free, because pages link ``http://`` and ``https://`` deeds alike.
    """
    code = str(code or "").casefold()
    if code.startswith("cc-") and code != "cc0":
        family, _, version = code[3:].rpartition("-")
        if family and version:
            return (f"creativecommons.org/licenses/{family}/{version}",)
    if code == "cc0":
        return ("creativecommons.org/publicdomain/zero/1.0",)
    if code == "pdm":
        return ("creativecommons.org/publicdomain/mark/1.0",)
    if code == "no-copyright-us":
        return ("rightsstatements.org/vocab/noc-us", "rightsstatements.org/page/noc-us")
    if code == "no-known-copyright":
        return ("rightsstatements.org/vocab/nkc", "rightsstatements.org/page/nkc")
    return ()

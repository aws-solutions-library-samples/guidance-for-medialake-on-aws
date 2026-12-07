"""Trying every enabled source in order, under one set of gates, within a budget.

Per provider:

1. **Credential.** A keyed provider with no bound integration is ``not_configured``
   and skipped. A bound but unreadable one, or one the provider rejects, is
   ``misconfigured``. Neither fails the run. Keys come from ``ctx.credentials`` and go
   out only as ``auth=`` on ``ctx.external_http``, to the provider's declared hosts.
2. **Applicability.** Congress needs a Bioguide id; Commons needs a ``P18``.
3. **Search.** A transport failure is ``unavailable`` and is remembered, because it
   changes what "nothing found" means.
4. **Gates, identically for every source.** Identity (:mod:`matching`, skipped only
   for a curated Commons ``P18``), then rights (:mod:`rights`). Survivors are ranked
   by the evidence they were accepted on.
5. **Verification and bytes, for the best few only.** An aggregator's licence claim
   is checked against the original page (:mod:`verify`); then each offered URL is
   fetched until one clears the byte policy.

The first provider to yield a storable, verified image wins.

## What "nothing found" means

If nothing was found AND some provider was unavailable or errored, the search was
incomplete, and :attr:`SearchOutcome.incomplete` says so. The handler turns that into
a failed run rather than a clean "no portrait exists" — reporting a rate-limited
source as an absent portrait would be a lie that looks like a result. A provider that
is merely not configured does not make a search incomplete: that is a deployment
decision, not a fault.

"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any

from imagebytes import MAX_BYTES, ImageCheck, check_policy, strip_metadata
from matching import MatchDecision, Subject, evaluate_match
from node_middleware import FetchRefusedError, NodeCredentialError, TransientFetchError
from provider_errors import ProviderNoResult
from providers.base import (
    VERIFY_LANDING,
    ImageCandidate,
    Provider,
    ProviderAuthError,
    ProviderContext,
)
from rights import RightsDecision, evaluate_candidate_rights
from verify import Verification, now_iso, verify_landing
from wikisource import WikiTransportError

__all__ = [
    "Attempt",
    "Found",
    "SearchOutcome",
    "find_portrait",
]

logger = logging.getLogger(__name__)

#: How many accepted candidates per provider get the expensive steps (a landing
#: page, then image downloads). The rest are reported as ranked but unexamined.
MAX_EXAMINED_PER_PROVIDER = 3
#: Rejections kept per provider in the report — enough to review, bounded in size.
#: The cap applies to the SCREENING stages only (identity, rights). A rejection at a
#: later stage — verification, image — is always kept: it is about a candidate that
#: passed every gate, so it is the one reason a reviewer most needs, and there are
#: at most MAX_EXAMINED_PER_PROVIDER candidates that can reach it. Under a single
#: cap, twelve identity refusals hid why DPLA's one accepted Shirley Chisholm
#: photograph was dropped (its landing page linked a different licence).
MAX_REPORTED_REJECTIONS = 12
_LATE_STAGES = frozenset({"verification", "image"})
#: How far a candidate got before it was refused, in the order the gates run. The
#: run's top-level reason is the furthest one reached: the closest miss.
_STAGE_ORDER = {"identity": 0, "rights": 1, "verification": 2, "image": 3}
#: A provider is not started with less than this left in the budget.
MIN_SECONDS_PER_PROVIDER = 8.0
#: Downloads may exceed the storage limit slightly, since stripping metadata can
#: bring an image back under it. Anything larger is refused before it is read.
MAX_DOWNLOAD_BYTES = MAX_BYTES + 256 * 1024

STATUS_FOUND = "found"
STATUS_NONE = "none"
STATUS_NOT_CONFIGURED = "not_configured"
STATUS_NOT_APPLICABLE = "not_applicable"
STATUS_MISCONFIGURED = "misconfigured"
STATUS_UNAVAILABLE = "unavailable"
STATUS_ERROR = "error"
STATUS_SKIPPED_BUDGET = "budget_exhausted"
STATUS_NOT_REACHED = "not_reached"

#: Outcomes that make an empty search INCOMPLETE rather than conclusive.
_INCOMPLETE = frozenset({STATUS_UNAVAILABLE, STATUS_ERROR, STATUS_SKIPPED_BUDGET})

#: Notes that describe an attempt for a reader but say nothing specific about WHY
#: nothing was used. They must never become the run's headline reason — a test
#: caught "no candidates" displacing ``no_image`` exactly that way.
NOTE_NO_CANDIDATES = "no candidates"
NOTE_NOTHING_STORABLE = "no accepted candidate could be verified and stored"
_GENERIC_NOTES = frozenset({NOTE_NO_CANDIDATES, NOTE_NOTHING_STORABLE})


@dataclass
class Attempt:
    """What one provider did."""

    provider: str
    status: str
    reason: str = ""
    candidates: int = 0
    accepted: int = 0
    rejections: list[dict[str, Any]] = field(default_factory=list)
    #: The first rights / image refusal's full report, for review surfaces.
    first_rights: dict[str, Any] | None = None
    first_image: dict[str, Any] | None = None
    #: A transient failure AFTER the search itself succeeded — an image host or a
    #: landing page that was down. It makes an empty result inconclusive exactly as
    #: an unavailable search does: the Commons image host timing out must not be
    #: reported as "this person has no usable portrait".
    transient: str = ""

    def reject(self, candidate: ImageCandidate, stage: str, reason: str, **detail: Any) -> None:
        screening = sum(1 for r in self.rejections if r["stage"] not in _LATE_STAGES)
        if stage in _LATE_STAGES or screening < MAX_REPORTED_REJECTIONS:
            self.rejections.append(
                {
                    "assetId": candidate.provider_asset_id,
                    "title": candidate.title[:120],
                    "stage": stage,
                    "reason": reason,
                    **detail,
                }
            )

    def as_report(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "status": self.status,
            "reason": self.reason,
            "candidates": self.candidates,
            "accepted": self.accepted,
            "rejections": self.rejections,
            **({"transient": self.transient} if self.transient else {}),
        }


@dataclass(frozen=True)
class Found:
    candidate: ImageCandidate
    rights: RightsDecision
    match: MatchDecision
    verification: Verification
    image: bytes
    check: ImageCheck
    image_url: str


@dataclass
class SearchOutcome:
    found: Found | None
    attempts: list[Attempt]

    @property
    def incomplete(self) -> bool:
        return self.found is None and any(
            a.status in _INCOMPLETE or a.transient for a in self.attempts
        )

    def failing_providers(self) -> list[str]:
        return [
            f"{a.provider} ({a.status}: {a.transient or a.reason})"
            for a in self.attempts
            if a.status in _INCOMPLETE or a.transient
        ]

    def first_reason(self) -> str:
        """The most specific reason nothing was used — for the run's top-level reason.

        The FIRST provider that had something to say decides it, in provider order:
        a Commons licence refusal is more useful to a reader than "no image" from
        eight sources after it. Within that provider, the candidate that got
        furthest decides — a landing page that could not be read explains more
        than the licence-less result that happened to come first.
        """
        for attempt in self.attempts:
            if attempt.rejections:
                closest = max(attempt.rejections, key=lambda r: _STAGE_ORDER.get(r["stage"], 0))
                return str(closest["reason"])
            if (
                attempt.status == STATUS_NONE
                and attempt.reason
                and attempt.reason not in _GENERIC_NOTES
            ):
                return attempt.reason
        return "no_image"


def _modifications(
    candidate: ImageCandidate, used_url: str, raw: bytes, clean: bytes
) -> tuple[str, ...]:
    """What was ACTUALLY done to the original, for the CC "indicate changes" duty.

    "scaled" when the bytes are a derivative the node asked for rather than the
    provider's first-offered original; "metadata removed" only when the strip
    changed anything. Commons always serves a scaled thumbnail.
    """
    mods: list[str] = []
    if (
        candidate.provider == "commons"
        or used_url != candidate.image_urls[0]
        or any(
            token in used_url
            for token in (
                "max=",
                "~medium",
                "~small",
                "/thumb",
                "_b.",
                "_c.",
                "_z.",
                "v.jpg",
                ",/0/default.",  # a IIIF rendition requested at a width
            )
        )
    ):
        mods.append("scaled")
    if clean != raw:
        mods.append("metadata removed")
    return tuple(mods)


def _rights_for(candidate: ImageCandidate, allowed: tuple[str, ...]) -> RightsDecision:
    if candidate.precomputed_rights is not None:
        return candidate.precomputed_rights
    return evaluate_candidate_rights(
        license_code=candidate.license_code,
        license_url=candidate.license_url,
        creator_name=candidate.creator_name,
        creator_url=candidate.creator_url,
        credit_line=candidate.credit_line,
        source_page_url=candidate.source_page_url,
        restrictions=candidate.restrictions,
        rights_statement=candidate.rights_statement,
        allowed_licenses=allowed,
    )


def find_portrait(
    subject: Subject,
    providers: list[Provider],
    *,
    fetcher: Any,
    wiki: Any,
    credentials: Any,
    allowed_licenses: tuple[str, ...],
    image_filename: str | None,
    thumb_width: int = 800,
    max_results: int = 20,
) -> SearchOutcome:
    """Search ``providers`` in order; return the first storable, verified portrait."""
    attempts: list[Attempt] = []
    for index, provider in enumerate(providers):
        left = fetcher.remaining()
        if left is not None and left < MIN_SECONDS_PER_PROVIDER:
            for rest in providers[index:]:
                attempts.append(Attempt(rest.id, STATUS_SKIPPED_BUDGET, "search budget spent"))
            break
        attempt, found = _try_provider(
            provider,
            subject,
            fetcher=fetcher,
            wiki=wiki,
            credentials=credentials,
            allowed=allowed_licenses,
            image_filename=image_filename,
            thumb_width=thumb_width,
            max_results=max_results,
        )
        attempts.append(attempt)
        if found is not None:
            for rest in providers[index + 1 :]:
                attempts.append(Attempt(rest.id, STATUS_NOT_REACHED))
            return SearchOutcome(found, attempts)
    return SearchOutcome(None, attempts)


def _try_provider(
    provider: Provider,
    subject: Subject,
    *,
    fetcher: Any,
    wiki: Any,
    credentials: Any,
    allowed: tuple[str, ...],
    image_filename: str | None,
    thumb_width: int,
    max_results: int,
) -> tuple[Attempt, Found | None]:
    attempt = Attempt(provider.id, STATUS_NONE)

    auth = None
    if provider.key_field:
        # ``ctx.credentials``: None when nothing is bound; a NodeCredentialError when
        # something IS bound and cannot be read — a broken binding is reported as
        # such, never as the absence of one.
        try:
            credential = credentials.optional(provider.key_field)
        except NodeCredentialError as exc:
            attempt.status, attempt.reason = STATUS_MISCONFIGURED, str(exc)
            return attempt, None
        if credential is None:
            attempt.status = STATUS_NOT_CONFIGURED
            attempt.reason = f"no integration bound to '{provider.key_field}'"
            return attempt, None
        auth = provider.auth_for(credential)

    ctx = ProviderContext(
        fetcher=fetcher,
        auth=auth,
        max_results=max_results,
        allowed_licenses=allowed,
        wiki=wiki,
        image_filename=image_filename,
        thumb_width=thumb_width,
    )
    if not provider.applicable(subject, ctx):
        attempt.status = STATUS_NOT_APPLICABLE
        attempt.reason = "no_image" if provider.id == "commons" else "not applicable"
        return attempt, None

    try:
        candidates = provider.search(subject, ctx)
    except ProviderNoResult as exc:
        attempt.reason = exc.reason
        return attempt, None
    except ProviderAuthError as exc:
        attempt.status, attempt.reason = STATUS_MISCONFIGURED, str(exc)
        return attempt, None
    except (TransientFetchError, FetchRefusedError) as exc:
        attempt.status, attempt.reason = STATUS_UNAVAILABLE, str(exc)
        return attempt, None
    except Exception as exc:  # noqa: BLE001 — recorded, logged, and fails the run below
        logger.exception("resolve-person-portrait: provider %s raised", provider.id)
        attempt.status, attempt.reason = STATUS_ERROR, f"{type(exc).__name__}: {exc}"[:300]
        return attempt, None

    attempt.candidates = len(candidates)
    if not candidates:
        attempt.reason = attempt.reason or NOTE_NO_CANDIDATES
        return attempt, None

    accepted: list[tuple[int, int, ImageCandidate, MatchDecision, RightsDecision]] = []
    for order, candidate in enumerate(candidates):
        if candidate.curated_depiction:
            match = MatchDecision(True, "accepted", ("curated_depiction",), 10)
        else:
            match = evaluate_match(subject, candidate.text())
            if not match.accepted:
                attempt.reject(candidate, "identity", match.reason)
                continue
        rights = _rights_for(candidate, allowed)
        if not rights.allowed:
            attempt.reject(
                candidate, "rights", rights.reason, licenseCode=rights.license_code or None
            )
            if attempt.first_rights is None:
                attempt.first_rights = rights.as_report()
            continue
        accepted.append((match.score, -order, candidate, match, rights))

    attempt.accepted = len(accepted)
    accepted.sort(key=lambda row: (row[0], row[1]), reverse=True)

    for _, _, candidate, match, rights in accepted[:MAX_EXAMINED_PER_PROVIDER]:
        found = _examine(provider, candidate, match, rights, ctx, attempt, fetcher, wiki)
        if found is not None:
            attempt.status = STATUS_FOUND
            return attempt, found
    if accepted and not attempt.reason:
        attempt.reason = NOTE_NOTHING_STORABLE
    return attempt, None


def _examine(
    provider: Provider,
    candidate: ImageCandidate,
    match: MatchDecision,
    rights: RightsDecision,
    ctx: ProviderContext,
    attempt: Attempt,
    fetcher: Any,
    wiki: Any,
) -> Found | None:
    """Verify one accepted candidate's rights claim, then find a storable rendition."""
    if candidate.verification == VERIFY_LANDING:
        verification = verify_landing(
            landing_url=candidate.source_page_url,
            license_code=rights.license_code,
            fetcher=fetcher,
            wiki=wiki,
        )
        if not verification.ok:
            attempt.reject(
                candidate, "verification", verification.reason, method=verification.method
            )
            if verification.transient:
                attempt.transient = attempt.transient or "landing page unavailable"
            return None
        if verification.authoritative_rights is not None:
            # The original record's decision replaces the aggregator's claim, credit
            # included: Openverse's ``creator`` for a Commons file is its own scrape of
            # the page, while the Commons ``Artist`` field is the credit the licence
            # actually requires. (An aggregator claim that already fails the rights
            # gate never gets here — conservative, since the copy is all we saw first.)
            rights = verification.authoritative_rights
    else:
        method = "commons-api" if candidate.provider == "commons" else candidate.verification
        verification = Verification(True, method, checked_at=now_iso())

    for url in candidate.image_urls:
        try:
            raw = provider.fetch_image(url, ctx, MAX_DOWNLOAD_BYTES)
        except FetchRefusedError as exc:
            attempt.reject(candidate, "image", "image_unfetchable", detail=str(exc)[:160])
            continue
        except (TransientFetchError, WikiTransportError) as exc:
            # Keep trying other renditions and candidates — but remember it, so an
            # empty result is reported as inconclusive rather than as an absence.
            attempt.reject(candidate, "image", "image_unfetchable")
            attempt.transient = attempt.transient or f"image host unavailable: {exc}"[:200]
            continue
        if not raw:
            attempt.reject(candidate, "image", "image_unfetchable")
            continue
        clean = strip_metadata(raw)
        check = check_policy(clean)
        if not check.ok:
            attempt.reject(
                candidate,
                "image",
                check.reason,
                width=check.width,
                height=check.height,
                sizeBytes=check.size_bytes,
            )
            if attempt.first_image is None:
                attempt.first_image = check.as_report()
            continue
        attribution = replace(
            rights.attribution,
            modifications=_modifications(candidate, url, raw, clean),
        ).with_provenance(
            provider=candidate.provider,
            providerAssetId=candidate.provider_asset_id[:300] or None,
            rightsCheckedAt=verification.checked_at,
            rightsVerification=verification.method,
        )
        return Found(
            candidate=candidate,
            rights=replace(rights, attribution=attribution),
            match=match,
            verification=verification,
            image=clean,
            check=check,
            image_url=url,
        )
    return None

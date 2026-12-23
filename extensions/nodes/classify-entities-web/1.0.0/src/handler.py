"""Classify Entities with Web Search node handler (1.3.2; the design notes below are 1.2.0's).

1.3.2 searches through the shared client, ``medialake_node_core.web_search``: the same
call, fault classes and text neutralisation as the Web Search node. Behaviour is
unchanged.

**What problem this solves.** The lower-third pipeline takes names from a transcript and
from on-screen captions, and the type of each entity is decided by the list the
extraction model put it in. So a company named in speech becomes a ``person`` (the
extraction has no organisation list for mentions), and a transcription error ("Dara
Hartfeld" for "Dara Hartfield") becomes the entity's name. This node sits between
``merge-onscreen-names`` and ``collect-entities`` and fixes both before any entity
exists: correcting afterwards would mean retyping an indexed, graphed entity.

**How.** It collects every named participant, affiliation, mention and on-screen
speaker, groups the spellings of one name (union-find over case-folded strings), and
for each group either reuses a web verdict an exactly matching entity already carries
(the Entity Service is the only cache) or calls AgentCore ``InvokeWebSearch`` once.
A model classifies the results in batches through the Models Service. A verdict is
applied only when it passes every gate: a valid shape, a confidence at or above
``minConfidence``, at least one cited URL that the search really returned, and a
rename guard (a shared word of three or more letters, or a ``SequenceMatcher`` ratio of
at least ``minRenameSimilarity``). Self-reported confidence is weak evidence, so it is
one gate of four, never the only one.

**What it never does.** It never fails the step because of web search, the classifier
or an Entity Service read: those keep the extracted name and are counted. A
configuration fault (access denied, unknown tool, an SDK without the operation, no
Models Service) stops further calls in the run, logs ONE error naming the remedy and
reports ``status: degraded``. It never writes a search result's text anywhere: the
extract lives in memory and in the classifier request only, and the step's recorded
calls (``calls.json``) keep its length instead. It never rewrites a
``role``. Only a wiring fault (no analysis object, a parameter out of bounds) raises.

**A card's organisation is locked (1.1.0).** 1.0.0 searched an affiliation alone, as
the transcript spelled it. On a real programme the card read "DOKK SOLUTIONS", the
transcript "Dock Solutions", and the search for "Dock Solutions" returned a same-name
drilling company; the classifier said the match was uncertain, every gate passed, and
three of its pages became the entity's sources. ``merge-onscreen-names`` 1.4.0 now
writes the card's spelling with ``affiliation_source: lower_third`` and keeps the
spoken one as ``affiliation_as_spoken``. Here such an affiliation is *locked*:

* its group is searched under the locked spelling, and the spoken one joins the group
  as an alternate;
* an affiliation group that belongs to one person is searched with that person's name
  ("Dokk Solutions Karin Dahlin"); one shared by several people keeps the bare name;
* a verdict is applied only when its canonical name is the same organisation as the
  locked spelling (same letter-and-digit words, a trailing legal suffix dropped);
  otherwise nothing is written (``ocr_name_differs``), because its type and sources
  describe another body. A locked spelling changes only its letter case;
* an existing entity is reused only through the locked spelling.

A verdict whose ``reason`` says it is ``uncertain`` or ``unclear`` is not applied
(``uncertain_reason``); ``rejectUncertainVerdicts`` false turns that off.

**1.2.0.** On a real programme the web step confirmed the anchor's ASR
spelling "Haylee Ryons" from a TikTok profile and a bakery although her card read
"HAILEY REINZ", and a WAF block left five names unchecked under ``status: ok``.

* **A person's card name is locked** (``lockCardNames``). A participant whose name a
  verified card gave or confirmed (``name_source: lower_third``,
  ``name_on_screen_verified``) is searched under that name, the classifier sees only
  its spellings, a person verdict naming someone else is ``card_name_differs``, and
  only a letter-case change is applied. Unlocked spellings in its group take the card
  name in every outcome; reuse goes only through the card name.
* **Titles leave web names** and ``name_before_web`` is not written when another alias
  field holds the same value.
* **Requests stay small and clean.** Result text and titles lose path-traversal syntax
  before any request is built; snippets are cut to ``snippetChars`` and batches packed
  under ``maxRequestBytes`` (8 KB: the WAF then inspects the whole body).
* **A 403 is retried** as two halves, then with titles and URLs only
  (``retryBlockedBatches``); a run with any errored group reports ``partial`` and
  ``errored_reasons``.
* **Spoken companies** in ``mentioned_organizations`` are verified in place (at most
  ``maxOrganizationSearches`` per run); a participant judged a company loses that name.
* **Wider doubt and same-subject citations**: more doubt phrases are refused, and the
  prompt's ``same_subject`` / ``excluded_results`` fields (when present) refuse mixed
  results and drop excluded citations.

**1.3.0.** On a real programme Claude Haiku 5.5 answered 14 of
24 calls with one schema-valid placeholder verdict, under a native structured-output
contract that made it decode the schema's keys in alphabetical order.

* **A text answer is checked here.** Prompt 2.0.0 declares no output contract, so the
  answer arrives as text and the Models Service checks nothing. Each verdict is checked
  against the prompt's verdict schema (required fields, types, enums, lengths, no other
  keys); an entry that fails is dropped. ``output.object`` is read as before.
* **An incomplete answer is asked again once** (``retryIncompleteAnswers``). A group the
  answer did not cover, or covered with a placeholder (a reason that says nothing,
  confidence 0, no URL), is sent again with the batch's other unanswered groups in one call. What is
  still unanswered ends ``invalid_verdict``.
* **An organisation verdict always writes an orgType**: ``organization`` with
  ``org_type`` none or absent writes ``other``.

**1.3.1.** The re-ask of a one-candidate batch came back as a correct verdict in a bare
JSON array (``[{...}]``), not ``{"verdicts": [...]}``, and 1.3.0 dropped it. A text
answer that is an array of one to ten objects is now read as the verdict list; each
entry is checked exactly as before.
"""

from __future__ import annotations

import copy
import difflib
import json
import logging
import os
import re
import sys
import threading
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlparse

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only outside Lambda
    from pathlib import Path

    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    sys.path.insert(0, str(_LAYER))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

from medialake_node_core import call_recorder  # noqa: E402
from medialake_node_core.errors import NodePermanentError  # noqa: E402
from medialake_node_core.web_search import WebSearchClient  # noqa: E402

logger = logging.getLogger(__name__)

NODE = "classify-entities-web"
COMPLETED_EVENT = "CLASSIFY_ENTITIES_WEB_COMPLETED"

#: The AWS-managed web search tool. Must match ``WEB_SEARCH_TOOL_ID`` in
#: ``shared_utilities.web_search_features``, which scopes the pipeline role's grant.
WEB_SEARCH_ID = "web-search.v1"
NAME_SOURCE_WEB = "web_search"

#: Clocks, module-level so a test can replace them (or set ``ctx.clock``).
_now = time.monotonic
_utcnow = lambda: datetime.now(UTC)  # noqa: E731

_UNNAMED = re.compile(r"^(speaker|spk|unknown|unidentified)[\s_-]*\d*$", re.IGNORECASE)
_LETTER_TOKEN = re.compile(r"[^\W\d_]+")
_WORD_TOKEN = re.compile(r"[^\W_]+")
#: Words in a verdict's own reason that mean the classifier did not decide. A weak,
#: English signal on model prose, used only to refuse. Measured on the 53 example
#: reasons in tests/fixtures/classifier_reasons.json it refuses exactly the two wrong
#: confirmations. "different person", "unrelated", "different subject" and "not the
#: same" are left out: three correct verdicts use them to exclude one other result,
#: which ``excluded_results`` now carries (1.2.0).
_UNCERTAIN = re.compile(
    r"\b(?:uncertain|uncertainty|unclear|not necessarily|may refer to"
    r"|may or may not (?:be|refer to)|might refer to|could refer to"
    r"|cannot confirm|can['\u2019]t confirm|cannot be confirmed|unable to confirm"
    r"|not confirmed|possibly|with the same name|share the same name"
    r"|sharing the same name|of the same name|same-name|homonyms?|namesakes?)\b",
    re.IGNORECASE,
)
#: What merge-onscreen-names writes on a person name taken from, or confirmed by, a
#: verified name card (1.5.0): such a name keeps its letters here (1.2.0).
_NAME_SOURCE_CARD = "lower_third"
#: Status codes that mean the request was refused before the model saw it: an API
#: Gateway WAF block arrives as a bare 403 (1.2.0).
_BLOCKED_STATUS = 403
#: What ``ModelsClient`` adds to the body this node passes, kept free in the budget.
_CLIENT_RESERVE_BYTES = 768
#: The shortest snippet a group that alone exceeds the budget is cut to before it is
#: sent with titles and URLs only.
_MIN_SNIPPET = 80
#: A trailing legal form that does not make an organisation another one.
_LEGAL_SUFFIXES = frozenset(
    {"llc", "inc", "ltd", "corp", "corporation", "co", "plc", "gmbh", "ag", "sa"}
)
#: What merge-onscreen-names 1.4.0 writes on an affiliation taken from a name card.
_AFFILIATION_SOURCE_CARD = "lower_third"
_VIOLATION_ENTRY = re.compile(r"verdicts(?:/|\.|\[)(\d+)")

_MAX_NAME = 200
_MAX_QUERY = 200
_MAX_TEXT = 600
_MAX_OUTCOMES = 200
_REUSE_PAGE_SIZE = 20
_REUSE_MAX_READS = 3
#: The default binding: every version of the prompt's current major.
_DEFAULT_RANGE = "^1"

_VERDICTS = frozenset({"person", "organization", "brand", "ambiguous", "not_found"})
_NAMED_VERDICTS = frozenset({"person", "organization", "brand"})
_ORG_TYPES = frozenset(
    {
        "none",
        "company",
        "brand",
        "broadcaster",
        "government",
        "political_party",
        "nonprofit",
        "sports_team",
        "education",
        "other",
    }
)
_EFFORTS = ("none", "low", "medium", "high")

#: Search errors that mean the run cannot search at all, with the degraded reason and the
#: remedy the one ERROR names.
_CONFIG_FAULTS = {
    "AccessDeniedException": (
        "access_denied",
        "grant bedrock-agentcore:InvokeWebSearch on tool/web-search.v1 in the pipeline role "
        "and the permissions boundary (redeploy the pipelines stack, then the pipeline)",
    ),
    "ResourceNotFoundException": (
        "tool_not_found",
        f"check that the web search tool id {WEB_SEARCH_ID!r} exists in this Region",
    ),
}
_SDK_REMEDY = "redeploy layers: the Lambda's boto3 has no bedrock-agentcore invoke_web_search"
_RECORDER_REMEDY = (
    "redeploy layers: the node-middleware layer has no call_recorder.add_filter, so the "
    "step's recorded calls would keep the search-result text"
)

#: Report counters, in report order. Also the only keys the completion log carries.
_COUNTERS = (
    "groups",
    "searched",
    "reused",
    "renamed",
    "retyped",
    "confirmed",
    "kept",
    "kept_similarity",
    "kept_ocr",
    "kept_uncertain",
    "kept_card",
    "kept_mixed",
    "kept_cap",
    "errored",
    "skipped_unnamed",
    "lookup_errors",
    "classifier_calls",
    "classifier_blocked",
    "classified_from_titles",
    "classifier_incomplete",
    "classified_on_retry",
    "snippets_neutralized",
    "snippets_shortened",
    "max_request_bytes",
    "participants_unnamed",
)

#: Why a group ended ``errored``; ``errored_reasons`` lists the ones present.
_ERROR_REASONS = (
    "search_error",
    "classify_error",
    "classify_blocked",
    "invalid_verdict",
    "time_budget",
    "web_search_unavailable",
)

# ---------------------------------------------------------------------------
# Titles (1.2.0) — copied verbatim from merge-onscreen-names 1.5.0
# ---------------------------------------------------------------------------
# A test loads the merge module by path and asserts these constants and the function's
# outputs agree, as _same_person is kept identical between merge and collect.

_HONORIFICS = frozenset(
    {
        "adm",
        "amb",
        "capt",
        "cmdr",
        "col",
        "cpt",
        "dr",
        "fr",
        "gen",
        "gov",
        "govs",
        "hon",
        "lt",
        "maj",
        "mr",
        "mrs",
        "ms",
        "mx",
        "pres",
        "prof",
        "rep",
        "reps",
        "rev",
        "sec",
        "sen",
        "sens",
        "sgt",
    }
)

_TITLE_WORDS = frozenset(
    {
        "ambassador",
        "admiral",
        "chair",
        "chairman",
        "chairwoman",
        "congressman",
        "congresswoman",
        "general",
        "governor",
        "judge",
        "justice",
        "lieutenant",
        "mayor",
        "president",
        "representative",
        "secretary",
        "senator",
        "speaker",
        "vice",
    }
)

_MAX_TITLES = 2

_GLUED_TITLE = re.compile(r"^([A-Za-z]{2,5})\.(\S+)$")

_MAX_NAME_CHARS = 200


def _split_title(
    name: str,
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
    title_words: frozenset[str] | set[str] = _TITLE_WORDS,
) -> tuple[str, str]:
    """``(title, rest)``: the leading printed titles of a name, and the name without them.

    An abbreviation goes when one token remains, glued to the name by its dot too
    ("Rep.Bryce Donnelly"); a full title word only when two remain ("Judge Reinholt"
    stays whole); at most two leading titles. Copied from merge-onscreen-names 1.5.0.
    """
    if not isinstance(name, str):
        return "", ""
    text = " ".join(name.split())
    if not text or len(text) > _MAX_NAME_CHARS:
        return "", text
    tokens = text.split(" ")
    titles: list[str] = []
    while len(titles) < _MAX_TITLES and tokens:
        glued = _GLUED_TITLE.match(tokens[0])
        if glued and glued.group(1).casefold() in honorifics:
            tokens = [glued.group(1) + ".", glued.group(2), *tokens[1:]]
        if len(tokens) < 2:
            break
        key = tokens[0].rstrip(".").casefold()
        if key in honorifics:
            titles.append(tokens[0])
            tokens = tokens[1:]
            continue
        if key in title_words and len(tokens) >= 3:
            titles.append(tokens[0])
            tokens = tokens[1:]
            continue
        break
    return " ".join(titles), " ".join(tokens)


def _person_key(name: Any) -> str:
    """A person's identity for the card lock: the case-folded letters of the
    title-free name, spaces and punctuation dropped ("HAILEY REINZ" -> "haileyreinz")."""
    rest = _split_title(_clean(name))[1]
    return "".join(ch for ch in rest.casefold() if ch.isalpha())


def _same_card_person(canonical: str, card: str) -> bool:
    """Whether a verdict's name is the card's person: the same person key, or every
    word of the card in it ("Kacie Boyle Brand" for "Kacie Brand")."""
    if _person_key(canonical) == _person_key(card):
        return True
    ours = set(_LETTER_TOKEN.findall(_split_title(canonical)[1].casefold()))
    theirs = set(_LETTER_TOKEN.findall(_split_title(card)[1].casefold()))
    return bool(theirs) and theirs <= ours


# ---------------------------------------------------------------------------
# Path traversal in result text (1.2.0)
# ---------------------------------------------------------------------------

_DOT = r"(?:\.|%2e|%252e|%c0%ae|%e0%80%ae|\uff0e)"
_SEP = r"(?:/|\\|%2f|%5c|%252f|%255c|%c0%af|%c1%9c|\uff0f|\uff3c)"
#: A run of two or more dots followed by separators: "../", "..\\", "%2e%2e%2f", "....//".
_TRAVERSAL = re.compile(rf"{_DOT}{{2,}}\s*{_SEP}+", re.IGNORECASE)
#: Well-known system files, matched with their separator. A closed, best-effort list:
#: AWS documents only the ``../../`` example for GenericLFI_BODY, so the 1.2.0 two-halves retry is the
#: guarantee and this is the first line.
_SYSTEM_FILES = re.compile(
    rf"\b(etc){_SEP}(passwd|shadow|hosts|group)\b|\b(proc){_SEP}(self)\b"
    rf"|\b(win|boot)\.(ini)\b|{_SEP}(?=system32\b)",
    re.IGNORECASE,
)
_TRAVERSAL_PASSES = 3


def _neutralize(text: Any) -> str:
    """Result text with path-traversal syntax removed, every word kept.

    A dot run followed by separators becomes one space (repeated, at most three
    passes, so "....//" goes too); the separator inside a well-known system file name
    becomes a space ("etc/passwd" -> "etc passwd"). Whether a page is about a person,
    an organisation or a brand, and how the name is spelled, is never carried by
    relative-path syntax, so this cannot change a classification. URLs are not passed
    through it: a citation must equal a returned URL exactly.
    """
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else ""
    out = text
    for _ in range(_TRAVERSAL_PASSES):
        cleaned = _TRAVERSAL.sub(" ", out)
        if cleaned == out:
            break
        out = cleaned

    def spaced(match: re.Match[str]) -> str:
        parts = [g for g in match.groups() if g]
        return " ".join(parts) if parts else " "

    return _SYSTEM_FILES.sub(spaced, out)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _number(
    config: dict[str, Any], name: str, default: float, lo: float, hi: float, *, integer: bool
):
    raw = config.get(name)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise NodePermanentError(f"{NODE}: {name} must be a number, got {raw!r}")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError(f"{NODE}: {name} must be a number, got {raw!r}") from exc
    if integer and value != int(value):
        raise NodePermanentError(f"{NODE}: {name} must be a whole number, got {raw!r}")
    if not lo <= value <= hi:
        raise NodePermanentError(f"{NODE}: {name} must be between {lo:g} and {hi:g}, got {raw!r}")
    return int(value) if integer else value


def _text(config: dict[str, Any], name: str, default: str) -> str:
    raw = config.get(name)
    if raw is None:
        return default
    if not isinstance(raw, str):
        raise NodePermanentError(f"{NODE}: {name} must be text, got {raw!r}")
    return raw.strip()


def _flag(config: dict[str, Any], name: str, default: bool) -> bool:
    raw = config.get(name)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.strip().lower() in ("true", "false"):
        return raw.strip().lower() == "true"
    raise NodePermanentError(f"{NODE}: {name} must be true or false, got {raw!r}")


def _settings(config: dict[str, Any]) -> dict[str, Any]:
    """Every parameter, defaulted and bounds-checked. An out-of-range value is a wiring
    fault (the save-time config schema enforces the same bounds), so it raises."""
    if not config.get("model"):
        raise NodePermanentError(f"{NODE}: 'model' is required")
    prompt = config.get("prompt")
    prompt_id = prompt.get("promptId") if isinstance(prompt, dict) else None
    if not isinstance(prompt_id, str) or not prompt_id.strip():
        raise NodePermanentError(f"{NODE}: 'prompt' must reference a prompt by promptId")
    # One of version, label or range; none binds the current major, never a moving
    # "latest": a prompt's major is its contract with the node.
    ref: dict[str, Any] = {"promptId": prompt_id.strip()}
    for key in ("version", "label", "range"):
        value = prompt.get(key)
        if isinstance(value, str) and value.strip():
            ref[key] = value.strip()
            break
    else:
        ref["range"] = _DEFAULT_RANGE
    effort = config.get("reasoningEffort")
    effort = "low" if effort is None or effort == "" else effort
    if effort not in _EFFORTS:
        raise NodePermanentError(
            f"{NODE}: reasoningEffort must be one of none, low, medium or high, got {effort!r}"
        )
    return {
        "analysis_path": _text(config, "analysisPath", ""),
        "segments_path": _text(config, "segmentsPath", "items") or "items",
        "participants": _text(config, "participantsPath", "participants") or "participants",
        "mentions": _text(config, "mentionsPath", "mentioned_people") or "mentioned_people",
        "on_screen": _text(config, "onScreenPath", "on_screen_speakers") or "on_screen_speakers",
        "affiliation": _text(config, "affiliationField", "affiliation") or "affiliation",
        "organizations": _text(config, "mentionedOrganizationsPath", "mentioned_organizations")
        or "mentioned_organizations",
        "model": config["model"],
        "prompt_id": prompt_id.strip(),
        "prompt_ref": ref,
        "prompt_binding": str(ref.get("version") or ref.get("label") or ref.get("range")),
        "max_tokens": _number(config, "maxTokens", 8000, 1024, 128000, integer=True),
        "effort": effort,
        "max_results": _number(config, "maxResults", 5, 1, 10, integer=True),
        "batch_size": _number(config, "classifyBatchSize", 5, 1, 10, integer=True),
        "concurrency": _number(config, "searchConcurrency", 2, 1, 5, integer=True),
        "min_confidence": _number(config, "minConfidence", 0.7, 0, 1, integer=False),
        "min_similarity": _number(config, "minRenameSimilarity", 0.5, 0, 1, integer=False),
        "max_sources": _number(config, "maxSourcesPerEntity", 3, 1, 3, integer=True),
        "reuse": _flag(config, "reuseExistingVerdicts", True),
        "reject_uncertain": _flag(config, "rejectUncertainVerdicts", True),
        "budget": _number(config, "timeBudgetSeconds", 480, 60, 540, integer=True),
        # 1.2.0
        "lock_cards": _flag(config, "lockCardNames", True),
        "retry_blocked": _flag(config, "retryBlockedBatches", True),
        "snippet_chars": _number(config, "snippetChars", 350, 0, _MAX_TEXT, integer=True),
        "max_request_bytes": _number(config, "maxRequestBytes", 8192, 4096, 65536, integer=True),
        "max_org_searches": _number(config, "maxOrganizationSearches", 12, 0, 50, integer=True),
        # 1.3.0
        "retry_incomplete": _flag(config, "retryIncompleteAnswers", True),
    }


def _model_label(model: Any) -> str:
    if isinstance(model, dict):
        return str(model.get("providerModelId") or model.get("aliasId") or "")
    return str(model)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _walk(data: Any, path: str) -> Any:
    if not path:
        return data
    node = data
    for part in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _clean(value: Any) -> str:
    """A string with control characters removed and whitespace collapsed."""
    if not isinstance(value, str):
        return ""
    text = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in value)
    return " ".join(text.split())


def _iso(value: Any) -> str | None:
    """ISO 8601 UTC (``…Z``) from a datetime or a parseable string, else ``None``."""
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        try:
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _http_url(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def _hostname(url: str) -> str:
    host = urlparse(url).hostname or ""
    return host[4:] if host.startswith("www.") else host


def _entities_base_url() -> str:
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    return base.rstrip("/")


# ---------------------------------------------------------------------------
# Occurrences and groups
# ---------------------------------------------------------------------------


class _Occurrence:
    __slots__ = (
        "affiliation",
        "alternates",
        "context",
        "entry",
        "item",
        "list_key",
        "locked",
        "name",
        "name_locked",
        "person",
        "role",
        "slot",
    )

    def __init__(
        self,
        *,
        slot,
        entry,
        item,
        list_key,
        name,
        alternates,
        role,
        affiliation,
        locked=False,
        person="",
        name_locked=False,
    ):
        # 1.2.0: a participant name a verified name card gave or confirmed.
        self.name_locked = name_locked
        self.slot = slot
        self.entry = entry
        self.item = item
        self.list_key = list_key
        self.name = name
        self.alternates = alternates
        self.role = role
        self.affiliation = affiliation
        self.context = affiliation or role
        # 1.1.0: an affiliation spelled from a name card, and whose affiliation it is.
        self.locked = locked
        self.person = person


def _entries(item: dict[str, Any], key: str) -> list[dict[str, Any]]:
    value = item.get(key)
    return [e for e in value if isinstance(e, dict)] if isinstance(value, list) else []


def _collect(items: list[Any], s: dict[str, Any]) -> tuple[list[_Occurrence], int]:
    """Every named occurrence in the four slots, and the count of unnamed ones.
    Topics, locations and every other list are never read."""
    found: list[_Occurrence] = []
    unnamed = 0

    def add(**kwargs: Any) -> None:
        nonlocal unnamed
        name = _clean(kwargs["name"])
        if not name or _UNNAMED.match(name):
            unnamed += 1
            return
        kwargs["name"] = name
        kwargs["alternates"] = [a for a in (_clean(x) for x in kwargs["alternates"]) if a]
        found.append(_Occurrence(**kwargs))

    aff = s["affiliation"]
    for item in items:
        if not isinstance(item, dict):
            continue
        for entry in _entries(item, s["participants"]):
            affiliation = _clean(entry.get(aff))
            add(
                slot="participant",
                entry=entry,
                item=item,
                list_key=s["participants"],
                name=entry.get("name"),
                alternates=[entry.get("name_as_spoken"), entry.get("name_on_screen")],
                role=_clean(entry.get("role")),
                affiliation=affiliation,
                name_locked=s["lock_cards"]
                and entry.get("name_source") == _NAME_SOURCE_CARD
                and entry.get("name_on_screen_verified") is True,
            )
            if affiliation:
                add(
                    slot="affiliation",
                    entry=entry,
                    item=item,
                    list_key=s["participants"],
                    name=affiliation,
                    # The spoken spelling a name card replaced: the same organisation,
                    # so it joins the group. on_screen_organization is not added: where
                    # the card was not used it names another body.
                    alternates=[entry.get("affiliation_as_spoken")],
                    role="",
                    affiliation="",
                    locked=entry.get("affiliation_source") == _AFFILIATION_SOURCE_CARD,
                    person=_person_name(entry.get("name")),
                )
        for entry in _entries(item, s["mentions"]):
            add(
                slot="mention",
                entry=entry,
                item=item,
                list_key=s["mentions"],
                name=entry.get("name"),
                alternates=[entry.get("name_as_spoken")],
                role=_clean(entry.get("role")),
                affiliation=_clean(entry.get(aff)),
            )
        for entry in _entries(item, s["on_screen"]):
            add(
                slot="on_screen",
                entry=entry,
                item=item,
                list_key=s["on_screen"],
                name=entry.get("name"),
                alternates=[entry.get("name_on_screen")],
                role=_clean(entry.get("role")),
                affiliation=_clean(entry.get("organization")),
            )
        # 1.2.0: companies and brands the extraction heard in speech. Entries a
        # retype moves here later are not re-read: _collect runs before _move.
        for entry in _entries(item, s["organizations"]):
            add(
                slot="organization",
                entry=entry,
                item=item,
                list_key=s["organizations"],
                name=entry.get("name"),
                alternates=[entry.get("name_as_spoken")],
                role="",
                affiliation="",
            )
    return found, unnamed


class _Group:
    def __init__(self, ordinal: int, occurrences: list[_Occurrence]):
        self.ordinal = ordinal
        self.occurrences = occurrences
        self.strings = sorted({x for o in occurrences for x in (o.name, *o.alternates)})
        # 1.1.0: a name card's spelling outranks every count.
        self.locked_name = _most_common([o.name for o in occurrences if o.locked]) or None
        # 1.2.0: so does a person's verified card name.
        self.card_name = _most_common([o.name for o in occurrences if o.name_locked]) or None
        self.name = self.card_name or self.locked_name or _search_name(occurrences)
        self.evidence: str | None = None
        self.skipped_slots: dict[str, int] = {}
        self.context = _most_common([o.context for o in occurrences])
        if not self.context:
            self.context = _person_context(occurrences)
        self.role = _most_common([o.role for o in occurrences])
        self.affiliation = _most_common([o.affiliation for o in occurrences])
        self.slots = sorted({o.slot for o in occurrences}, key=_SLOT_ORDER.index)
        self.query = ""
        self.results: list[dict[str, Any]] = []
        self.searched_at: str | None = None
        self.verdict: dict[str, Any] | None = None
        self.reused = False
        self.outcome = ""
        self.reason = ""


_SLOT_ORDER = ["participant", "affiliation", "mention", "on_screen", "organization"]


def _most_common(values: list[str]) -> str:
    counts = Counter(v for v in values if v)
    if not counts:
        return ""
    best = max(counts.values())
    return next(v for v in values if v and counts[v] == best)


def _person_name(value: Any) -> str:
    """A participant's name usable as query context; a speaker label is no name."""
    name = _clean(value)
    return "" if not name or _UNNAMED.match(name) else name


def _person_context(occurrences: list[_Occurrence]) -> str:
    """The one person an affiliation group belongs to, as its query context.

    Only a group made of affiliations of exactly one named participant gets it. A group
    shared by several people ("Northwind" five times) keeps the bare name: one person's
    name would steer the results to their profile pages instead of the organisation.
    """
    if not occurrences or any(o.slot != "affiliation" for o in occurrences):
        return ""
    people = {o.person.casefold(): o.person for o in occurrences}
    if len(people) != 1:
        return ""
    return next(iter(people.values()))


def _org_key(name: str) -> tuple[str, ...]:
    """An organisation's identity for the lock: case-folded letter-and-digit words, a
    trailing legal form dropped ("DOKK Solutions LLC" is "Dokk Solutions")."""
    words = [w.casefold() for w in _WORD_TOKEN.findall(name)]
    if len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words = words[:-1]
    return tuple(words)


def _uncertain(verdict: dict[str, Any]) -> bool:
    reason = verdict.get("reason")
    return isinstance(reason, str) and bool(_UNCERTAIN.search(reason))


def _search_name(occurrences: list[_Occurrence]) -> str:
    """Most frequent name; ties go to a captioned spelling, then to the longer string."""
    counts = Counter(o.name for o in occurrences)
    captioned = {
        o.name
        for o in occurrences
        if o.entry.get("name_source") == "lower_third" or o.entry.get("name_on_screen_verified")
    }
    first_seen = {}
    for index, o in enumerate(occurrences):
        first_seen.setdefault(o.name, index)
    return min(
        counts,
        key=lambda n: (-counts[n], n not in captioned, -len(n), first_seen[n]),
    )


def _group(occurrences: list[_Occurrence]) -> list[_Group]:
    """Union-find over case-folded strings: shared name or alternate spelling joins."""
    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for o in occurrences:
        keys = [s.casefold() for s in (o.name, *o.alternates)]
        for k in keys:
            parent.setdefault(k, k)
        for k in keys[1:]:
            union(keys[0], k)
    buckets: dict[str, list[_Occurrence]] = {}
    for o in occurrences:
        buckets.setdefault(find(o.name.casefold()), []).append(o)
    return [_Group(i + 1, members) for i, members in enumerate(buckets.values())]


def _query(name: str, context: str) -> str:
    """``name context``, cut at a word boundary of the context to fit 200 characters."""
    query = _clean(f"{name} {context}")
    if len(query) <= _MAX_QUERY:
        return query
    words = _clean(context).split(" ")
    kept: list[str] = []
    for word in words:
        if len(name) + 1 + len(" ".join([*kept, word])) > _MAX_QUERY:
            break
        kept.append(word)
    return _clean(f"{name} {' '.join(kept)}")


# ---------------------------------------------------------------------------
# Reuse
# ---------------------------------------------------------------------------


def _parse_sources(value: Any, limit: int) -> list[dict[str, Any]]:
    """Valid stored sources: http(s) URLs, deduplicated, at most ``limit``."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in value if isinstance(value, list) else []:
        if not isinstance(raw, dict) or not _http_url(raw.get("url")):
            continue
        url = raw["url"].strip()
        if url in seen:
            continue
        seen.add(url)
        title = _clean(raw.get("title"))[:300] or _hostname(url)
        source = {"url": url, "title": title}
        published = _iso(raw.get("publishedAt"))
        if published:
            source["publishedAt"] = published
        out.append(source)
        if len(out) >= limit:
            break
    return out


class _LookupFailed(Exception):
    pass


def _get_json(ctx: NodeContext, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
    try:
        response = ctx.http.get(url, params=params) if params is not None else ctx.http.get(url)
    except Exception as exc:  # noqa: BLE001 - a failed read is a cache miss, never fatal
        logger.warning(
            "classify-entities-web: entity lookup failed",
            extra={"status_code": None, "error_type": type(exc).__name__},
        )
        raise _LookupFailed from exc
    status = getattr(response, "status_code", 0)
    if not 200 <= status < 300:
        logger.warning("classify-entities-web: entity lookup failed", extra={"status_code": status})
        raise _LookupFailed
    try:
        body = response.json() or {}
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "classify-entities-web: entity lookup returned no JSON", extra={"status_code": status}
        )
        raise _LookupFailed from exc
    if not isinstance(body, dict):
        logger.warning(
            "classify-entities-web: entity lookup returned no JSON object",
            extra={"status_code": status},
        )
        raise _LookupFailed
    return body


def _data(body: dict[str, Any]) -> dict[str, Any]:
    """The ``data`` object of an Entity Service envelope; any other shape is a failed read."""
    data = body.get("data") or {}
    if not isinstance(data, dict):
        logger.warning("classify-entities-web: entity lookup returned an unexpected shape")
        raise _LookupFailed
    return data


def _reuse(ctx: NodeContext, group: _Group, s: dict[str, Any], report: dict[str, Any]) -> bool:
    """Reuse the one web verdict that exactly matching entities agree on, if any."""
    base = _entities_base_url()
    if not base:
        return False
    # A locked group matches only through the card's spelling: through the spoken
    # alternate it would reuse the entity an earlier run built from the misspelling,
    # its sources included.
    if group.card_name:
        # 1.2.0: an earlier run's "Haylee Ryons" entity holds the homonym sources.
        ours = {group.card_name.casefold()}
    elif group.locked_name:
        ours = {group.locked_name.casefold()}
    else:
        ours = {x.casefold() for x in group.strings}
    try:
        page = _get_json(
            ctx,
            f"{_entities_base_url()}/v1/entities",
            {"q": group.name, "pageSize": str(_REUSE_PAGE_SIZE)},
        )
        items = _data(page).get("items") or []
        if not isinstance(items, list):
            raise _LookupFailed
        hits = []
        for hit in items[:_REUSE_PAGE_SIZE]:
            if not isinstance(hit, dict) or hit.get("entityTypeId") not in (
                "person",
                "organization",
            ):
                continue
            theirs = {str(hit.get("name") or "").casefold()}
            theirs |= {str(a).casefold() for a in (hit.get("aliases") or [])}
            if ours & (theirs - {""}) and hit.get("entityId"):
                hits.append(hit)
        verdicts: dict[tuple[str, str], dict[str, Any]] = {}
        for hit in hits[:_REUSE_MAX_READS]:
            entity_id = str(hit["entityId"])
            body = _get_json(ctx, f"{_entities_base_url()}/v1/entities/{quote(entity_id, safe='')}")
            entity = _data(body)
            metadata = entity.get("metadata") or {}
            if not isinstance(metadata, dict):
                continue
            classification = metadata.get("webClassification")
            sources = _parse_sources(metadata.get("webSources"), s["max_sources"])
            name = _clean(entity.get("name") or hit.get("name"))
            if classification not in _NAMED_VERDICTS or not sources or not name:
                continue
            if group.locked_name and _org_key(name) != _org_key(group.locked_name):
                # Matched by an alias, but named as another body: not this card's verdict.
                continue
            if group.card_name and _person_key(name) != _person_key(group.card_name):
                # Matched by an alias, but named as another person.
                continue
            confidence = metadata.get("webConfidence")
            verdicts.setdefault(
                (classification, name.casefold()),
                {
                    "verdict": classification,
                    "canonical_name": name,
                    "org_type": metadata.get("orgType"),
                    "confidence": confidence
                    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
                    else None,
                    "sources": sources,
                    "searched_at": _iso(metadata.get("webSearchedAt")),
                },
            )
    except _LookupFailed:
        report["lookup_errors"] += 1
        return False
    if len(verdicts) != 1:
        return False
    group.verdict = next(iter(verdicts.values()))
    group.reused = True
    return True


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def _build_client() -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "bedrock-agentcore",
        config=Config(
            retries={"mode": "adaptive", "max_attempts": 6},
            connect_timeout=5,
            read_timeout=20,
        ),
    )


def _omitted(text: Any) -> str:
    return f"<web result text omitted, {len(text) if isinstance(text, str) else 0} chars>"


def _drop_result_text(results: Any) -> None:
    for result in results if isinstance(results, list) else []:
        if isinstance(result, dict) and "text" in result:
            result["text"] = _omitted(result["text"])


def _without_extracts(entry: dict[str, Any]) -> dict[str, Any]:
    """A recorded call (``calls.json``) with every search-result text replaced by its
    length: the search response's ``results[].text`` and the classifier request's
    ``candidates[].results[].text``. Target, status, timing, queries and URLs stay."""
    if entry.get("kind") == "aws" and entry.get("operation") == "InvokeWebSearch":
        response = entry.get("response")
        if isinstance(response, dict):
            _drop_result_text(response.get("results"))
        return entry
    if entry.get("kind") == "models":
        request = entry.get("request")
        body = request.get("body") if isinstance(request, dict) else None
        prompt = body.get("prompt") if isinstance(body, dict) else None
        variables = prompt.get("variables") if isinstance(prompt, dict) else None
        if isinstance(variables, dict) and "candidates" in variables:
            try:
                candidates = json.loads(variables["candidates"])
                for candidate in candidates:
                    _drop_result_text(candidate.get("results"))
                variables["candidates"] = json.dumps(candidates, ensure_ascii=False)
            except Exception:  # noqa: BLE001 - truncated or reshaped: drop the variable whole
                variables["candidates"] = _omitted(variables["candidates"])
    return entry


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str((response.get("Error") or {}).get("Code") or type(exc).__name__)
    return type(exc).__name__


class _Searcher:
    """Runs the searches with one shared client, a circuit breaker and the time budget."""

    _web: Any = None

    def _shared(self) -> WebSearchClient:
        """The shared Web Search client over ``self.client``, built once per node run.

        Its own budget is effectively off: :meth:`over_budget` is the node's budget, and
        it covers lookups and classification too, not only searches.
        """
        with self.lock:
            if self._web is None:
                self._web = WebSearchClient(
                    max_results=int(self.s["max_results"]),
                    time_budget_seconds=float("inf"),
                    client=self.client,
                    logger=None,
                )
            return self._web

    def __init__(
        self, client: Any, s: dict[str, Any], clock, started: float, report: dict[str, Any]
    ):
        self.client = client
        self.s = s
        self.clock = clock
        self.started = started
        self.report = report
        self.lock = threading.Lock()
        self.open_reason: str | None = None
        self.budget_warned = False

    def over_budget(self) -> bool:
        if self.clock() - self.started <= self.s["budget"]:
            return False
        with self.lock:
            if not self.budget_warned:
                self.budget_warned = True
                logger.warning(
                    "classify-entities-web: time budget exhausted; remaining names keep their extracted value",
                    extra={"time_budget_seconds": self.s["budget"]},
                )
        return True

    def open(self, reason: str, code: str, remedy: str) -> None:
        with self.lock:
            if self.open_reason is not None:
                return
            self.open_reason = reason
        logger.error(
            f"classify-entities-web: web search unavailable ({code}); no further searches "
            f"in this run. Remedy: {remedy}",
            extra={"error_code": code, "degraded_reason": reason},
        )

    def search(self, group: _Group) -> None:
        if self.open_reason is not None:
            group.outcome, group.reason = "errored", "web_search_unavailable"
            return
        if self.over_budget():
            group.outcome, group.reason = "errored", "time_budget"
            return
        with self.lock:
            self.report["searched"] += 1
        # 1.3.2: the call, its fault classes and the text neutralisation are the shared
        # client's (medialake_node_core.web_search), the same as the Web Search node's.
        # This searcher keeps the breaker and the budget, which span the whole node.
        outcome = self._shared().search(group.query)
        if outcome.status != "ok":
            code = outcome.error_code or outcome.error or ""
            if outcome.error == "web_search_unavailable" and code in _CONFIG_FAULTS:
                reason, remedy = _CONFIG_FAULTS[code]
                self.open(reason, code, remedy)
                group.outcome, group.reason = "errored", "web_search_unavailable"
                return
            if outcome.error == "web_search_unavailable":
                self.open("sdk_missing_operation", "MissingOperation", _SDK_REMEDY)
                group.outcome, group.reason = "errored", "web_search_unavailable"
                return
            logger.warning(
                "classify-entities-web: web search failed for a name group",
                extra={"error_code": code, "group_ordinal": group.ordinal},
            )
            group.outcome, group.reason = "errored", "search_error"
            return
        group.searched_at = _iso(_utcnow())
        results = [
            {
                "n": r.rank,
                "title": r.title,
                "url": r.url,
                "published_at": r.published_at,
                # In memory and in the classifier slot only — never written out.
                "text": r.text[:_MAX_TEXT],
            }
            for r in outcome.results
        ]
        if outcome.neutralized:
            with self.lock:
                self.report["snippets_neutralized"] += outcome.neutralized
        group.results = results[: self.s["max_results"]]
        if not group.results:
            group.outcome, group.reason = "kept", "no_results"


def _run_searches(searcher: _Searcher, groups: list[_Group]) -> None:
    """The first search runs alone, so a configuration fault costs exactly one call;
    the rest share a bounded pool."""
    if not groups:
        return
    searcher.search(groups[0])
    rest = groups[1:]
    if not rest:
        return
    if searcher.open_reason is not None:
        for group in rest:
            group.outcome, group.reason = "errored", "web_search_unavailable"
        return
    with ThreadPoolExecutor(max_workers=searcher.s["concurrency"]) as pool:
        list(pool.map(searcher.search, rest))


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def _snippet(text: str, chars: int) -> str:
    """``text`` cut at a word boundary to at most ``chars`` characters."""
    if chars <= 0 or not text:
        return ""
    if len(text) <= chars:
        return text
    cut = text[:chars]
    space = cut.rfind(" ")
    return cut[:space].rstrip() if space > 0 else cut


def _candidate(cid: str, group: _Group, chars: int | None = None) -> dict[str, Any]:
    """The classifier's view of a group; ``chars`` 0 sends titles and URLs only."""
    if group.card_name:
        # 1.2.0: only spellings of the card's person. The ASR spelling steered the
        # search to homonyms; the verdict must be about the card's person.
        key = _person_key(group.card_name)
        alternates = [x for x in group.strings if x != group.name and _person_key(x) == key]
    else:
        alternates = [x for x in group.strings if x != group.name]
    candidate: dict[str, Any] = {
        "id": cid,
        "name": group.name,
        "alternate_spellings": alternates,
        "slots": group.slots,
    }
    if group.role:
        candidate["role"] = group.role
    if group.affiliation:
        candidate["affiliation"] = group.affiliation
    results = []
    for r in group.results:
        row = {k: v for k, v in r.items() if v is not None and k != "text"}
        snippet = r.get("text") if chars is None else _snippet(r.get("text") or "", chars)
        if snippet:
            row["text"] = snippet
        results.append(row)
    candidate["results"] = results
    return candidate


def _invoke_kwargs(
    s: dict[str, Any], invoke_input: dict[str, Any], candidates: list[dict[str, Any]]
) -> dict[str, Any]:
    return {
        "model": s["model"],
        "input": invoke_input,
        "mode": "chat",
        "prompt": {
            "type": "prompt_service",
            "promptRef": s["prompt_ref"],
            "variables": {"candidates": json.dumps(candidates, ensure_ascii=False)},
        },
    }


def _body_bytes(kwargs: dict[str, Any]) -> int:
    """The size of the body this node passes to the Models client (1.2.0)."""
    return len(json.dumps(kwargs).encode("utf-8"))


def _pack(
    groups: list[_Group], s: dict[str, Any], invoke_input: dict[str, Any], report
) -> list[list[tuple[_Group, int]]]:
    """Batches in group order, each within ``classifyBatchSize`` and ``maxRequestBytes``.

    Below 8 KB the WAF inspects the whole body, which has passed the neutraliser, and
    ``SizeRestrictions_BODY`` never fires. A group that alone is too large has its
    snippets halved down to 80 characters, then is sent with titles and URLs only.
    """
    limit = s["max_request_bytes"] - _CLIENT_RESERVE_BYTES

    def size(entries: list[tuple[_Group, int]]) -> int:
        candidates = [_candidate(f"c{i + 1}", g, c) for i, (g, c) in enumerate(entries)]
        return _body_bytes(_invoke_kwargs(s, invoke_input, candidates))

    batches: list[list[tuple[_Group, int]]] = []
    current: list[tuple[_Group, int]] = []
    for group in groups:
        entry = (group, s["snippet_chars"])
        if current and len(current) < s["batch_size"] and size([*current, entry]) <= limit:
            current.append(entry)
            continue
        if current:
            batches.append(current)
        chars = s["snippet_chars"]
        while chars > _MIN_SNIPPET and size([(group, chars)]) > limit:
            chars = max(_MIN_SNIPPET, chars // 2)
        if chars and size([(group, chars)]) > limit:
            chars = 0
        if chars != s["snippet_chars"]:
            report["snippets_shortened"] += 1
        current = [(group, chars)]
    if current:
        batches.append(current)
    return batches


def _parse_text(text: str) -> Any:
    """JSON from a text answer: bare, fenced, or the outermost object inside prose."""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").removeprefix("json").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except ValueError:
        return None


#: The verdict schema of entity-web-classification-prompt, checked here
#: when the answer is text (1.3.0): with no output contract nothing upstream checks it.
_VERDICT_REQUIRED = (
    "id",
    "verdict",
    "canonical_name",
    "org_type",
    "confidence",
    "source_urls",
    "reason",
    "same_subject",
    "excluded_results",
)
_MAX_VERDICTS = 10


def _schema_problem(entry: Any) -> str | None:
    """Why one text-answer verdict breaks the prompt's schema, or ``None``."""
    if not isinstance(entry, dict):
        return "not an object"
    missing = [k for k in _VERDICT_REQUIRED if k not in entry]
    if missing:
        return f"missing {missing}"
    extra = sorted(set(entry) - set(_VERDICT_REQUIRED))
    if extra:
        return f"unknown keys {extra}"

    def text(value: Any, limit: int) -> bool:
        return isinstance(value, str) and len(value) <= limit

    def whole(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    confidence = entry["confidence"]
    urls, excluded = entry["source_urls"], entry["excluded_results"]
    checks = (
        ("id", text(entry["id"], 16)),
        ("verdict", entry["verdict"] in _VERDICTS),
        ("canonical_name", text(entry["canonical_name"], _MAX_NAME)),
        ("org_type", entry["org_type"] in _ORG_TYPES),
        ("confidence", isinstance(confidence, (int, float)) and not isinstance(confidence, bool)),
        (
            "source_urls",
            isinstance(urls, list) and len(urls) <= 3 and all(text(u, 2048) for u in urls),
        ),
        ("reason", text(entry["reason"], 300)),
        ("same_subject", isinstance(entry["same_subject"], bool)),
        (
            "excluded_results",
            isinstance(excluded, list)
            and len(excluded) <= _MAX_VERDICTS
            and all(whole(n) and n >= 1 for n in excluded),
        ),
    )
    bad = [name for name, ok in checks if not ok]
    return f"invalid {bad}" if bad else None


def _read_answer(result: dict[str, Any]) -> tuple[list[Any] | None, set[int]]:
    """The verdict list and the indexes of entries that break the schema.

    ``output.object`` was checked by the Models Service under a contract (a prompt with a contract),
    which reports its violations in the diagnostics. A text answer (this prompt, no
    contract) is checked here (1.3.0); an answer that is not one object holding only a
    ``verdicts`` list of at most ten is not read at all. 1.3.1: a bare array of one to
    ten objects is that list without its wrapper (a real re-ask answered so).
    """
    output = result.get("output") or {}
    obj = output.get("object")
    if isinstance(obj, dict):
        verdicts = obj.get("verdicts")
        return (verdicts if isinstance(verdicts, list) else None), _invalid_entries(result)
    messages = output.get("messages") or []
    content = messages[0].get("content") if messages and isinstance(messages[0], dict) else None
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content if isinstance(part, dict))
    if not isinstance(content, str):
        return None, set()
    obj = _parse_text(content)
    if isinstance(obj, list):
        if not obj or not all(isinstance(entry, dict) for entry in obj):
            return None, set()
        obj = {"verdicts": obj}
    if not isinstance(obj, dict) or set(obj) != {"verdicts"}:
        return None, set()
    verdicts = obj["verdicts"]
    if not isinstance(verdicts, list) or len(verdicts) > _MAX_VERDICTS:
        return None, set()
    bad = {i for i, entry in enumerate(verdicts) if _schema_problem(entry) is not None}
    return verdicts, bad


def _invalid_entries(result: dict[str, Any]) -> set[int]:
    violations = (result.get("diagnostics") or {}).get("schemaViolations") or []
    bad: set[int] = set()
    for violation in violations:
        path = str((violation or {}).get("path") or "") if isinstance(violation, dict) else ""
        match = _VIOLATION_ENTRY.search(path)
        if match:
            bad.add(int(match.group(1)))
    return bad


def _classify(
    ctx: NodeContext, groups: list[_Group], s: dict[str, Any], searcher: _Searcher, report
) -> None:
    """Batches packed by count and size, sequentially; a failed batch keeps its names.

    1.2.0: a call refused with a 403 (a WAF block) is retried once as two halves;
    a half still refused, or a refused batch of one, gets one more call with titles
    and URLs only. At most five calls per batch, each behind the time budget.
    """
    invoke_input: dict[str, Any] = {"maxTokens": s["max_tokens"]}
    if s["effort"] != "none":
        invoke_input["reasoning"] = {"effort": s["effort"]}
    for ordinal, batch in enumerate(_pack(groups, s, invoke_input, report), start=1):
        state = _answer(ctx, batch, s, invoke_input, searcher, report, ordinal, "batch")
        if state != "blocked" or not s["retry_blocked"]:
            if state in ("blocked", "failed"):
                _fail(batch, "classify_error")
            continue
        halves = [batch]
        if len(batch) >= 2:
            middle = (len(batch) + 1) // 2
            halves = [batch[:middle], batch[middle:]]
        for half in halves:
            if len(batch) >= 2:
                state = _answer(ctx, half, s, invoke_input, searcher, report, ordinal, "half")
                if state != "blocked":
                    if state == "failed":
                        _fail(half, "classify_error")
                    continue
            titles = [(group, 0) for group, _chars in half]
            state = _answer(ctx, titles, s, invoke_input, searcher, report, ordinal, "titles")
            if state == "blocked":
                _fail(half, "classify_blocked")
            elif state == "failed":
                _fail(half, "classify_error")
            elif state == "ok":
                for group, _chars in half:
                    if group.verdict is not None:
                        report["classified_from_titles"] += 1


def _placeholder(verdict: dict[str, Any]) -> bool:
    """A verdict that answers nothing: a reason that says nothing, confidence 0, no URL.

    Measured on Claude Haiku 5.5 under constrained decoding, 14 of 24 calls: one entry
    with id "" or the first id, name "" or "x", confidence 0, no URL, and a reason that
    was empty (11) or "x" (3). A reason "says nothing" when it has fewer than two words
    of three letters or more; the shortest of 78 recorded reasons (fixtures classifier_reasons and
    sample_show_classifier_answers) has seven. A
    real ``not_found`` carries a reason (prompt rule 7), so this never discards an answer.
    """
    reason = verdict.get("reason")
    confidence = verdict.get("confidence")
    urls = verdict.get("source_urls")
    words = (
        [w for w in _LETTER_TOKEN.findall(reason) if len(w) >= 3] if isinstance(reason, str) else []
    )
    return (
        len(words) < 2
        and isinstance(confidence, (int, float))
        and not isinstance(confidence, bool)
        and confidence == 0
        and not urls
    )


def _unanswered(batch: list[tuple[_Group, int]]) -> list[tuple[_Group, int]]:
    return [(g, c) for g, c in batch if g.verdict is None or _placeholder(g.verdict)]


def _answer(
    ctx: NodeContext,
    batch: list[tuple[_Group, int]],
    s: dict[str, Any],
    invoke_input: dict[str, Any],
    searcher: _Searcher,
    report: dict[str, Any],
    ordinal: int,
    attempt: str,
) -> str:
    """One classifier call, then (1.3.0) one more for the groups it left unanswered.

    The retry carries only the unanswered groups, in one call, packed as they were, and
    behind the time budget. Whatever is still unanswered ends ``invalid_verdict``. With
    ``retryIncompleteAnswers`` false the answer is read exactly as 1.2.0 read it.
    """
    state = _call(ctx, batch, s, invoke_input, searcher, report, ordinal, attempt)
    if state != "ok":
        return state
    missing = _unanswered(batch)
    if not missing:
        return state
    report["classifier_incomplete"] += 1
    if not s["retry_incomplete"]:
        return state
    logger.warning(
        "classify-entities-web: classifier answer incomplete; asking again",
        extra={"batch_ordinal": ordinal, "attempt": attempt, "unanswered": len(missing)},
    )
    for group, _chars in missing:
        group.verdict, group.outcome, group.reason = None, "", ""
    retry = _call(ctx, missing, s, invoke_input, searcher, report, ordinal, "incomplete")
    if retry in ("blocked", "failed"):
        _fail(missing, "invalid_verdict")
    elif retry == "ok":
        for group, _chars in missing:
            if group.verdict is not None and not _placeholder(group.verdict):
                report["classified_on_retry"] += 1
            elif group.verdict is not None:
                group.verdict = None
                group.outcome, group.reason = "errored", "invalid_verdict"
    return state


def _fail(batch: list[tuple[_Group, int]], reason: str) -> None:
    for group, _chars in batch:
        group.outcome, group.reason = "errored", reason


def _call(
    ctx: NodeContext,
    batch: list[tuple[_Group, int]],
    s: dict[str, Any],
    invoke_input: dict[str, Any],
    searcher: _Searcher,
    report: dict[str, Any],
    ordinal: int,
    attempt: str,
) -> str:
    """One classifier call: ``ok``, ``blocked`` (a 403), ``failed`` or ``budget``.

    On ``ok`` every group of the batch has a verdict or ends ``invalid_verdict``. On
    ``budget`` every group ends ``time_budget``. Otherwise the caller decides.
    """
    if searcher.over_budget():
        _fail(batch, "time_budget")
        return "budget"
    by_id = {f"c{i + 1}": group for i, (group, _chars) in enumerate(batch)}
    candidates = [_candidate(cid, g, c) for cid, (g, c) in zip(by_id, batch, strict=True)]
    kwargs = _invoke_kwargs(s, invoke_input, candidates)
    report["max_request_bytes"] = max(report["max_request_bytes"], _body_bytes(kwargs))
    report["classifier_calls"] += 1
    try:
        result = ctx.models.invoke(**kwargs)
    except Exception as exc:  # noqa: BLE001 - ModelInvocationError, HTTP error, timeout
        status = getattr(exc, "status_code", None)
        if status == _BLOCKED_STATUS:
            report["classifier_blocked"] += 1
            logger.warning(
                "classify-entities-web: classifier call blocked",
                extra={"status_code": status, "batch_ordinal": ordinal, "attempt": attempt},
            )
            return "blocked"
        logger.warning(
            "classify-entities-web: classifier call failed",
            extra={
                "status_code": status,
                "error_type": type(exc).__name__,
                "batch_ordinal": ordinal,
            },
        )
        return "failed"
    evidence = "titles" if all(c == 0 for _g, c in batch) else "results"
    for group, chars in batch:
        group.evidence = "titles" if chars == 0 else evidence
    _take(ctx, result, by_id, s, ordinal)
    return "ok"


def _take(
    ctx: NodeContext, result: Any, by_id: dict[str, _Group], s: dict[str, Any], ordinal: int
) -> None:
    """Read one classifier answer onto its groups; a group with no verdict is invalid."""
    batch = list(by_id.values())
    ctx.record_model_invocation_from_result(
        result, prompt_id=s["prompt_id"], prompt_alias=s["prompt_binding"]
    )
    verdicts, bad = _read_answer(result if isinstance(result, dict) else {})
    if verdicts is None or bad:
        logger.warning(
            "classify-entities-web: classifier answer failed validation",
            extra={
                "batch_ordinal": ordinal,
                "invalid_entries": len(bad),
                "parsed": verdicts is not None,
            },
        )
    for index, verdict in enumerate(verdicts or []):
        if index in bad or not isinstance(verdict, dict):
            continue
        group = by_id.get(str(verdict.get("id")))
        if group is not None and group.verdict is None:
            group.verdict = verdict
    for group in batch:
        if group.verdict is None:
            group.outcome, group.reason = "errored", "invalid_verdict"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _valid_shape(verdict: dict[str, Any]) -> bool:
    kind = verdict.get("verdict")
    confidence = verdict.get("confidence")
    if kind not in _VERDICTS:
        return False
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return False
    if not 0 <= confidence <= 1:
        return False
    if verdict.get("org_type") not in _ORG_TYPES:
        return False
    if kind in _NAMED_VERDICTS:
        name = verdict.get("canonical_name")
        if not isinstance(name, str) or not name.strip() or len(name) > _MAX_NAME:
            return False
        if "\n" in name or "\r" in name:
            return False
    # 1.2.0: absent on prompt 1.0.0, so only a present but malformed value fails.
    if "same_subject" in verdict and not isinstance(verdict["same_subject"], bool):
        return False
    if "excluded_results" in verdict:
        excluded = verdict["excluded_results"]
        if not isinstance(excluded, list) or len(excluded) > 10:
            return False
        for n in excluded:
            if isinstance(n, bool) or not isinstance(n, int) or n < 1:
                return False
    return True


def _citations(group: _Group, verdict: dict[str, Any], limit: int) -> list[dict[str, Any]]:
    """Cited URLs the search returned for this candidate, in rank order, titles and dates
    from the results — never from the model."""
    cited = verdict.get("source_urls")
    wanted = {u.strip() for u in cited if isinstance(u, str)} if isinstance(cited, list) else set()
    # 1.2.0: results the classifier says are about another same-name entity.
    excluded = verdict.get("excluded_results")
    excluded = set(excluded) if isinstance(excluded, list) else set()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for result in group.results:
        url = result.get("url")
        if not url or url not in wanted or url in seen or result.get("n") in excluded:
            continue
        seen.add(url)
        source = {"url": url, "title": result.get("title") or _hostname(url)}
        if result.get("published_at"):
            source["publishedAt"] = result["published_at"]
        out.append(source)
        if len(out) >= limit:
            break
    return out


def _close_enough(canonical: str, strings: list[str], threshold: float) -> bool:
    ours = canonical.casefold()
    tokens = {t for t in _LETTER_TOKEN.findall(ours) if len(t) >= 3}
    for other in strings:
        theirs = other.casefold()
        if tokens & {t for t in _LETTER_TOKEN.findall(theirs) if len(t) >= 3}:
            return True
        if difflib.SequenceMatcher(None, ours, theirs).ratio() >= threshold:
            return True
    return False


def _validate(group: _Group, s: dict[str, Any], report: dict[str, Any]) -> dict[str, Any] | None:
    """Rules 1-5 in order; the first failing rule decides. Returns the applicable verdict."""
    verdict = group.verdict or {}
    if not _valid_shape(verdict):
        group.outcome, group.reason = "errored", "invalid_verdict"
        return None
    if verdict["verdict"] in ("ambiguous", "not_found"):
        group.outcome, group.reason = "kept", verdict["verdict"]
        return None
    if verdict["confidence"] < s["min_confidence"]:
        group.outcome, group.reason = "kept", "low_confidence"
        return None
    if s["reject_uncertain"] and _uncertain(verdict):
        # Refused rather than capped: a capped confidence above minConfidence would
        # still attach the sources the classifier itself doubted.
        group.outcome, group.reason = "kept", "uncertain_reason"
        report["kept_uncertain"] += 1
        return None
    if verdict.get("same_subject") is False:
        # The classifier says its cited results are about several same-name entities.
        group.outcome, group.reason = "kept", "mixed_subjects"
        report["kept_mixed"] += 1
        return None
    sources = _citations(group, verdict, s["max_sources"])
    if not sources:
        group.outcome, group.reason = "kept", "no_valid_citation"
        return None
    canonical = _clean(verdict["canonical_name"])
    if verdict["verdict"] == "person":
        # 1.2.0: a person's name never carries a leading title.
        canonical = _split_title(canonical)[1] or canonical
    if not _close_enough(canonical, group.strings, s["min_similarity"]):
        group.outcome, group.reason = "kept", "rename_too_far"
        report["kept_similarity"] += 1
        return None
    if group.locked_name and _org_key(canonical) != _org_key(group.locked_name):
        # The verdict is about another body than the one on the card: its type and its
        # sources describe that body, so nothing is written.
        group.outcome, group.reason = "kept", "ocr_name_differs"
        report["kept_ocr"] += 1
        return None
    if (
        group.card_name
        and verdict["verdict"] == "person"
        and not _same_card_person(canonical, group.card_name)
    ):
        # 1.2.0: never confirm a spelling the verified card contradicts, and never
        # attach the sources found for it.
        group.outcome, group.reason = "kept", "card_name_differs"
        report["kept_card"] += 1
        return None
    return {
        "verdict": verdict["verdict"],
        "canonical_name": canonical,
        "org_type": verdict.get("org_type"),
        "confidence": float(verdict["confidence"]),
        "sources": sources,
        "searched_at": group.searched_at,
    }


# ---------------------------------------------------------------------------
# Application (slot matrix)
# ---------------------------------------------------------------------------

_ALLOWED = {
    ("participant", "person"),
    ("affiliation", "organization"),
    ("mention", "person"),
    ("mention", "organization"),
    ("on_screen", "person"),
    ("on_screen", "organization"),
    # 1.2.0: a spoken company is never turned into a person.
    ("organization", "organization"),
}

_PERSON_SLOTS = ("participant", "mention", "on_screen")


def _before_web(entry: dict[str, Any], old: Any, *, field: str = "name") -> None:
    """Record the replaced value as an alias, unless another alias field holds it.

    ``name_before_web`` is skipped when it equals ``name_as_spoken`` or
    ``name_on_screen`` after case folding, ``affiliation_before_web`` when it equals
    ``affiliation_as_spoken``: collect-entities adds one alias per path and never
    deduplicates, so the same string twice is two aliases.
    """
    others = ("name_as_spoken", "name_on_screen") if field == "name" else ("affiliation_as_spoken",)
    if isinstance(old, str) and any(
        isinstance(entry.get(o), str) and entry[o].casefold() == old.casefold() for o in others
    ):
        return
    entry[f"{field}_before_web"] = old


def _org_type(applied: dict[str, Any]) -> str | None:
    if applied["verdict"] == "brand":
        return "brand"
    org_type = applied.get("org_type")
    if isinstance(org_type, str) and org_type and org_type != "none":
        return org_type
    # 1.3.0: an organisation always gets a type. Rule 5 forbids none for one, and
    # an entity with no orgType cannot be told apart from an unchecked one.
    return "other" if applied["verdict"] == "organization" else None


def _web_fields(applied: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {"web_classification": applied["verdict"]}
    if applied.get("confidence") is not None:
        fields["web_confidence"] = round(float(applied["confidence"]), 2)
    fields["web_sources"] = [dict(src) for src in applied["sources"]]
    if applied.get("searched_at"):
        fields["web_searched_at"] = applied["searched_at"]
    return fields


def _apply(
    group: _Group, applied: dict[str, Any], s: dict[str, Any], report: dict[str, Any], moves: list
) -> None:
    kind = "person" if applied["verdict"] == "person" else "organization"
    canonical = applied["canonical_name"]
    if kind == "person":
        canonical = _split_title(canonical)[1] or canonical
    org_type = _org_type(applied) if kind == "organization" else None
    web = _web_fields(applied)
    applied_any = False
    renamed_any = False
    for occ in group.occurrences:
        entry = occ.entry
        if (occ.slot, kind) not in _ALLOWED:
            group.skipped_slots[occ.slot] = group.skipped_slots.get(occ.slot, 0) + 1
            if occ.slot == "participant" and kind == "organization" and not occ.name_locked:
                # 1.2.0: a voice judged a company keeps no wrong person. The name
                # is otherwise gone, so its alias is written whatever the alias rule says.
                entry["name_before_web"] = entry.get("name")
                entry["name"] = None
                entry["web_type"] = "organization"
                entry["web_outcome"] = "slot_not_allowed"
                report["participants_unnamed"] += 1
            continue
        applied_any = True
        if occ.slot == "affiliation":
            field = s["affiliation"]
            current = entry.get(field)
            if occ.locked and (
                not isinstance(current, str) or current.casefold() != canonical.casefold()
            ):
                # A name card's letters are never changed; only their case may be.
                report["confirmed"] += 1
            elif current != canonical:
                _before_web(entry, entry.get(field), field="affiliation")
                entry[field] = canonical
                report["renamed"] += 1
                renamed_any = True
            else:
                report["confirmed"] += 1
            if org_type:
                entry["affiliation_org_type"] = org_type
            for key, value in web.items():
                entry[f"affiliation_{key}"] = value
            continue
        current = entry.get("name")
        if occ.name_locked:
            # 1.2.0: a verified card's letters are never changed; only their case.
            if (
                isinstance(current, str)
                and current != canonical
                and (current.casefold() == canonical.casefold())
            ):
                _before_web(entry, current)
                entry["name"] = canonical
                report["renamed"] += 1
                renamed_any = True
            else:
                report["confirmed"] += 1
        elif group.card_name and kind == "person":
            # An unlocked spelling in a card's group takes the card's name, not the
            # web's: _to_card_name renames it after this verdict, in every outcome.
            if isinstance(current, str) and current.casefold() == group.card_name.casefold():
                report["confirmed"] += 1
        elif current != canonical:
            _before_web(entry, current)
            entry["name"] = canonical
            entry["name_source"] = NAME_SOURCE_WEB
            report["renamed"] += 1
            renamed_any = True
        else:
            report["confirmed"] += 1
        entry["web_type"] = kind
        if org_type:
            entry["web_org_type"] = org_type
        entry.update(web)
        if kind == "organization" and occ.slot != "organization":
            moves.append(occ)
    if not applied_any:
        group.outcome, group.reason = "kept", "slot_not_allowed"
        return
    group.outcome = "reused" if group.reused else "applied"
    group.reason = "renamed" if renamed_any else "confirmed"


def _to_card_name(group: _Group, report: dict[str, Any]) -> None:
    """Give the card's spelling to every unlocked person occurrence of a locked group.

    In every outcome: applied, kept or errored. A mention "Haylee Ryons" that joined
    the anchor's group through her ``name_as_spoken`` would otherwise keep a spelling
    the card contradicts, and collect-entities would create it as a second person.
    The name the locked occurrences carry after the verdict (the card's, or its case
    variant) is the one given.
    """
    if not group.card_name:
        return
    locked = [o.entry.get("name") for o in group.occurrences if o.name_locked]
    name = _most_common([n for n in locked if isinstance(n, str)]) or group.card_name
    for occ in group.occurrences:
        if occ.name_locked or occ.slot not in _PERSON_SLOTS:
            continue
        entry = occ.entry
        current = entry.get("name")
        if not isinstance(current, str) or entry.get("web_type") == "organization":
            continue
        if current.casefold() == name.casefold():
            continue
        _before_web(entry, current)
        entry["name"] = name
        entry["name_source"] = _NAME_SOURCE_CARD
        report["renamed"] += 1


def _cap_organizations(pending: list[_Group], s: dict[str, Any], report) -> list[_Group]:
    """At most ``maxOrganizationSearches`` organisation-only groups are searched.

    The most mentioned first, then the first heard; the others are ``kept / over_cap``
    and still created downstream with their extracted name. A group holding a person
    slot is never capped.
    """
    spoken = [g for g in pending if all(o.slot == "organization" for o in g.occurrences)]
    ranked = sorted(spoken, key=lambda g: (-len(g.occurrences), g.ordinal))
    over = {id(g) for g in ranked[s["max_org_searches"] :]}
    for group in pending:
        if id(group) in over:
            group.outcome, group.reason = "kept", "over_cap"
            report["kept_cap"] += 1
    return [g for g in pending if id(g) not in over]


def _move(occurrences: list[_Occurrence], s: dict[str, Any], report: dict[str, Any]) -> None:
    """Move entries judged organisations, after every group is evaluated."""
    for occ in occurrences:
        source = occ.item.get(occ.list_key)
        if not isinstance(source, list):
            continue
        for index, entry in enumerate(source):
            if entry is occ.entry:
                del source[index]
                break
        else:
            continue
        occ.entry["moved_from"] = occ.list_key
        target = occ.item.get(s["organizations"])
        if not isinstance(target, list):
            target = []
            occ.item[s["organizations"]] = target
        target.append(occ.entry)
        report["retyped"] += 1


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _outcome_row(group: _Group, applied: dict[str, Any] | None) -> dict[str, Any]:
    verdict = applied or (group.verdict if isinstance(group.verdict, dict) else None) or {}
    confidence = verdict.get("confidence")
    sources = (applied or {}).get("sources") or []
    return {
        "group": group.ordinal,
        "name": group.name,
        "slots": group.slots,
        "query": group.query or None,
        "outcome": group.outcome,
        "reason": group.reason,
        "verdict": verdict.get("verdict") if isinstance(verdict.get("verdict"), str) else None,
        "confidence": round(float(confidence), 2)
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
        else None,
        "canonical_name": verdict.get("canonical_name")
        if isinstance(verdict.get("canonical_name"), str)
        else None,
        "source_urls": [src["url"] for src in sources],
        # 1.2.0: what the classifier saw (results, or titles and URLs only), and the
        # occurrences a verdict did not apply to, per slot.
        "evidence": group.evidence,
        "skipped_slots": dict(group.skipped_slots) if applied and group.skipped_slots else None,
    }


def _new_report(s: dict[str, Any]) -> dict[str, Any]:
    report: dict[str, Any] = {"status": "ok", "degraded_reason": None}
    report.update(dict.fromkeys(_COUNTERS, 0))
    report.update(
        {
            "errored_reasons": {},
            "searched_at": None,
            "model": _model_label(s["model"]),
            "prompt_id": s["prompt_id"],
            "outcomes": [],
            "outcomes_truncated": False,
        }
    )
    return report


def _log_completed(report: dict[str, Any]) -> None:
    """Counters only: no names, queries or URLs."""
    logger.info(
        COMPLETED_EVENT,
        extra={
            "web_status": report["status"],
            "degraded_reason": report["degraded_reason"],
            **{f"web_{key}": report[key] for key in _COUNTERS},
            "web_errored_reasons": dict(report["errored_reasons"]),
        },
    )


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    s = _settings(ctx.config or {})
    data = inputs.data
    output = copy.deepcopy(data) if isinstance(data, dict) else None
    analysis = _walk(output, s["analysis_path"]) if output is not None else None
    if not isinstance(analysis, dict):
        raise NodePermanentError(
            f"{NODE}: no analysis object at analysisPath={s['analysis_path']!r}"
        )
    clock = getattr(ctx, "clock", None) or _now
    started = clock()
    report = _new_report(s)
    items = _walk(analysis, s["segments_path"])
    items = items if isinstance(items, list) else []
    if not items:
        report["status"] = "skipped"
        output["web_classification"] = report
        _log_completed(report)
        return NodeOutput(data=output)
    for item in items:
        if isinstance(item, dict) and not isinstance(item.get(s["organizations"]), list):
            item[s["organizations"]] = []

    occurrences, report["skipped_unnamed"] = _collect(items, s)
    groups = _group(occurrences)
    report["groups"] = len(groups)
    report["searched_at"] = _iso(_utcnow())

    searcher = _Searcher(None, s, clock, started, report)
    pending: list[_Group] = []
    for group in groups:
        if len(group.name) > _MAX_NAME:
            group.outcome, group.reason = "kept", "name_too_long"
            continue
        if s["reuse"] and not searcher.over_budget() and _reuse(ctx, group, s, report):
            report["reused"] += 1
            continue
        group.query = _query(group.name, group.context)
        pending.append(group)
    pending = _cap_organizations(pending, s, report)

    if pending and getattr(ctx, "models", None) is None:
        report["status"], report["degraded_reason"] = "degraded", "models_unavailable"
        logger.error(
            "classify-entities-web: no Models Service client; names are kept as extracted "
            "and nothing is searched. Remedy: redeploy the pipeline so the node gets "
            "MODELS_SERVICE_URL",
            extra={"degraded_reason": "models_unavailable"},
        )
        for group in pending:
            group.outcome, group.reason = "errored", "classify_error"
        pending = []

    if pending:
        client = getattr(ctx, "web_search", None)
        if client is None:
            try:
                client = _build_client()
            except Exception:  # noqa: BLE001 - no boto3, no bedrock-agentcore service, ...
                client = None
        searcher.client = client
        # The step's recorded calls must not keep the extracts (R7): register the filter
        # before the first search, or do not search at all.
        add_filter = getattr(call_recorder, "add_filter", None)
        if call_recorder.is_recording() and add_filter is None:
            searcher.open("sdk_missing_operation", "MissingRecorderFilter", _RECORDER_REMEDY)
            for group in pending:
                group.outcome, group.reason = "errored", "web_search_unavailable"
        elif client is None or not hasattr(client, "invoke_web_search"):
            searcher.open("sdk_missing_operation", "MissingOperation", _SDK_REMEDY)
            for group in pending:
                group.outcome, group.reason = "errored", "web_search_unavailable"
        else:
            if add_filter is not None:
                add_filter(_without_extracts)
            _run_searches(searcher, pending)
        if searcher.open_reason is not None:
            report["status"], report["degraded_reason"] = "degraded", searcher.open_reason
        candidates = [g for g in pending if not g.outcome and g.results]
        if candidates:
            _classify(ctx, candidates, s, searcher, report)

    moves: list[_Occurrence] = []
    for group in groups:
        applied = None
        if group.reused:
            applied = group.verdict
        elif not group.outcome:
            applied = _validate(group, s, report)
        if applied is not None:
            _apply(group, applied, s, report, moves)
        _to_card_name(group, report)
        if group.outcome == "kept":
            report["kept"] += 1
        elif group.outcome == "errored":
            report["errored"] += 1
            reasons = report["errored_reasons"]
            reasons[group.reason] = reasons.get(group.reason, 0) + 1
        row = _outcome_row(group, applied)
        if len(report["outcomes"]) < _MAX_OUTCOMES:
            report["outcomes"].append(row)
        else:
            report["outcomes_truncated"] = True
    _move(moves, s, report)
    if report["status"] == "ok" and report["errored"]:
        # 1.2.0: a run that did not check every name never reports ok.
        report["status"] = "partial"

    output["web_classification"] = report
    _log_completed(report)
    return NodeOutput(data=output)

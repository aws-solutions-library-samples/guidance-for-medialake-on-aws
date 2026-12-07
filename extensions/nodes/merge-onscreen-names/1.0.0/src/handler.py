"""Merge on-screen lower-third names into the transcript analysis (additive).

**What problem this solves.** The lower-third lane reads name cards per FRAME
(``analyze-image`` + the lower-third prompt), keyed by the speaker turn the frame
was grabbed in. The transcript lane produces the analysis whose participants are
keyed by the SAME speaker handle. This node is the join: it aggregates the
per-frame readings into candidate names per speaker and writes the right one onto
the matching participant — as ``name_on_screen`` plus role/organisation and a
``name_on_screen_verified`` flag. When the card is clearly the SAME name the ASR
transcript spelled worse, it is promoted to the canonical name and the spoken
rendering is kept as an alias (``name_as_spoken``); otherwise the merge stays
additive and ``collect-entities`` keeps the transcript name canonical with the
card as an alias.

**Why the card can win the canonical name.** The lower third is the broadcaster's
own on-screen assertion and outranks an ASR rendering of the same name. So when
the chosen card is a high-similarity variant of the spoken name (same person,
better spelling), it becomes canonical; a card that does NOT resemble the spoken
name is treated as someone else's and never bound to this speaker.

**Aggregation and selection.** Per speaker, only frames with ``nameCard == true``
and a printed ``name`` count, ranked by frequency. The FINAL choice, though, is
made against the spoken name: the candidate most similar to it wins, so a
co-anchor's card shown repeatedly during a long turn cannot outvote the speaker's
own brief intro card. If no candidate resembles the spoken name, none is
attached.

**Unmatched cards.** A name card whose frame's speaker has no participant — a
correspondent who is captioned but never speaks (the Corey Waldstein case) — is
not dropped: it is reported under ``on_screen_unmatched`` for the collector to
create as a persona or route to review.

**Cross-turn fallback (1.1.0).** Per-turn aggregation cannot reach a CO-ANCHOR. A
two-anchor card names both people while only one is talking: measured on a real
broadcast, "HAILEY REINZ / TOM BERTRAND" was on screen for exactly two frames of the
first anchor's turn and gone before the second spoke, so the second anchor had no
card of his own and kept the ASR's "Tom Bertram" with nothing to correct it — even
though the right spelling was sitting in that card's ``verbatimText`` and would have
promoted at 0.87.

So a speaker with a spoken name and NO card of their own now falls back to a pool of
every name-shaped string read anywhere in the asset (see :func:`cross_turn_pool`),
under its own stricter ``crossTurnThreshold``. A card read during a speaker's own
turn is already circumstantial evidence it is theirs; one read elsewhere is not, and
has to earn the binding on the name alone. Provenance is recorded on every bound
participant as ``name_on_screen_origin`` (``own_turn`` / ``cross_turn``), because the
two are different strengths of evidence and a reviewer needs to tell them apart.

Set ``crossTurnThreshold`` above 1.0 to disable the fallback and get 1.0.0's
behaviour exactly.

**Placing an unmatched card in the item it belongs to (1.2.0).** Up to 1.1.0
``on_screen_unmatched`` was a terminal diagnostic: documented as "feed to
collect-entities", read by nothing. That list is not an edge case. On a real
programme it held three people the broadcaster had captioned by name, role AND
organisation while they spoke on camera — a House Speaker, a Secretary of State and
a think-tank fellow — every one of whom reached the graph only as a ``mentions``,
because none of them was ever a participant of anything.

They are not lost by a bug upstream. Each speaks inside a ``clip`` (or
``monologue``) item whose ``participants`` is ``[]`` by the extraction prompt's own
instruction — a soundbite is not a conversation, so nobody is listed as taking part
in it. The segmentation is right; what is missing is a home for a person who
demonstrably speaks in the ASSET without participating in an INTERVIEW.

So each unmatched card is now placed into the item whose span contains the frames
it was read on, as an entry in a per-item ``on_screen_speakers`` list. That gives a
downstream ``collect-entities`` spec something per-item to iterate — the only shape
it can consume, since its ``itemsPath`` resolves against an item and never against
the analysis root — and lets the pipeline attach these people to the asset rather
than to an interview they were not in.

The claim the list makes is deliberately the weaker, true one: *this person speaks
in this asset, and here is where*. Not that they participated in a conversation.

**Name normalisation, and why it is required rather than cosmetic.** A card reads
"REP. DALE HENDRY"; the same man is "Dale Hendry" in the transcript's
``mentioned_people``. Emitted verbatim, the card would mint a SECOND person entity
whose name differs from the one already in the graph — replacing a demoted person
with a duplicated one, which is worse than the defect. So the emitted ``name`` is
title-cased and has a leading honorific removed, which makes it match the spelling
the transcript already carries; the verbatim caption is kept alongside it so the
broadcaster's own reading is never discarded.

Set ``placeUnmatchedCards`` to false to switch the whole behaviour off and get
1.1.0's output exactly.

**Anchors (1.3.0).** Up to 1.2.0 a participant the analysis left nameless took the
FIRST card read on its speaker's turns, untested, and was flagged verified. On a real
programme that gave the co-anchor's speaker id to a guest: the analysis named the
co-anchor in one interview item out of six, and in the other five his slot took the
hand-over caption of the guest he was introducing, still on screen three seconds into
his turn. ``collect-entities`` then handed the speaker id to that guest. So 1.3.0
works out who each speaker id is across the whole asset before it binds anything:

* **One person per name.** A caption naming two people ("HAILEY REINZ, TOM BERTRAND")
  is split into its people wherever it is read: the per-speaker aggregation, the
  cross-turn pool and the title card. A joint name never leaves the node.
* **Presenters.** Speaker ids that take part in most interview items are the
  programme's presenters. Each is paired, by similarity with its spoken names, with
  a person on the opening title card. A presenter's nameless slots take the
  presenter's name in every item; a card read on a presenter's turn binds to them
  only if it matches them; and a guest's name never takes a presenter's speaker id.
* **Speaker handles.** After the named pass, the names a speaker id carries are
  collected. When they are all one person under the token rule ``collect-entities``
  uses, that name fills the speaker id's nameless slots, marked
  ``name_origin: speaker_handle``. Two different people on one id are reported as
  ``ambiguous`` and nothing is propagated.
* **Guarded nameless binding.** What is still nameless takes a card only when its
  cards are one person (or a clear majority with count >= 2) and that person is not
  already a participant on another speaker id. Such a binding is untested by
  similarity, so it is written ``name_on_screen_verified: false``.

A name the analysis gave is never overwritten, and ``name_as_spoken`` is never
written for a filled slot. ``propagateSpeakerNames``, ``presenterGuard`` and
``guardNamelessBinding`` each restore 1.2.0's output for their behaviour.

**The card's organisation (1.4.0).** Up to 1.3.0 a bound card's organisation rode
along as ``on_screen_organization`` and the transcript's ``affiliation`` stayed
canonical, misheard or not. On a real programme the card read "DOKK SOLUTIONS", the
analysis wrote "Dock Solutions", and the web step then confirmed the misspelling with
sources about a same-name drilling company. The card is the broadcaster's own
spelling, so 1.4.0 lets it win, but only where it is the same organisation:

* **Promotion.** A spoken affiliation is replaced by the card's organisation only when
  the card was tested against the person's name (``name_on_screen_verified``), both
  have the same number of letter-and-digit words, the whole strings and every
  differing word pair are at least ``affiliationPromoteThreshold`` (0.72) similar,
  and they differ by more than letter case. The spoken form is kept as
  ``affiliation_as_spoken`` (an alias downstream) and the origin as
  ``affiliation_source: lower_third``. An all-caps card is put in display case by
  borrowing each word's casing from the spoken word it matches, otherwise
  title-casing it ("DOKK SOLUTIONS" over "Dock Solutions" gives "Dokk Solutions").
* **Confirmation.** A card equal to the affiliation after case folding changes
  nothing but records ``affiliation_source: lower_third``.
* **Fill.** A participant with no spoken affiliation takes a verified card's
  organisation unless the card line is a role line ("IN THE HARGROVE ADMINISTRATION"),
  in readable case and without ``affiliation_as_spoken``.
* **Kept.** A longer or different card organisation ("NORTHWIND NEWS" for
  "Northwind") never replaces a spoken one, and an organisation only spoken is never
  touched. Every card organisation not used is reported under ``affiliations.kept``.

``promoteAffiliations: false`` restores 1.3.0's output exactly.

**The anchor's own card, titles, and voices heard per item (1.5.0).** On a real
programme without a title card the anchor kept the ASR's "Haylee Ryons": her one
own-turn card "HAILEY REINZ" scored 0.583 against it, under the 0.6 presenter
threshold, so it was filtered out, then placed as a second, voiceless person on her
own speaker id. 1.5.0:

* **Sounds alike.** A card read on the speaker id's own turns that sounds like the
  spoken name (:func:`_sounds_alike`: a Soundex key per token, equal token counts of at
  least two, and similarity at least ``nameSimilarityThreshold``) matches the presenter
  and is promoted, marked ``name_on_screen_match: phonetic``. Never applied to the
  cross-turn pool, and refused when the card names somebody on another speaker id.
  ``phoneticNameMatch: false`` restores 1.4.0.
* **One voice, one person.** A card left unmatched on a participant's speaker id is
  not placed (``placeOnParticipantIds: true`` restores 1.4.0).
* **Titles.** Names written from a card lose their leading titles, glued ones too
  ("Rep.Bryce Donnelly"), kept as ``name_title`` (``stripCardTitles``, ``titleWords``).
* **Confirmation.** A verified card equal to the name records ``name_source:
  lower_third`` without renaming it (``confirmNamesFromCards``).
* **Voices heard per item.** With ``cues``, a participant with no cue in its item is
  moved to ``mentioned_people`` (``moveSilentParticipants``); a captioned clip voice
  read on two frames inside an interview joins it (``joinItemKinds``); a nameless slot
  binds its own item's card first (``itemLocalCards``).

**Interview boundaries from the cues (1.6.0).** The analysis draws an interview's
span from the text; the cues say who speaks when. On a real programme the presenter's
set-up line before a guest, the guest's last answer after the next item began, and the
presenter's "thank you" closing each interview were left outside it. With a
``refineBoundaries`` block and usable ``cues``, four rules run on the
partition before every name pass, in this order (:func:`refine_boundaries`):

* **c, lead-in and tail.** A single-voice ``untyped`` or ``monologue`` item of at most
  ``leadInSeconds`` (45) whose voice speaks in the following interview joins it, unless
  it follows a ``clip``; otherwise one of at most ``tailSeconds`` (30) straight after an
  interview whose voice speaks there joins that one. The first and last items with
  speech, ``programme_frame`` and ``clip`` items never join.
* **d, turn snap.** When interview B opens with cues of a non-presenter voice of the
  preceding interview A that does not speak in B after B's own new voice starts, those
  leading cues move to A.
* **g, guest change.** An interview splits where its guests change completely: no
  non-presenter voice on both sides, each side with a guest taking at least
  ``minGuestTurns`` (2) turns.
* **f, closing thanks.** The presenter cues opening the next item within 3 s of an
  interview's end, up to one containing a ``closingWords`` word ("thank"), move into it.

Presenters are the top talker plus every voice heard in at least ``presenterShare``
(0.6) of the interview items. A boundary is always a cue's own start or end value.
Mentions move with their ``name_evidence_start_time``, participants with their voices.
Each change is listed in ``refined`` and counted in ``merge_counts.boundaries_refined``;
with ``segmentItems`` the timeline rows are rebuilt from the final items as
normalize-partition writes them. Merging adjacent interviews (rule a) is not
implemented. No block, or ``enabled: false``, gives 1.5.0's output exactly.

**Participants who speak, party lines, spoken variants, two cards on one clip voice,
a lane for the rest of the programme (1.7.0).** Each key is opt-in; absent,
the output is 1.6.0's exactly.

* **``minParticipantSeconds``.** A non-presenter whose speaker id has less than this
  many seconds of its own cues starting inside an item is not a participant of it: a
  named one moves to ``mentioned_people`` (``reason: backchannel``), an unnamed one is
  dropped. Runs after the presenter pre-pass and before any name pass, so a one-word
  "Yeah." is never filled from its speaker handle into somebody else's interview.
  Presenters (the pre-pass ids, the top talker and every voice in at least
  ``presenterShare`` of the interview items) are exempt.
* **``rejectPartyLines``.** A card organisation line made only of a party and a US
  state or district ("(R) ALABAMA", "(R-GA)", "R-Ala.", "Republican, Alabama") is
  never used as an affiliation; it is kept as ``party``.
* **``unifySpokenVariants``.** After every name pass, a mentioned person who sounds
  like exactly one card-verified person of the asset, with the identical surname and
  no gendered given-name pair (Eric/Erica), takes the card's name; the spoken form is
  kept as ``name_as_spoken`` on the mention and ``name_heard_as`` on the person.
* **``refineBoundaries.closingWindowSeconds``.** The closing-thanks window (3 s).
* **``placeEachCardPerson``.** An unmatched clip voice whose card frames in one item
  name two or more people, each on at least two frames, at separate times and with
  that voice speaking at each, places each person with their own first card time
  (diarization put two speakers on one id).
* **``extraSegmentItems``.** More write-ready lanes, built like ``segmentItems`` from
  the final items, each written to its ``outputField``; ``payloadNames`` collects the
  ``name`` values of item lists into a payload array.

**One handler for both lines (1.12.0).** 1.12.0 is 1.7.0 with the live-source line's
fixes (its 1.8.0-1.11.0, numbered 1.3.0-1.6.0 there), each ON by default because each
fixes a defect validated on real programmes: ``exclusiveCardNames`` (a nameless voice
never takes a card another speaker owns, so a guest and an anchor are no longer merged
into one person), ``maxCardSpeakers`` (1: a card on screen across several voices names
none of them), ``oneParticipantPerSpeaker`` (one diarized voice is one participant per
item; the other named entries become mentions) and one casing rule,
:func:`display_name` (Mc/Mac, hyphen and apostrophe parts) for every name a card writes;
``name_on_screen`` keeps the card as printed. ``priorReadings`` and ``speakerMap`` (a live hour's
incremental runs) are settings, empty by default. Set ``exclusiveCardNames`` /
``oneParticipantPerSpeaker`` false and ``maxCardSpeakers`` 0 to get 1.7.0's binding.

**Unattested names (1.12.1).** With ``withdrawUnattestedNames`` (on by default) and
usable ``cues``, a participant name with no ``name_as_spoken``, never spoken in a cue and
resembling no card read in the programme is cleared before the presenter pre-pass, so
the voice is named like any other nameless one (:func:`withdraw_unattested_names`).
False gives 1.12.0's output.

**Clip voices (1.12.2).** The partition prompt lists the voice of a clip played inside
an interview as one of its participants, so a soundbite's speaker became a guest of the
interview and a person who took part in it. With usable ``cues``, a non-presenter voice
that takes at most ``clipVoiceMaxTurns`` (1) turns in an interview item while another
non-presenter takes at least ``refineBoundaries.minGuestTurns`` (2) is taken out of its
participants before any name pass: a named one moves to ``mentioned_people`` (``reason:
clip_voice``), an unnamed one is dropped (:func:`withdraw_clip_voices`). Each is listed
in ``clip_voices``. ``clipVoiceMaxTurns: 0`` gives 1.12.1's output.

**A clip on another guest's voice (1.12.3).** An item with no conversation around the
voice was left alone in 1.12.2, so a soundbite played into an interview whose guest's
answers diarization merged into the host stayed a participant. When such a named voice
takes at most ``clipVoiceMaxTurns`` bracketed turns and its speaker id is other named
people's in other interview items, where they take at least
``refineBoundaries.minGuestTurns`` turns, and never this person's, and the presenters
speak at least ``refineBoundaries.presenterShare`` (0.6) of the item, it is a clip voice
too: one voice is one person. A lone guest on a voice of their own, or back on it, is
kept.

**A guest on the presenter's voice (1.12.4).** With ``settlePresenterVoices`` (on by
default; off gives 1.12.3's output), diarization sometimes merges a guest's
answers into the presenter's speaker id, and the analysis then names that id after the
guest in that one item and leaves the presenter out of it. The speaker id's handle read
as two people, so the presenter went unnamed, and the item linked the guest on the
presenter's voice in place of the presenter. When a presenter's speaker id is named one
person in at least ``presenterMinShare`` of the interview items that name it and another
person in fewer, the majority is the presenter: each minority entry takes the
presenter's name, and the guest it named moves to ``mentioned_people`` (``reason:
presenter_voice``). Each is listed in ``presenter_voices``.

Pure data transform: no AWS, no network. Driven entirely by configurable paths,
like ``collect-entities`` / ``normalize-partition``.
"""

from __future__ import annotations

import copy
import difflib
import json
import logging
import math
import os
import re
import sys
import unicodedata
from collections import Counter
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and os.path.abspath(_layer_path) not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

__all__ = [
    "aggregate_names",
    "cue_records",
    "cue_rows",
    "handler",
    "identify_presenters",
    "merge_into_analysis",
    "move_silent_participants",
    "withdraw_clip_voices",
    "pair_presenters",
    "promote_affiliations",
    "read_title_people",
    "refine_boundaries",
]

logger = logging.getLogger(__name__)


def _walk(data: Any, path: str | None) -> Any:
    """Dot-path walk through dicts and lists; None on any missing segment."""
    if not path:
        return data
    node = data
    for part in path.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, (list, tuple)) and part.isdigit():
            idx = int(part)
            node = node[idx] if idx < len(node) else None
        else:
            return None
        if node is None:
            return None
    return node


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    return [value]


def _clean(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _similarity(a: str, b: str) -> float:
    """Normalised similarity of two names in [0, 1], case/space-insensitive.

    Used to pick, among the cards read during a speaker's turn, the one that is
    actually THIS speaker's — the card most similar to the diarized spoken name —
    and to decide whether that card is the same name spelled better (promote) or
    a different person's card shown mid-turn (reject).
    """
    na = " ".join(str(a).casefold().split())
    nb = " ".join(str(b).casefold().split())
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


#: ``Mac`` surnames title-cased as ``MacX``. A closed list on purpose: "MACHADO" or
#: "MACKEY" are not ``MacHado`` / ``MacKey``, and a wrong capital in a person's name is
#: worse than a plain one. ``Mc`` is always ``McX``.
_MAC_NAMES = frozenset(
    {
        "macarthur",
        "macdonald",
        "macdougall",
        "macgregor",
        "macintyre",
        "mackenzie",
        "maclean",
        "macleod",
        "macmillan",
        "macneil",
        "macpherson",
    }
)


def _cap(part: str) -> str:
    low = part.lower()
    if len(low) > 3 and low.startswith("mc"):
        return "Mc" + low[2:].capitalize()
    if low in _MAC_NAMES:
        return "Mac" + low[3:].capitalize()
    return low.capitalize()


def display_name(name: str) -> str:
    """Title-case an ALL-CAPS card name; leave an already mixed-case one as read.

    Broadcaster cards come both ways ("RONALI VAREK" and "Karissa McDonough"). Only a
    name with no lowercase letter is normalised, so a correct "McCormick" is never
    flattened. Each word's hyphen and apostrophe parts are capitalised on their own
    ("O'Neil-Brown"), ``Mc`` gives ``McX`` and :data:`_MAC_NAMES` give ``MacX``
    (1.12.0: the one casing rule of the node; ``str.title`` gave "O'Neil" as "O'Neil"
    but "MCKEE" as "Mckee").
    """
    n = str(name).strip()
    if not n or any(ch.islower() for ch in n) or not any(ch.isalpha() for ch in n):
        return n
    words = []
    for word in n.split():
        hyphen_parts = []
        for hyphen_part in word.split("-"):
            hyphen_parts.append("'".join(_cap(p) for p in hyphen_part.split("'")))
        words.append("-".join(hyphen_parts))
    return " ".join(words)


#: The name every earlier caller used; one implementation.
_display_case = display_name


#: Titles a broadcaster prints in front of a name on a lower third. Stripped from the
#: name a card contributes to the graph, because the transcript never carries them and
#: an entity that keeps one does not match the same person named anywhere else — "REP.
#: DALE HENDRY" and "Dale Hendry" would be two people.
#:
#: Deliberately a SHORT, closed list of the forms actually seen on air rather than an
#: attempt at every honorific in use. A title this list misses costs a duplicate entity
#: that a reviewer can merge; a surname it strips by mistake costs a person their name,
#: which is not recoverable downstream. Overridable per pipeline via ``honorifics``.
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

#: 1.4.0's abbreviation list, kept so a pipeline (and the equivalence test) can ask
#: for 1.4.0's title behaviour exactly. ``judge``, ``mayor``, ``chairman`` and
#: ``chairwoman`` moved to :data:`_TITLE_WORDS` in 1.5.0.
_HONORIFICS_1_4_0 = frozenset(
    {
        "rep",
        "sen",
        "sec",
        "gov",
        "pres",
        "amb",
        "gen",
        "adm",
        "col",
        "capt",
        "lt",
        "maj",
        "sgt",
        "dr",
        "prof",
        "mr",
        "mrs",
        "ms",
        "judge",
        "mayor",
        "chairman",
        "chairwoman",
    }
)

#: Full-word titles (1.5.0). A full word can also be somebody's given name or surname
#: ("Judge Reinholt", "Mayor Addison"), so one is stripped only when at least TWO name
#: tokens remain. A kept title costs a duplicate a reviewer can merge; a stripped
#: surname is not recoverable. Overridable per pipeline via ``titleWords``.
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

#: At most this many leading titles are removed ("Lt. Gov. Jane Doe").
_MAX_TITLES = 2

#: A first token with an abbreviation glued to the name by its dot ("Rep.Bryce").
_GLUED_TITLE = re.compile(r"^([A-Za-z]{2,5})\.(\S+)$")


class TitleRules(frozenset):
    """The abbreviation set, plus 1.5.0's full-word titles and switch.

    A ``frozenset`` of abbreviations, so every 1.4.0 call site that takes
    ``honorifics`` keeps working unchanged; :func:`_strip_honorific` reads the two
    extra attributes to decide whether 1.5.0's :func:`_split_title` applies.
    """

    words: frozenset[str]
    split: bool

    def __new__(
        cls,
        abbreviations: Any = (),
        words: Any = (),
        *,
        split: bool = True,
    ) -> TitleRules:
        rules = super().__new__(cls, abbreviations)
        rules.words = frozenset(words)
        rules.split = split
        return rules


def _split_title(
    name: str,
    honorifics: frozenset[str] | set[str],
    title_words: frozenset[str] | set[str] = _TITLE_WORDS,
) -> tuple[str, str]:
    """``(title, rest)``: the leading printed titles of a name, and the name without them.

    * An abbreviation (``honorifics``) is removed with or without its dot when at
      least one token remains: "Sen. Warner" -> ("Sen.", "Warner").
    * An abbreviation glued to the name by its dot is split there: "Rep.Bryce
      Donnelly" -> ("Rep.", "Bryce Donnelly"). Only with the dot, so "Drew" and "Revis"
      are never cut.
    * A full title word (``title_words``) is removed only when at least two tokens
      remain: "Speaker Dale Hendry" -> "Dale Hendry", "Judge Reinholt" stays whole.
    * At most two leading titles; a title word later in the name is part of it.

    Case-insensitive. ``title`` is the removed tokens as printed, joined by a space;
    ``""`` when nothing was removed. Non-strings and over-long text are returned
    unchanged with no title.
    """
    if not isinstance(name, str):
        return "", _clean(name)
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


def _strip_honorific(name: str, honorifics: frozenset[str] | set[str]) -> str:
    """Drop a leading printed title, so a card's name matches the transcript's.

    Requires a REMAINDER: "SEN. WARNER" yields "WARNER", but a card reading only
    "JUDGE" is returned untouched rather than emptied. Only the first token is ever
    considered — a name is not walked looking for titles, because "Miller" appearing
    mid-name is a surname, not a rank.

    Given 1.5.0 :class:`TitleRules` with ``split`` on, this is :func:`_split_title`'s
    remainder: glued titles, full-word titles and two leading titles.
    """
    if isinstance(honorifics, TitleRules) and honorifics.split:
        return _split_title(str(name).strip(), honorifics, honorifics.words)[1]
    text = str(name).strip()
    if not text:
        return ""
    head, _, rest = text.partition(" ")
    if not rest.strip():
        return text
    if head.rstrip(".").casefold() in honorifics:
        return rest.strip()
    return text


def _title_and_name(name: str, honorifics: frozenset[str] | set[str]) -> tuple[str, str]:
    """The title a name loses under ``honorifics``, and the name it leaves.

    1.4.0's rules (a plain set, or ``split`` off) never report a title.
    """
    if isinstance(honorifics, TitleRules) and honorifics.split:
        return _split_title(str(name).strip(), honorifics, honorifics.words)
    return "", _strip_honorific(name, honorifics)


# ---------------------------------------------------------------------------
# Sounds alike (1.5.0)
# ---------------------------------------------------------------------------

#: American Soundex digits.
_SOUNDEX = {
    **dict.fromkeys("bfpv", "1"),
    **dict.fromkeys("cgjkqsxz", "2"),
    **dict.fromkeys("dt", "3"),
    "l": "4",
    **dict.fromkeys("mn", "5"),
    "r": "6",
}

#: Leading spellings of one sound, rewritten before coding.
_LEADING_SOUNDS = (("ph", "f"), ("kn", "n"), ("wr", "r"), ("ps", "s"))


def _sound_key(token: Any) -> str:
    """A four-character phonetic key for one name token; ``""`` when it has no letter.

    American Soundex with two changes, so an ASR rendering and a printed card of the
    same name meet: a few leading spellings of one sound are normalised first
    (``ph``->``f``, ``kn``->``n``, ``wr``->``r``, ``ps``->``s``, a soft ``c``->``s``, a
    hard ``c`` or a ``q``->``k``), and the first letter is written as its code digit
    when it has one, so "Velden" and "BELDEN" are both ``1435``. ``h`` and ``w`` do not
    separate equal codes; vowels do.
    """
    if not isinstance(token, str):
        return ""
    folded = unicodedata.normalize("NFKD", token).casefold()
    s = "".join(ch for ch in folded if "a" <= ch <= "z")
    if not s:
        return ""
    for prefix, sound in _LEADING_SOUNDS:
        if s.startswith(prefix):
            s = sound + s[len(prefix) :]
            break
    if s[0] == "c":
        s = ("s" if len(s) > 1 and s[1] in "eiy" else "k") + s[1:]
    elif s[0] == "q":
        s = "k" + s[1:]
    first = _SOUNDEX.get(s[0])
    out = first if first else s[0].upper()
    previous = first
    for ch in s[1:]:
        if ch in "hw":
            continue
        code = _SOUNDEX.get(ch)
        if code is None:
            previous = None
            continue
        if code != previous:
            out += code
        previous = code
    return (out + "000")[:4]


def _sound_tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[\s\-]+", name) if any(ch.isalpha() for ch in t)]


def _sounds_alike(
    a: Any,
    b: Any,
    floor: float,
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
) -> bool:
    """Whether two renderings of a name are the same sounds in different letters.

    Both lose their leading titles, then must have the same number of tokens (at least
    two), the same :func:`_sound_key` token by token in order, and a
    :func:`_similarity` of at least ``floor``. "Haylee Ryons" / "HAILEY REINZ" and
    "Tom Bertram" / "TOM BERTRAND" do; "Tom Bertram" / "Paula Richardson" does not.
    """
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    if len(a) > _MAX_NAME_CHARS or len(b) > _MAX_NAME_CHARS:
        return False
    ta = _strip_honorific(a, honorifics)
    tb = _strip_honorific(b, honorifics)
    xs, ys = _sound_tokens(ta), _sound_tokens(tb)
    if len(xs) != len(ys) or len(xs) < 2:
        return False
    for x, y in zip(xs, ys, strict=True):
        kx = _sound_key(x)
        if not kx or kx != _sound_key(y):
            return False
    return _similarity(ta, tb) >= floor


def _seconds(value: Any) -> float | None:
    """Parse ``hh:mm:ss(.sss)`` or a bare number into seconds, or ``None``.

    Needed only to decide which item a frame falls inside — never to emit. A time this
    node writes out is always a value it was given, copied, so no formatting choice of
    ours can leak into the payload. Same rule ``normalize-partition`` follows for cue
    boundaries.
    """
    if value is None:
        return None
    text = str(value).strip()
    m = re.match(r"^(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$", text)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    try:
        return float(text)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# One person per name (1.3.0)
# ---------------------------------------------------------------------------

#: What a caption puts between two people's names. ``and`` counts only as a whole
#: word between spaces, so "Alexandra" is never cut.
_PEOPLE_SEPARATOR = re.compile(r"\s*[,;/|&+\u00b7\u2022]\s*|\s+and\s+", re.IGNORECASE)

#: Words no person's name is made of, but programme titles, straps and organisations
#: are: "Lantern at Six", "NORTHWIND NEWS", "Live at Five". A part holding one of
#: them is not a person, so the text it came from is not split.
_NOT_NAME_WORDS = frozenset(
    {"of", "the", "for", "on", "in", "at", "with", "from", "to", "news", "live"}
)

#: The reader's own ``maxLength``. Anything longer is not a caption name.
_MAX_NAME_CHARS = 200


def _name_shaped(text: str, honorifics: frozenset[str] | set[str]) -> bool:
    """Whether ``text`` looks like one person's printed name.

    Two to four tokens after a leading title is dropped, each starting with a letter
    and holding no digit, none of them a word only titles and straps use. Deliberately
    strict: it decides whether a caption is SPLIT, and a wrong split turns one
    organisation into two people, while a missed split leaves a joint string the
    similarity tests downstream still refuse.
    """
    stripped = _strip_honorific(str(text), honorifics)
    tokens = stripped.split()
    if not 2 <= len(tokens) <= 4:
        return False
    for token in tokens:
        if not token[0].isalpha() or any(ch.isdigit() for ch in token):
            return False
        if token.rstrip(".").casefold() in _NOT_NAME_WORDS:
            return False
    return True


def _split_people(text: Any, honorifics: frozenset[str] | set[str] = _HONORIFICS) -> list[str]:
    """Split a caption naming several people into one string per person.

    "HAILEY REINZ, TOM BERTRAND" yields both anchors. The split is accepted only when it
    gives at least two parts and EVERY part is name-shaped (:func:`_name_shaped`);
    otherwise the text comes back unchanged, so "Smith, John", "Johnson & Johnson" and
    "Marco Pellegrin / NORTHWIND NEWS" stay as read. Parts are returned as printed: the
    caller decides on case and titles, as it does for any other card.
    """
    raw = _clean(text)
    if not raw:
        return []
    if len(raw) > _MAX_NAME_CHARS:
        return [raw]
    parts = [p.strip() for p in _PEOPLE_SEPARATOR.split(raw)]
    parts = [p for p in parts if p]
    if len(parts) < 2 or not all(_name_shaped(p, honorifics) for p in parts):
        return [raw]
    return parts


def _name_tokens(name: str) -> frozenset[str]:
    """Case-folded alphanumeric name tokens.

    A copy of ``collect-entities``' rule, kept identical: the two nodes must agree on
    when two names are one person, or a speaker id this node calls resolved would be
    a conflict there.
    """
    return frozenset(t for t in re.split(r"[^\w']+", name.casefold()) if t)


def _same_person(a: str, b: str) -> bool:
    """Whether two names for one handle are one person under two renderings.

    A copy of ``collect-entities``' rule, kept identical. A name whose tokens are a
    subset of the other's is the same person ("Haylee" and "Haylee Ryons"); two names
    with no such containment are two people. Deliberately not fuzzy.
    """
    ta, tb = _name_tokens(a), _name_tokens(b)
    if not ta or not tb:
        return True
    return ta <= tb or tb <= ta


def _one_person(a: str, b: str) -> bool:
    """:func:`_same_person` that never calls an empty name a match.

    ``_same_person`` treats a tokenless side as compatible, which is right where it is
    used (a handle claimed once) and wrong here, where a match ACTS: it binds a card or
    refuses one.
    """
    if not _name_tokens(a) or not _name_tokens(b):
        return False
    return _same_person(a, b)


def _group_people(
    readings: list[tuple[str, int]], honorifics: frozenset[str] | set[str]
) -> list[dict[str, Any]]:
    """Group card readings by person under the token rule, largest group first.

    Each group keeps the reading it was read as most often (``card``), so a binding can
    still write the caption exactly as printed. Ties keep reading order, so the result
    is deterministic.
    """
    groups: list[dict[str, Any]] = []
    for name, count in readings:
        person = _strip_honorific(name, honorifics)
        for group in groups:
            if _one_person(group["person"], person):
                group["count"] += count
                group["members"][name] = group["members"].get(name, 0) + count
                if len(_name_tokens(person)) > len(_name_tokens(group["person"])):
                    group["person"] = person
                break
        else:
            groups.append({"person": person, "count": count, "members": {name: count}})
    for group in groups:
        group["card"] = max(group["members"].items(), key=lambda kv: kv[1])[0]
    groups.sort(key=lambda g: -g["count"])
    return groups


def _clear_person(groups: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The one person a set of readings names, or ``None`` when it is ambiguous.

    One group; or a top group read at least twice that holds more than half of all
    readings. A 1/1/1 set is three different cards once each, which is exactly what a
    turn full of hand-over captions looks like, so it names nobody.
    """
    if not groups:
        return None
    if len(groups) == 1:
        return groups[0]
    total = sum(g["count"] for g in groups)
    top = groups[0]
    if top["count"] >= 2 and top["count"] * 2 > total:
        return top
    return None


def count_joint_frames(
    frames: list[dict[str, Any]],
    *,
    analysis_field: str,
    name_card_field: str,
    name_field: str,
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
) -> int:
    """How many name-card frames printed a joint name that was split."""
    count = 0
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        analysis = _walk(frame, analysis_field)
        if not isinstance(analysis, dict) or not bool(analysis.get(name_card_field)):
            continue
        if len(_split_people(analysis.get(name_field), honorifics)) > 1:
            count += 1
    return count


def timed_readings(
    frames: list[dict[str, Any]],
    *,
    speaker_field: str,
    analysis_field: str,
    name_card_field: str,
    name_field: str,
    time_field: str,
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
) -> dict[str, list[tuple[float, str]]]:
    """Per speaker, every split card reading with a parseable time.

    Used to ask what one ITEM's own frames say about a speaker id, which the
    asset-wide aggregation cannot answer. A frame whose time does not parse is left
    out rather than defaulted to 0.0, which would file it in the first item.
    """
    out: dict[str, list[tuple[float, str]]] = {}
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        analysis = _walk(frame, analysis_field)
        if not isinstance(analysis, dict) or not bool(analysis.get(name_card_field)):
            continue
        speaker = _clean(_walk(frame, speaker_field))
        at = _seconds(frame.get(time_field))
        if not speaker or at is None:
            continue
        for person in _split_people(analysis.get(name_field), honorifics):
            out.setdefault(speaker, []).append((at, person))
    return out


# ---------------------------------------------------------------------------
# Presenters (1.3.0)
# ---------------------------------------------------------------------------

#: More presenters than this is not a programme with anchors but a panel or a
#: badly over-segmented diarization, and no presenter rule should fire.
_MAX_PRESENTERS = 4


def identify_presenters(
    segments: list[Any],
    *,
    participants_path: str,
    participant_speaker_field: str,
    item_kind_field: str,
    item_kinds: list[str],
    item_start_field: str,
    min_items: int,
    min_share: float,
) -> dict[str, Any]:
    """Speaker ids that take part in most interview items: the programme's presenters.

    Read from the analysis AS WRITTEN, before anything is bound. Taking part means
    being listed in an item's participants, named or not: the defect this exists for
    is an anchor the analysis did NOT name.

    Participation rather than speaking time, because the node has no transcript input.
    On the programme this was built on it separates cleanly: the two anchors take part
    in 6 of 6 interviews, every guest in at most 2.
    """
    kinds = {k.casefold() for k in item_kinds}
    counted = [
        s
        for s in segments
        if isinstance(s, dict) and _clean(_walk(s, item_kind_field)).casefold() in kinds
    ]
    n = len(counted)
    starts = [t for t in (_seconds(s.get(item_start_field)) for s in counted) if t is not None]
    first_start = min(starts) if starts else None
    result: dict[str, Any] = {
        "status": "none",
        "interview_items": n,
        "ids": {},
        "first_start": first_start,
    }
    if n < min_items:
        return result
    bar = max(min_items, math.ceil(min_share * n))
    items_by_speaker: Counter[str] = Counter()
    for segment in counted:
        seen: set[str] = set()
        for p in _as_list(_walk(segment, participants_path or None)):
            if not isinstance(p, dict):
                continue
            speaker = _clean(p.get(participant_speaker_field))
            if speaker and speaker not in seen:
                seen.add(speaker)
                items_by_speaker[speaker] += 1
    ids = {s: c for s, c in sorted(items_by_speaker.items()) if c >= bar}
    if not ids:
        return result
    if len(ids) > _MAX_PRESENTERS:
        result["status"] = "too_many"
        result["ids"] = ids
        return result
    result["status"] = "ok"
    result["ids"] = ids
    return result


def read_title_people(
    frames: list[dict[str, Any]],
    presenter_ids: set[str],
    first_start: float | None,
    *,
    speaker_field: str,
    analysis_field: str,
    name_card_field: str,
    name_field: str,
    verbatim_field: str,
    time_field: str,
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
) -> list[dict[str, str]]:
    """The people on the opening title card, one entry per person.

    A title frame is a name-card frame read on a presenter's turn BEFORE the first
    interview item starts. Each contributes its printed name, split into people, plus
    every verbatim line that is one person's name: the reader has one ``name`` slot per
    frame, and the second anchor survives only in ``verbatimText``. "Northwind" (one
    token) and "Lantern at Six" (a title word) are not people.

    Deduplicated case-insensitively in reading order; each person keeps the speaker id
    of the frame it was first read on.
    """
    if first_start is None or not presenter_ids:
        return []
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    timed = []
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        at = _seconds(frame.get(time_field))
        if at is None or at >= first_start:
            continue
        timed.append((at, frame))
    timed.sort(key=lambda pair: pair[0])
    for _at, frame in timed:
        speaker = _clean(_walk(frame, speaker_field))
        if speaker not in presenter_ids:
            continue
        analysis = _walk(frame, analysis_field)
        if not isinstance(analysis, dict) or not bool(analysis.get(name_card_field)):
            continue
        people = list(_split_people(analysis.get(name_field), honorifics))
        for line in _as_list(analysis.get(verbatim_field)):
            for part in _split_people(line, honorifics):
                if _name_shaped(part, honorifics):
                    people.append(part)
        for person in people:
            key = person.casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append({"name": person, "speaker_id": speaker})
    return out


def pair_presenters(
    presenter_ids: list[str],
    spoken_refs: dict[str, list[str]],
    title_people: list[dict[str, str]],
    *,
    threshold: float,
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
) -> dict[str, dict[str, Any]]:
    """Pair each presenter with a title-card person by similarity, one to one.

    Every (presenter, person) pair scores the best similarity between the person and
    any name the analysis gave that presenter. Pairs are accepted greedily, highest
    score first, while the score reaches ``threshold``; ties go to the lower speaker id
    and then the earlier person, so the result is deterministic.

    Pairing by elimination (the last name left goes to the last presenter left) is
    deliberately not done: without a similarity test it is a guess.
    """
    scored: list[tuple[float, str, int]] = []
    for speaker in presenter_ids:
        refs = spoken_refs.get(speaker) or []
        for index, person in enumerate(title_people):
            score = max((_similarity(person["name"], r) for r in refs), default=0.0)
            if score >= threshold:
                scored.append((score, speaker, index))
    scored.sort(key=lambda t: (-t[0], t[1], t[2]))
    paired: dict[str, dict[str, Any]] = {}
    taken: set[int] = set()
    for score, speaker, index in scored:
        if speaker in paired or index in taken:
            continue
        taken.add(index)
        person = title_people[index]
        title, name = _title_and_name(_display_case(person["name"]), honorifics)
        paired[speaker] = {
            "name": name,
            "title": title,
            "card": person["name"],
            "card_speaker_id": person["speaker_id"],
            "card_origin": "own_turn" if person["speaker_id"] == speaker else "cross_turn",
            "similarity": round(score, 3),
        }
    return paired


def _matches_presenter(
    card: str,
    presenter: dict[str, Any],
    threshold: float,
    honorifics: frozenset[str] | set[str],
    *,
    phonetic_floor: float | None = None,
) -> bool:
    """Whether a card names this presenter.

    Similar enough to the presenter's name or to any name the analysis gave them, or
    the same person under the token rule ("JOE" for Tom Bertrand). With
    ``phonetic_floor`` (1.5.0), also when the card sounds like one of those names
    (:func:`_sounds_alike`): "HAILEY REINZ" for a presenter the ASR called "Haylee
    Ryons" scores 0.583 and fails a 0.6 similarity test.
    """
    person = _strip_honorific(_clean(card), honorifics)
    if not person:
        return False
    names = [presenter.get("name"), *(presenter.get("spoken") or [])]
    for name in names:
        if not name:
            continue
        if _similarity(person, name) >= threshold:
            return True
        if phonetic_floor is not None and _sounds_alike(person, name, phonetic_floor, honorifics):
            return True
    name = presenter.get("name")
    return bool(name) and _one_person(person, name)


def place_unmatched_cards(
    segments: list[Any],
    unmatched: list[dict[str, Any]],
    frames: list[dict[str, Any]],
    *,
    frame_speaker_field: str,
    frame_analysis_field: str,
    name_card_field: str,
    frame_time_field: str,
    item_start_field: str,
    item_end_field: str,
    on_screen_speakers_field: str,
    write_name_field: str,
    honorifics: frozenset[str] | set[str],
    known_names: set[str] | None = None,
    participant_ids: set[str] | None = None,
    join: dict[str, Any] | None = None,
    report: dict[str, Any] | None = None,
    split: dict[str, Any] | None = None,
) -> int:
    """Attach each unmatched card to the item(s) whose span contains its frames.

    1.5.0 additions, each off unless its argument is given:

    * ``participant_ids``: a record on the speaker id of any participant in the asset
      is not placed. One speaker id is one person per asset, so such a card is
      either the participant's own card that did not bind or a caption shown during
      their turn; placing it would say a second person speaks with that voice. It is
      counted in ``report["unmatched_not_placed"]`` and stays in
      ``on_screen_unmatched``.
    * ``join``: a record that would be placed in an item whose kind is in
      ``join["kinds"]`` becomes a participant of that item instead, when the item's own
      frames name one clear person on that id (read on at least two frames), the id has
      a cue in the item (when cues were given), and that person is not a known name on
      another id. Counted in ``report["clip_speakers_joined"]``.
    * ``split`` (1.7.0): where the item's own card frames on the id name two or
      more people (:func:`_card_persons`), each person is placed with its own first card
      time, instead of the record's one name at the id's first card time. ``split``
      holds ``readings`` (:func:`timed_readings`), ``cue_rows`` (:func:`cue_rows` or
      ``None``), ``frames`` (per speaker id, ``(time, analysis)`` of each card frame),
      ``role_field`` and ``org_field``. Counted in ``report["card_persons_placed"]``.
    * With 1.5.0 :class:`TitleRules`, a placed entry's name loses its titles and keeps
      them as ``name_title``.

    Written in place; returns the number of entries added.

    **Why per-item and not one flat list.** ``collect-entities`` resolves a spec's
    ``itemsPath`` against an ITEM (``_walk(item, spec["itemsPath"])``) and has no
    concept of a root-level collection, so a top-level ``on_screen_unmatched`` is
    unreachable to it no matter how it is configured. Placing the entry in the item is
    what makes the person collectable at all.

    Copying the whole unmatched list onto every item would also have made it
    reachable, and is rejected: it would assert that a Secretary of State speaks in
    every segment of the programme. ``collect-entities`` happens to deduplicate per
    entity so the ENTITY count would come out right, but anything reading the analysis
    per item — ``materialize-entity-graph`` does exactly that — would read a falsehood.

    **Which frames locate the speaker.** Only frames that actually carried a name card
    (``nameCard == true``). Every frame of a speaker sits inside one of their turns, so
    any of them would place the person SOMEWHERE they speak; the card frames place them
    where the broadcaster captioned them, which is the narrower claim and the one the
    evidence supports.

    **A speaker captioned in two places yields two entries**, one per item — the
    Speaker of the House played in two separate clips is two appearances, not one, and
    collapsing them would discard where the second was.

    **``known_names`` keeps an already-known person out.** An unmatched record can be a
    MIS-ATTRIBUTION rather than a new person: a card belonging to somebody else was on
    screen during this speaker's turn, the merge correctly refused to bind it, and the
    card is left over under a speaker handle that is not whose it is. Measured on the
    real broadcast: a guest's caption appeared during the co-anchor's turn, so she
    surfaced as "unmatched" under HIS handle although she is a participant of two
    interviews in her own right. Emitting that would invent a second on-screen speaker
    for someone the graph already has. ``collect-entities``' ``excludeMatching`` would
    also drop it downstream, and the spec declares it; but a node should not write a
    claim it knows to be wrong and rely on a later filter, because anything else
    reading the analysis per item would believe it.
    """
    if not unmatched:
        return 0
    known = known_names or set()

    # Card frames per speaker, in time order. Times that do not parse are dropped
    # rather than defaulted to 0.0, which would file the person in the first item.
    times: dict[str, list[float]] = {}
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        analysis = _walk(frame, frame_analysis_field)
        if not isinstance(analysis, dict) or not bool(analysis.get(name_card_field)):
            continue
        speaker = _clean(frame.get(frame_speaker_field))
        at = _seconds(frame.get(frame_time_field))
        if not speaker or at is None:
            continue
        times.setdefault(speaker, []).append(at)

    spans: list[tuple[float, float, dict[str, Any]]] = []
    for item in segments:
        if not isinstance(item, dict):
            continue
        a = _seconds(item.get(item_start_field))
        b = _seconds(item.get(item_end_field))
        if a is None or b is None:
            continue
        spans.append((a, b, item))

    added = 0
    report = report if report is not None else {}
    report.setdefault("unmatched_not_placed", 0)
    report.setdefault("clip_speakers_joined", 0)
    report.setdefault("titles_stripped", 0)
    joined: set[tuple[int, str]] = set()
    if split is not None:
        report.setdefault("card_persons_placed", 0)
    split_checked: set[tuple[int, str]] = set()
    split_placed: set[tuple[int, str]] = set()
    for record in unmatched:
        speaker = _clean(record.get("speaker_id"))
        printed = _clean(record.get("name"))
        if not speaker or not printed:
            continue
        if participant_ids is not None and speaker in participant_ids:
            report["unmatched_not_placed"] += 1
            continue
        # Title-cased and de-honorificked, so this matches the spelling the transcript
        # already carries for the same person. The verbatim caption is kept below.
        title, display = _title_and_name(_display_case(printed), honorifics)
        if not display:
            continue
        if display.casefold() in known or printed.casefold() in known:
            continue
        for at in sorted(times.get(speaker, [])):
            for a, b, item in spans:
                if not (a <= at <= b):
                    continue
                if join is not None:
                    if (id(item), speaker) in joined:
                        break
                    if _join_as_participant(item, a, b, speaker, join, honorifics):
                        joined.add((id(item), speaker))
                        report["clip_speakers_joined"] += 1
                        break
                if (id(item), speaker) in split_placed:
                    break
                bucket = item.setdefault(on_screen_speakers_field, [])
                if not isinstance(bucket, list):
                    break
                if split is not None and (id(item), speaker) not in split_checked:
                    split_checked.add((id(item), speaker))
                    persons = _card_persons(split, speaker, a, b, honorifics)
                    if persons is not None:
                        split_placed.add((id(item), speaker))
                        for person in persons:
                            p_title, p_display = _title_and_name(
                                _display_case(person["card"]), honorifics
                            )
                            if not p_display or p_display.casefold() in known:
                                continue
                            p_entry = {
                                "speaker_id": speaker,
                                "name": p_display,
                                write_name_field: person["card"],
                                "role": person["role"],
                                "organization": person["organization"],
                                "frame_count": person["frame_count"],
                                frame_time_field: person["time"],
                            }
                            if p_title:
                                p_entry["name_title"] = p_title
                                report["titles_stripped"] += 1
                            bucket.append(p_entry)
                            added += 1
                            report["card_persons_placed"] += 1
                        break
                existing = next(
                    (e for e in bucket if isinstance(e, dict) and e.get("speaker_id") == speaker),
                    None,
                )
                if existing is not None:
                    # Same person, same item, another captioned frame: count it and
                    # keep the FIRST time, which is when they came on screen.
                    existing["frame_count"] = int(existing.get("frame_count") or 0) + 1
                    break
                entry = {
                    "speaker_id": speaker,
                    "name": display,
                    write_name_field: printed,
                    "role": _clean(record.get("role")),
                    "organization": _clean(record.get("organization")),
                    "frame_count": 1,
                    # The frame's own value, copied.
                    frame_time_field: at,
                }
                if title:
                    entry["name_title"] = title
                    report["titles_stripped"] += 1
                bucket.append(entry)
                added += 1
                break
    return added


#: How far from a person's card frames the id's own cue may start.
_CARD_PERSON_CUE_SECONDS = 5.0


def _card_persons(
    split: dict[str, Any],
    speaker: str,
    start: float,
    end: float,
    honorifics: frozenset[str] | set[str],
) -> list[dict[str, Any]] | None:
    """The people one speaker id's card frames name inside ``[start, end]``, or ``None``.

    Given only when diarization evidently put two speakers on one id: the frames name
    two or more people (grouped under the token rule), each read on at least two
    frames, their frame time ranges do not interleave, and the id has a cue starting
    within 5 s of each person's range. Otherwise ``None`` and placement is unchanged.
    Each person: ``card`` (the reading read most often, first on a tie), ``time`` (the
    first card frame), ``frame_count``, and ``role``/``organization`` of its first frame.
    """
    rows = split.get("cue_rows")
    if rows is None:
        return None
    groups: list[dict[str, Any]] = []
    for at, reading in sorted(split["readings"].get(speaker, [])):
        if not (start <= at <= end):
            continue
        person = _strip_honorific(reading, honorifics)
        for group in groups:
            if _one_person(group["person"], person):
                group["times"].append(at)
                group["members"][reading] = group["members"].get(reading, 0) + 1
                break
        else:
            groups.append({"person": person, "times": [at], "members": {reading: 1}})
    if len(groups) < 2 or any(len(g["times"]) < 2 for g in groups):
        return None
    groups.sort(key=lambda g: g["times"][0])
    for left, right in zip(groups, groups[1:], strict=False):
        if left["times"][-1] >= right["times"][0]:
            return None
    for g in groups:
        lo = g["times"][0] - _CARD_PERSON_CUE_SECONDS
        hi = g["times"][-1] + _CARD_PERSON_CUE_SECONDS
        if not any(sid == speaker and lo <= at <= hi for at, sid in rows):
            return None
    analyses = dict(split["frames"].get(speaker, []))
    out = []
    for g in groups:
        first = analyses.get(g["times"][0]) or {}
        out.append(
            {
                "card": max(g["members"].items(), key=lambda kv: kv[1])[0],
                "time": g["times"][0],
                "frame_count": len(g["times"]),
                "role": _clean(first.get(split["role_field"])),
                "organization": _clean(first.get(split["org_field"])),
            }
        )
    return out


def _join_as_participant(
    item: dict[str, Any],
    start: float,
    end: float,
    speaker: str,
    join: dict[str, Any],
    honorifics: frozenset[str] | set[str],
) -> bool:
    """Make a captioned clip voice a participant of the interview it speaks in.

    Returns whether the participant was written. ``join`` holds ``kinds`` (case-folded
    item kinds), ``kind_field``, ``readings`` (per speaker id, the timed card readings),
    ``cue_speakers`` (``None`` without cues, else a callable giving the speaker ids with
    a cue in ``[start, end]``), ``names_on`` (per speaker id, the participant names),
    ``participants_path``, ``speaker_field``, ``name_field``, ``write_name_field`` and
    ``mentions_field``.
    """
    if _clean(_walk(item, join["kind_field"])).casefold() not in join["kinds"]:
        return False
    if (id(item), speaker) in join.get("clip_voices", ()):
        # 1.12.2: withdrawn from this item as a clip voice; its card does not re-add it.
        return False
    person = _item_person(join["readings"].get(speaker, []), start, end, honorifics)
    if person is None:
        return False
    cue_speakers = join.get("cue_speakers")
    if cue_speakers is not None and speaker not in cue_speakers(start, end):
        return False
    title, name = _title_and_name(_display_case(person["card"]), honorifics)
    if not name:
        return False
    for other, names in join["names_on"].items():
        if other == speaker:
            continue
        if any(n.casefold() == name.casefold() or _one_person(n, name) for n in names):
            return False
    participants = _walk(item, join["participants_path"])
    if participants is None:
        participants = []
        item[join["participants_path"]] = participants
    if not isinstance(participants, list):
        return False
    entry: dict[str, Any] = {
        join["speaker_field"]: speaker,
        join["name_field"]: name,
        join["write_name_field"]: person["card"],
        "name_source": "lower_third",
        "name_on_screen_origin": "own_turn",
        "name_on_screen_verified": False,
        "name_origin": "on_screen_card",
    }
    if title:
        entry["name_title"] = title
    participants.append(entry)
    join["names_on"].setdefault(speaker, set()).add(name)
    mentions = item.get(join["mentions_field"])
    if isinstance(mentions, list):
        item[join["mentions_field"]] = [
            m
            for m in mentions
            if not (isinstance(m, dict) and _one_person(_clean(m.get("name")), name))
        ]
    return True


def _item_person(
    readings: list[tuple[float, str]],
    start: float,
    end: float,
    honorifics: frozenset[str] | set[str],
) -> dict[str, Any] | None:
    """The one person an item's own frames name on a speaker id, read on >= 2 frames."""
    counts = Counter(person for at, person in readings if start <= at <= end)
    top = _clear_person(_group_people(list(counts.items()), honorifics))
    if top is None or top["count"] < 2:
        return None
    return top


def aggregate_names(
    frames: list[dict[str, Any]],
    *,
    speaker_field: str,
    analysis_field: str,
    name_card_field: str,
    name_field: str,
    role_field: str,
    org_field: str,
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
) -> dict[str, dict[str, Any]]:
    """Collapse per-frame readings into one on-screen record per speaker.

    Only ``nameCard == true`` frames with a printed name count. Returns
    ``{speaker_id: {name, role, organization, frame_count}}``. The chosen name is
    the most frequently read (ties → longer string); role/organisation are taken
    from the first frame that carried the winning name.

    A printed name naming several people (1.3.0) counts as one reading of EACH of
    them, with no role and no organisation: nothing on the card says whose they are.
    """
    by_speaker: dict[str, list[dict[str, Any]]] = {}
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        speaker = _clean(_walk(frame, speaker_field))
        if not speaker:
            continue
        analysis = _walk(frame, analysis_field)
        if not isinstance(analysis, dict):
            continue
        if not bool(analysis.get(name_card_field)):
            continue
        name = _clean(analysis.get(name_field))
        if not name:
            continue
        people = _split_people(name, honorifics)
        joint = len(people) > 1
        for person in people:
            by_speaker.setdefault(speaker, []).append(
                {
                    "name": person,
                    "role": "" if joint else _clean(analysis.get(role_field)),
                    "organization": "" if joint else _clean(analysis.get(org_field)),
                }
            )

    out: dict[str, dict[str, Any]] = {}
    for speaker, readings in by_speaker.items():
        counts = Counter(r["name"] for r in readings)
        role_by_name: dict[str, str] = {}
        org_by_name: dict[str, str] = {}
        for r in readings:
            if r["role"] and not role_by_name.get(r["name"]):
                role_by_name[r["name"]] = r["role"]
            if r["organization"] and not org_by_name.get(r["name"]):
                org_by_name[r["name"]] = r["organization"]

        # Every distinct card name read for this speaker, most-frequent first.
        # The FINAL choice is deferred to merge_into_analysis, which can weigh a
        # candidate against the speaker's spoken name; here we only rank by count.
        candidates = [
            {
                "name": nm,
                "count": c,
                "role": role_by_name.get(nm, ""),
                "organization": org_by_name.get(nm, ""),
            }
            for nm, c in counts.most_common()
        ]
        # Default winner, used only when there is no spoken name to compare
        # against: most frequent, ties broken by the longer name.
        best_name = max(counts.items(), key=lambda kv: (kv[1], len(kv[0])))[0]
        out[speaker] = {
            "name": best_name,
            "role": role_by_name.get(best_name, ""),
            "organization": org_by_name.get(best_name, ""),
            "frame_count": counts[best_name],
            "candidates": candidates,
        }
    return out


def cross_turn_pool(
    frames: list[dict[str, Any]],
    *,
    analysis_field: str,
    name_card_field: str,
    name_field: str,
    role_field: str,
    org_field: str,
    verbatim_field: str,
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
) -> list[dict[str, Any]]:
    """Every name-shaped string read on a card ANYWHERE in the asset.

    The per-speaker aggregation above can only see cards read during a speaker's OWN
    turns, and that is not where a co-anchor's name appears. A two-anchor card names
    both people while only one of them is talking: on a real broadcast the card was on
    screen for two frames of the first anchor's turn and gone by the time the second
    spoke, so the second anchor has no card of his own and keeps whatever the ASR made
    of his surname — "Tom Bertram" for TOM BERTRAND, with nothing to correct it.

    So this pool is deliberately WIDE and the caller's similarity test is the filter,
    not this function. Two sources:

    * every card's printed ``name`` — the second anchor's name is not here, because the
      reader has one ``name`` slot per frame and fills it with the first name it reads;
    * every line of ``verbatimText`` on a name-card frame — which IS where the second
      name survives (``["HAILEY REINZ", "TOM BERTRAND", "Northwind", "Lantern
      at Six"]``).

    **Why admitting raw verbatim lines is safe.** Most of them are not names at all —
    channel branding, a headline banner, a strap. They are only ever accepted by
    :func:`merge_into_analysis` when they clear a similarity threshold against the name
    the TRANSCRIPT already gives that speaker, so a line becomes a name only by
    resembling one the transcript independently supports. "Northwind" cannot become a
    person's name unless a person is called Northwind. Nothing is invented: this can
    only ever RE-SPELL a name the transcript already carried.

    Role and organisation ride along only for a card's own ``name``. A verbatim line has
    no structure, so pairing it with the role read off the same card would attach one
    anchor's title to the other.

    A joint name, printed or verbatim, enters the pool as its people (1.3.0), so the
    pool can never hand a speaker two people's names at once.
    """
    pool: list[dict[str, Any]] = []
    seen: set[str] = set()
    for frame in frames:
        if not isinstance(frame, dict):
            continue
        analysis = _walk(frame, analysis_field)
        if not isinstance(analysis, dict):
            continue
        if not bool(analysis.get(name_card_field)):
            continue
        printed_people = _split_people(analysis.get(name_field), honorifics)
        joint = len(printed_people) > 1
        for printed in printed_people:
            if printed.casefold() in seen:
                continue
            seen.add(printed.casefold())
            pool.append(
                {
                    "name": printed,
                    "count": 1,
                    "role": "" if joint else _clean(analysis.get(role_field)),
                    "organization": "" if joint else _clean(analysis.get(org_field)),
                }
            )
        for line in _as_list(analysis.get(verbatim_field)):
            for text in _split_people(line, honorifics):
                if not text or text.casefold() in seen:
                    continue
                seen.add(text.casefold())
                pool.append({"name": text, "count": 1, "role": "", "organization": ""})
    return pool


def _record_candidates(record: dict[str, Any] | None) -> list[dict[str, Any]]:
    """A speaker's ranked card candidates, as 1.2.0 read them."""
    if not record:
        return []
    return record.get("candidates") or [
        {
            "name": record["name"],
            "count": record.get("frame_count", 1),
            "role": record.get("role", ""),
            "organization": record.get("organization", ""),
        }
    ]


def _best_by_similarity(
    candidates: list[dict[str, Any]], target: str
) -> tuple[dict[str, Any] | None, float]:
    """The candidate most similar to ``target`` (ties: more frequent, then longer)."""
    if not candidates or not target:
        return None, 0.0
    best = max(
        candidates,
        key=lambda c: (_similarity(c["name"], target), c.get("count", 0), len(c["name"])),
    )
    return best, _similarity(best["name"], target)


def _pool_entry(card: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": card["name"],
        "count": 0,
        "role": card.get("role", ""),
        "organization": card.get("organization", ""),
    }


def _bind_card(
    participant: dict[str, Any],
    chosen: dict[str, Any],
    *,
    write_name_field: str,
    origin: str,
    verified: bool,
) -> None:
    """Write the on-screen fields of a bound card onto a participant.

    ``write_name_field`` keeps the card as the broadcaster printed it (the provenance
    reading collect-entities carries as an alias); the display-case form is what a
    promotion or a fill writes to ``name`` (:func:`display_name`).
    """
    participant[write_name_field] = chosen["name"]
    if chosen.get("role"):
        participant["on_screen_role"] = chosen["role"]
    if chosen.get("organization"):
        participant["on_screen_organization"] = chosen["organization"]
    participant["name_on_screen_verified"] = verified
    # PROVENANCE, always written when a card was bound. A card read on this speaker's
    # own frames and one lifted from a co-anchor's card are different strengths of
    # evidence, and a reader auditing a name needs to tell them apart.
    participant["name_on_screen_origin"] = origin


def resolve_handle_names(
    names_by_speaker: dict[str, list[str]],
) -> dict[str, dict[str, Any]]:
    """The one name each speaker id carries across the asset, where there is one.

    Read from the names participants carry AFTER the named pass, so a card promotion
    has already made them canonical: "Tom Bertram" in one item and "Tom Bertrand" in
    another, both bound to the card TOM BERTRAND, converge instead of reading as two
    people.

    ``resolved`` when every pair is the same person under the token rule; the name
    with the most tokens wins, then the most frequent, then the first seen.
    ``ambiguous`` when two of them are different people: nothing is propagated, because
    one of them is wrong and this node cannot tell which.
    """
    out: dict[str, dict[str, Any]] = {}
    for speaker, names in names_by_speaker.items():
        if not names:
            continue
        distinct: list[str] = []
        for name in names:
            if name.casefold() not in {d.casefold() for d in distinct}:
                distinct.append(name)
        clash = any(
            not _same_person(a, b) for i, a in enumerate(distinct) for b in distinct[i + 1 :]
        )
        if clash:
            out[speaker] = {
                "status": "ambiguous",
                "names": sorted(distinct, key=str.casefold),
            }
            continue
        freq = Counter(n.casefold() for n in names)
        best = max(
            enumerate(distinct),
            key=lambda pair: (len(_name_tokens(pair[1])), freq[pair[1].casefold()], -pair[0]),
        )[1]
        out[speaker] = {
            "status": "resolved",
            "name": best,
            "filled": 0,
            "contradicted_items": [],
        }
    return out


def _plain_words(text: Any) -> str:
    """Case-folded words with punctuation dropped, single-spaced: "J.D. Vance" is "jd vance"."""
    folded = re.sub(r"[^\w\s]", "", str(text or "").casefold())
    return " ".join(folded.split())


def withdraw_unattested_names(
    segments: list[Any],
    cue_texts: list[str],
    card_names: list[str],
    *,
    participants_path: str,
    speaker_field: str,
    name_field: str,
    name_as_spoken_field: str,
    threshold: float,
) -> list[dict[str, Any]]:
    """Clear each participant name nothing in the programme says, in place (1.12.1).

    A name is attested when the analysis copied what was said (``name_as_spoken``), when
    the name itself is spoken in a cue, or when a card read anywhere in the programme
    resembles it (at least ``threshold``, or the same person under the token rule). The
    analysis once labelled an anchor's voice "Harris debate clip" with no spoken form,
    no cue and no card; kept, it made the anchor's speaker id ambiguous and was minted
    as a Person. A cleared participant is nameless, so the presenter, handle and card
    passes name it as they name any other unnamed voice. Returns ``{item, speaker_id,
    name}`` per name cleared.
    """
    spoken = " " + " ".join(_plain_words(t) for t in cue_texts) + " "
    withdrawn: list[dict[str, Any]] = []
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            continue
        for participant in _as_list(_walk(segment, participants_path or None)):
            if not isinstance(participant, dict):
                continue
            name = _clean(participant.get(name_field))
            if not name or _clean(participant.get(name_as_spoken_field)):
                continue
            plain = _plain_words(name)
            if plain and f" {plain} " in spoken:
                continue
            if any(
                _similarity(name, card) >= threshold or _one_person(name, card)
                for card in card_names
            ):
                continue
            participant[name_field] = None
            withdrawn.append(
                {
                    "item": index,
                    "speaker_id": _clean(participant.get(speaker_field)),
                    "name": name,
                }
            )
    return withdrawn


def _few_speakers(
    candidates: list[dict[str, Any]],
    card_speakers: dict[str, set[str]],
    max_card_speakers: int,
) -> list[dict[str, Any]]:
    """The candidates read during the turns of at most ``max_card_speakers`` speakers.

    With nothing to test it against, a card on screen across several voices (a
    programme listing, a show's own graphic) names none of them. 0 keeps every card.
    """
    if max_card_speakers <= 0:
        return list(candidates)
    return [
        c
        for c in candidates
        if len(card_speakers.get(_clean(c["name"]).casefold(), ())) <= max_card_speakers
    ]


def _card_owned_elsewhere(
    candidate: dict[str, Any],
    speaker: str,
    *,
    owners: dict[str, set[str]],
    speaker_names: dict[str, dict[str, Any]],
    threshold: float,
) -> bool:
    """Whether another speaker of the asset owns this card (``exclusiveCardNames``).

    Another speaker owns it when a name they are known by resembles the card (at least
    ``threshold``, the promotion bar), or when their own turns showed this exact card at
    least as often as this speaker's did. On a live channel an anchor's turn showed a
    guest's card once while the guest's own turns showed it ten times; without this the
    anchor took the guest's name and the two voices became one person.
    """
    name = _clean(candidate.get("name"))
    if not name:
        return False
    plain = display_name(name)
    for other, names in owners.items():
        if other != speaker and any(_similarity(plain, held) >= threshold for held in names):
            return True
    folded = name.casefold()
    count = int(candidate.get("count") or 0)
    for other, record in speaker_names.items():
        if other == speaker:
            continue
        for cand in _record_candidates(record):
            if (
                _clean(cand.get("name")).casefold() == folded
                and int(cand.get("count") or 0) >= count
            ):
                return True
    return False


#: How strong a participant's name evidence is, for :func:`one_participant_per_speaker`:
#: a card read on the speaker's own turn, then any bound card, then a spoken name.
def _name_strength(participant: dict[str, Any], name_field: str) -> int:
    if not _clean(participant.get(name_field)):
        return 0
    if (
        participant.get("name_on_screen_verified")
        and participant.get("name_on_screen_origin") == "own_turn"
    ):
        return 3
    if participant.get("name_on_screen_verified"):
        return 2
    if (
        participant.get("name_on_screen_origin") == "own_turn"
        and participant.get("name_source") == "lower_third"
    ):
        # Named from a card read on its own turns, by count: still the voice's own
        # caption, which outranks a name the extraction attributed to it.
        return 2
    return 1


def one_participant_per_speaker(
    analysis: dict[str, Any],
    *,
    segments_path: str,
    participants_path: str,
    speaker_field: str,
    name_field: str,
    name_as_spoken_field: str,
    mentioned_path: str,
) -> int:
    """Keep one participant per speaker in each item; return how many were moved.

    One diarized voice is one person. The extraction model sometimes lists the same
    speaker twice in one interview, once unnamed and once under a name from the
    transcript; once the unnamed entry takes its card the voice names two people, and
    both are linked as that speaker. The entry with the strongest name evidence stays (a
    card on the speaker's own turn, then any card, then a spoken name, then the first
    listed). Every other named entry is moved to the item's ``mentioned_people``, unless
    that list already names them: they were spoken of, which is all the transcript shows.
    """
    moved = 0
    for segment in _as_list(_walk(analysis, segments_path or None)):
        if not isinstance(segment, dict):
            continue
        participants = segment.get(participants_path)
        if not isinstance(participants, list):
            continue
        best: dict[str, int] = {}
        for idx, participant in enumerate(participants):
            if not isinstance(participant, dict):
                continue
            speaker = _clean(participant.get(speaker_field))
            if not speaker:
                continue
            if speaker not in best or _name_strength(participant, name_field) > _name_strength(
                participants[best[speaker]], name_field
            ):
                best[speaker] = idx
        keep: list[Any] = []
        dropped: list[dict[str, Any]] = []
        for idx, participant in enumerate(participants):
            speaker = (
                _clean(participant.get(speaker_field)) if isinstance(participant, dict) else ""
            )
            if not speaker or best.get(speaker) == idx:
                keep.append(participant)
            else:
                dropped.append(participant)
        if not dropped:
            continue
        segment[participants_path] = keep
        mentioned = segment.get(mentioned_path)
        if not isinstance(mentioned, list):
            mentioned = []
        known = {
            _clean(m.get(name_field)).casefold()
            for m in mentioned
            if isinstance(m, dict) and _clean(m.get(name_field))
        }
        known |= {
            _clean(p.get(name_field)).casefold()
            for p in keep
            if isinstance(p, dict) and _clean(p.get(name_field))
        }
        for participant in dropped:
            moved += 1
            name = _clean(participant.get(name_field))
            if not name or name.casefold() in known:
                continue
            known.add(name.casefold())
            entry: dict[str, Any] = {name_field: name}
            for key in (name_as_spoken_field, "name_spelling_corrected"):
                if participant.get(key) not in (None, ""):
                    entry[key] = participant[key]
            mentioned.append(entry)
        segment[mentioned_path] = mentioned
    return moved


def _reading_key(frame: dict[str, Any], time_field: str, speaker_field: str) -> tuple[Any, Any]:
    time = _seconds(frame.get(time_field))
    return (None if time is None else round(time, 3), frame.get(speaker_field))


def join_readings(
    prior: list[Any],
    frames: list[Any],
    *,
    time_field: str,
    speaker_field: str,
    speaker_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Prior readings plus this run's frames, re-mapped, one reading per frame and speaker.

    A live hour's incremental run reads only the frames of the stretch it analyses, while
    a speaker's card may have been read minutes earlier: ``priorReadings`` are joined
    with the new frames so the binding rules run over the hour so far. ``speakerMap``
    re-maps a window's local speaker label to the hour speaker it was merged into. A
    frame read again (same time, same speaker after the re-map) keeps this run's
    reading. Order: prior readings first, then new ones.
    """
    mapping = {str(k): str(v) for k, v in (speaker_map or {}).items() if k and v}
    joined: dict[tuple[Any, Any], dict[str, Any]] = {}
    for frame in [*prior, *frames]:
        if not isinstance(frame, dict):
            continue
        record = dict(frame)
        speaker = record.get(speaker_field)
        if isinstance(speaker, str) and speaker in mapping:
            record[speaker_field] = mapping[speaker]
        key = _reading_key(record, time_field, speaker_field)
        joined.pop(key, None)  # a re-read moves to the end with the new reading
        joined[key] = record
    return list(joined.values())


def _list_setting(value: Any, name: str) -> list[Any]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        if "{{" in value:
            raise ValueError(f"merge-onscreen-names: {name} {value[:80]!r} did not resolve")
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise ValueError(f"merge-onscreen-names: {name} is not a JSON list") from exc
    if not isinstance(value, list):
        raise ValueError(f"merge-onscreen-names: {name} must be a list")
    return value


def _map_setting(value: Any) -> dict[str, str]:
    if value is None or value == "":
        return {}
    if isinstance(value, str) and "{{" in value:
        raise ValueError(f"merge-onscreen-names: speakerMap {value[:80]!r} did not resolve")
    if not isinstance(value, dict):
        raise ValueError("merge-onscreen-names: speakerMap must map speaker ids to speaker ids")
    return {str(k): str(v) for k, v in value.items()}


#: The fields of a participant entry that describe who it names; a presenter-voice
#: entry drops them when it takes the presenter's name (1.12.4).
_PERSON_FIELDS = (
    "name_evidence_sentence_id",
    "name_evidence_start_time",
    "name_spelling_corrected",
    "name_source",
    "name_title",
    "name_origin",
    "role",
    "affiliation",
    "on_screen_role",
    "on_screen_organization",
    "name_on_screen_verified",
    "name_on_screen_origin",
)


def settle_presenter_voices(
    entries: list[tuple[int, dict[str, Any], dict[str, Any]]],
    presenters: dict[str, dict[str, Any]],
    handles: dict[str, dict[str, Any]],
    *,
    speaker_field: str,
    name_field: str,
    name_as_spoken_field: str,
    write_name_field: str,
    min_share: float,
) -> list[dict[str, Any]]:
    """Name a presenter's voice by the person most items name it, not the guest of one (1.12.4).

    In place; returns ``[{item, speaker_id, name, presenter}]``. A presenter (a speaker id
    that takes part in most interview items, :func:`identify_presenters`) whose handle is
    ``ambiguous`` and that no title card named is settled when one person names it in at
    least ``min_share`` of the items that name it, and every other person in fewer items.
    That person is the presenter: the handle resolves to them and lists the other items
    in ``contradicted_items``.

    In each of those other items the entry is diarization's merge of a guest into the
    presenter's voice, which the analysis named after the guest and so left the presenter
    out of the item. One voice is one person: the entry takes the presenter's name
    (``name_origin: presenter``), and the guest it named moves to ``mentioned_people``
    (``moved_from: participants``, ``reason: presenter_voice``) unless the same person is
    already there. On a news programme the anchor was named on her speaker id in seven
    interviews and, in the eighth, after the reporter she was talking to, whose answers
    diarization had put on the anchor's voice; the eighth interview's only participant
    became the reporter on the anchor's voice.

    A tie, a presenter a card named, or a handle that is already resolved is left alone.
    """
    moved: list[dict[str, Any]] = []
    for speaker in sorted(presenters):
        presenter = presenters[speaker]
        handle = handles.get(speaker)
        if presenter.get("name") or not handle or handle.get("status") != "ambiguous":
            continue
        groups: list[list[tuple[int, dict[str, Any], dict[str, Any], str]]] = []
        for index, segment, participant in entries:
            if _clean(participant.get(speaker_field)) != speaker:
                continue
            name = _clean(participant.get(name_field))
            if not name:
                continue
            row = (index, segment, participant, name)
            for group in groups:
                if _same_person(group[0][3], name):
                    group.append(row)
                    break
            else:
                groups.append([row])
        if len(groups) < 2:
            continue

        def items(group: list[tuple[int, dict[str, Any], dict[str, Any], str]]) -> set[int]:
            return {row[0] for row in group}

        groups.sort(key=lambda g: -len(items(g)))
        top, runner_up = groups[0], groups[1]
        named_items = set().union(*(items(g) for g in groups))
        if len(items(top)) == len(items(runner_up)) or len(items(top)) < math.ceil(
            min_share * len(named_items)
        ):
            continue
        spellings = Counter(row[3] for row in top)
        name = max((row[3] for row in top), key=lambda n: (spellings[n], len(_name_tokens(n))))
        presenter["name"] = name
        contradicted: set[int] = set()
        for group in groups[1:]:
            for index, segment, participant, other in group:
                contradicted.add(index)
                mentions = segment.get(_MENTIONS_FIELD)
                if not isinstance(mentions, list):
                    mentions = []
                    segment[_MENTIONS_FIELD] = mentions
                if not any(
                    isinstance(m, dict) and _one_person(_clean(m.get("name")), other)
                    for m in mentions
                ):
                    mentions.append(
                        {
                            "name": other,
                            "name_as_spoken": participant.get(name_as_spoken_field),
                            "name_evidence_start_time": participant.get("name_evidence_start_time"),
                            "name_spelling_corrected": participant.get("name_spelling_corrected"),
                            "role": participant.get("role"),
                            "affiliation": participant.get("affiliation"),
                            "moved_from": "participants",
                            "reason": "presenter_voice",
                        }
                    )
                for field in (*_PERSON_FIELDS, name_as_spoken_field, write_name_field):
                    participant.pop(field, None)
                participant[name_field] = name
                participant["name_origin"] = "presenter"
                moved.append(
                    {"item": index, "speaker_id": speaker, "name": other, "presenter": name}
                )
        handles[speaker] = {
            "status": "resolved",
            "name": name,
            "filled": 0,
            "contradicted_items": sorted(contradicted),
        }
    return moved


def merge_into_analysis(
    analysis: dict[str, Any],
    speaker_names: dict[str, dict[str, Any]],
    *,
    segments_path: str,
    participants_path: str,
    participant_speaker_field: str,
    write_name_field: str,
    name_field: str = "name",
    name_as_spoken_field: str = "name_as_spoken",
    select_threshold: float = 0.45,
    promote_threshold: float = 0.72,
    cross_turn_candidates: list[dict[str, Any]] | None = None,
    cross_turn_threshold: float = 0.72,
    presenters: dict[str, dict[str, Any]] | None = None,
    presenter_match_threshold: float = 0.6,
    propagate_speaker_names: bool = False,
    guard_nameless: bool = False,
    readings_by_speaker: dict[str, list[tuple[float, str]]] | None = None,
    item_start_field: str = "start_time",
    item_end_field: str = "end_time",
    honorifics: frozenset[str] | set[str] = _HONORIFICS,
    report: dict[str, Any] | None = None,
    phonetic: bool = False,
    confirm_names: bool = False,
    item_local_cards: bool = False,
    card_speakers: dict[str, set[str]] | None = None,
    max_card_speakers: int = 0,
    exclusive_cards: bool = False,
    owner_threshold: float = 0.72,
    one_per_speaker: bool = False,
    presenter_min_share: float | None = None,
) -> tuple[int, set[str]]:
    """Write on-screen names onto matching participants, in place.

    Returns ``(participants_enriched, matched_speaker_ids)``. For each matched
    speaker the on-screen name is added under ``write_name_field`` (plus role/org
    and a ``name_on_screen_verified`` flag). Beyond that, the join is guided by
    the speaker's SPOKEN (transcript) name, in three regimes:

    (1) SELECTION. When a turn shows more than one name card — the speaker's own
    plus, say, a cutaway to another correspondent — the most-frequent reading is
    not necessarily the speaker's. We pick the candidate most SIMILAR to the
    spoken name. If none clears ``select_threshold`` the cards on screen belong to
    someone else; we attach nothing and let the record fall through to
    ``on_screen_unmatched`` rather than bind the wrong person.

    (2) PROMOTION. When the chosen card is the SAME name spelled/cased better than
    the ASR transcript (similarity ≥ ``promote_threshold`` but not identical —
    card "RONALI VAREK" vs spoken "Rhanali Varek"), the broadcaster's spelling
    becomes the canonical ``name_field`` and the spoken rendering is preserved
    under ``name_as_spoken_field`` (which collect-entities carries as an alias, so
    cross-asset matching still hits on either spelling).

    (3) EMPTY NAME. A participant the analysis left nameless is filled, in this
    order (1.3.0): from presenter evidence when its speaker id is a presenter
    (``presenters``); from the speaker id's handle name (``propagate_speaker_names``);
    and only then from its own turn's cards — behind the guard when
    ``guard_nameless`` is true, or 1.2.0's first card when it is false. Filling an
    empty name is not overwriting one.

    Below ``promote_threshold`` the merge stays additive: the spoken name remains
    canonical and the card rides along as ``write_name_field`` (an alias
    downstream).

    Called with only the 1.2.0 arguments this is 1.2.0's merge: no presenters, no
    propagation, the unguarded nameless branch.

    1.5.0, each off unless asked for:

    * ``phonetic``: a card read on the speaker id's OWN turns that sounds like the
      spoken name (:func:`_sounds_alike`, floor ``select_threshold``) passes the
      presenter filter and is promoted, unless it names someone on another speaker id
      (the other-speaker guard). Such a binding is marked
      ``name_on_screen_match: phonetic``. Never applied to the cross-turn pool.
    * 1.5.0 :class:`TitleRules` in ``honorifics``: every name written from a card
      is title-free, with the title kept as ``name_title``.
    * ``confirm_names``: a verified card equal to the name after titles and case
      records ``name_source: lower_third`` without changing the name.
    * ``item_local_cards`` (D31a): a nameless slot binds its own item's clear card
      person before the asset-wide grouping.

    1.12.0, the nameless pass's card ownership (the live-source line's 1.3.0 and 1.5.0,
    on by default in the handler):

    * ``max_card_speakers``: only a card the turns of at most that many speakers showed
      (``card_speakers``) can name a nameless slot. A programme listing or a show's own
      graphic on screen across several voices names none of them.
    * ``exclusive_cards``: a card another speaker owns is skipped. Another speaker owns
      it when a name they are known by resembles it (at least ``owner_threshold``), or
      their own turns showed this exact card at least as often as this speaker's did.
      Without it an anchor's turn that showed a guest's card once took the guest's name,
      and the two voices became one person. ``counts["cards_withheld"]`` counts the
      nameless slots that were offered a card and took none because of it.
    * ``one_per_speaker``: a nameless slot whose speaker id already carries a name in the
      same item is the extraction model listing one voice twice. Its speaker handle is
      that same name, so filling it from the handle only copies the doubt; it keeps to
      its own turn's cards instead, and :func:`one_participant_per_speaker` then keeps
      the entry with the stronger evidence.
    """
    enriched = 0
    matched: set[str] = set()
    presenters = presenters or {}
    readings_by_speaker = readings_by_speaker or {}
    counts = {
        "presenter_fills": 0,
        "handle_fills": 0,
        "nameless_bound": 0,
        "nameless_refused": 0,
        "phonetic_matches": 0,
        "phonetic_refused": 0,
        "titles_stripped": 0,
        "names_confirmed": 0,
        "item_local_bound": 0,
        "cards_withheld": 0,
    }
    refused_pairs: set[tuple[str, str]] = set()
    phonetic_rows: dict[str, dict[str, Any]] = {}
    segments = _as_list(_walk(analysis, segments_path or None))
    entries: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for index, segment in enumerate(segments):
        if not isinstance(segment, dict):
            continue
        for participant in _as_list(_walk(segment, participants_path or None)):
            if isinstance(participant, dict):
                entries.append((index, segment, participant))

    analysis_names = {
        id(p): _clean(p.get(name_field)) for _i, _s, p in entries if _clean(p.get(name_field))
    }

    floor = select_threshold if phonetic else None

    def matches_other_presenter(card: str, speaker: str) -> bool:
        return any(
            _matches_presenter(
                card, pres, presenter_match_threshold, honorifics, phonetic_floor=floor
            )
            for sid, pres in presenters.items()
            if sid != speaker
        )

    # The analysis' own names per speaker id, and the cards read on each id's own
    # frames: the evidence the other-speaker guard checks a phonetic binding against.
    spoken_on: dict[str, set[str]] = {}
    for _i, _s, p in entries:
        name = analysis_names.get(id(p))
        if name:
            spoken_on.setdefault(_clean(p.get(participant_speaker_field)), set()).add(name)

    def guard_refuses(card: str, speaker: str) -> bool:
        """Whether a sound-alike card names someone on another speaker id."""
        person = _strip_honorific(_clean(card), honorifics)
        if not person:
            return True
        for other, names in spoken_on.items():
            if other == speaker:
                continue
            for name in names:
                plain = _strip_honorific(name, honorifics)
                if _one_person(person, plain) or _similarity(person, plain) >= promote_threshold:
                    return True
        for other, record in speaker_names.items():
            if other == speaker:
                continue
            for c in _record_candidates(record):
                if _one_person(person, _strip_honorific(c["name"], honorifics)):
                    return True
        return False

    def phonetic_ok(card: str, speaker: str) -> bool:
        if guard_refuses(card, speaker):
            if (speaker, card.casefold()) not in refused_pairs:
                refused_pairs.add((speaker, card.casefold()))
                counts["phonetic_refused"] += 1
            return False
        return True

    def note_phonetic(index: int, participant: dict[str, Any], spoken: str, card: str) -> None:
        participant["name_on_screen_match"] = "phonetic"
        counts["phonetic_matches"] += 1
        speaker = _clean(participant.get(participant_speaker_field))
        row = phonetic_rows.setdefault(
            speaker,
            {
                "speaker_id": speaker,
                "spoken": spoken,
                "card": card,
                "similarity": round(_similarity(card, spoken), 3),
                "items": [],
            },
        )
        if index not in row["items"]:
            row["items"].append(index)

    def write_card_name(participant: dict[str, Any], card: str) -> str:
        """Write a card's name, title-free, with its title kept as ``name_title``."""
        title, name = _title_and_name(_display_case(card), honorifics)
        participant[name_field] = name
        if title:
            participant["name_title"] = title
            counts["titles_stripped"] += 1
        return name

    # ---- pass 1: participants the analysis named (1.2.0's regimes) -------------
    for index, _segment, participant in entries:
        speaker = _clean(participant.get(participant_speaker_field))
        spoken = _clean(participant.get(name_field))
        if not spoken:
            continue
        candidates = _record_candidates(speaker_names.get(speaker))
        presenter = presenters.get(speaker)
        by_sound: set[str] = set()
        if presenter is not None:
            # A card read on a presenter's turn is theirs only if it names them: the
            # hand-over captions of the guests they introduce land on exactly these
            # frames.
            kept: list[dict[str, Any]] = []
            for c in candidates:
                if _matches_presenter(c["name"], presenter, presenter_match_threshold, honorifics):
                    kept.append(c)
                elif (
                    phonetic
                    and _matches_presenter(
                        c["name"],
                        presenter,
                        presenter_match_threshold,
                        honorifics,
                        phonetic_floor=floor,
                    )
                    and phonetic_ok(c["name"], speaker)
                ):
                    # Own-turn card, sounds like this presenter, names nobody else.
                    kept.append(c)
                    by_sound.add(c["name"])
            candidates = kept

        chosen: dict[str, Any] | None = None
        sim: float | None = None
        origin = "own_turn"
        if candidates:
            # (1) Prefer the card most similar to the spoken name, not the most
            # frequent — a co-anchor's card shown repeatedly mid-turn must not outvote
            # the speaker's own brief intro card.
            best_own, own_sim = _best_by_similarity(candidates, spoken)
            if best_own is not None and own_sim >= select_threshold:
                chosen, sim = best_own, own_sim
        elif presenter is not None and presenter.get("card"):
            # No card of their own on their turns: the title card they were paired
            # with is the presenter's own caption.
            title_sim = _similarity(presenter["card"], spoken)
            if title_sim >= select_threshold:
                chosen = {"name": presenter["card"], "count": 0, "role": "", "organization": ""}
                sim = title_sim
                origin = presenter.get("card_origin") or "own_turn"

        # CROSS-TURN FALLBACK — for a speaker whose OWN turn bound nothing. It fires
        # when the speaker has no card at all OR every card read during their turn was
        # rejected as somebody else's, and requires a spoken name by construction: the
        # pool is wide and the similarity test against the transcript is the ONLY thing
        # keeping a headline banner out. Its own, STRICTER threshold.
        if chosen is None and cross_turn_candidates:
            best, cross_sim = _best_by_similarity(cross_turn_candidates, spoken)
            if best is not None and cross_sim >= cross_turn_threshold:
                chosen, sim, origin = _pool_entry(best), cross_sim, "cross_turn"

        if chosen is None:
            continue

        card_name = chosen["name"]
        _bind_card(
            participant, chosen, write_name_field=write_name_field, origin=origin, verified=True
        )
        splitting = isinstance(honorifics, TitleRules) and honorifics.split
        card_title, card_plain = _title_and_name(_display_case(card_name), honorifics)
        spoken_title, spoken_plain = _title_and_name(spoken, honorifics)
        if not splitting:
            card_plain, spoken_plain = _display_case(card_name), spoken
        differs = card_plain.casefold() != spoken_plain.casefold()
        promote = sim is not None and sim >= promote_threshold
        needed_sound = chosen["name"] in by_sound
        if (
            phonetic
            and not promote
            and differs
            and origin == "own_turn"
            and _sounds_alike(card_name, spoken, select_threshold, honorifics)
            and (needed_sound or phonetic_ok(card_name, speaker))
        ):
            # Same sounds, different letters, on the speaker's own turn.
            promote = needed_sound = True
        if promote and differs:
            # (2) Same name, better spelling: promote the card to canonical and keep
            # the ASR rendering as an alias.
            participant[name_as_spoken_field] = spoken
            if splitting:
                write_card_name(participant, card_name)
            else:
                participant[name_field] = _display_case(card_name)
            participant["name_source"] = "lower_third"
            if needed_sound:
                note_phonetic(index, participant, spoken, card_name)
        elif splitting or confirm_names:
            # else: additive only — spoken name stays canonical, card is an alias.
            if confirm_names and not differs:
                # The card confirms the spelling: record it, never rename.
                participant["name_source"] = "lower_third"
                if card_title:
                    participant["name_title"] = card_title
                counts["names_confirmed"] += 1
            if splitting and spoken_title:
                # The analysis wrote a titled name and a card binds: title-free.
                participant[name_field] = spoken_plain
                if not _clean(participant.get(name_as_spoken_field)):
                    participant[name_as_spoken_field] = spoken
                participant.setdefault("name_title", spoken_title)
                counts["titles_stripped"] += 1
        enriched += 1
        matched.add(speaker)

    # ---- speaker handles: the one name each speaker id carries -----------------
    handles: dict[str, dict[str, Any]] = {}
    if propagate_speaker_names:
        names_by_speaker: dict[str, list[str]] = {}
        for _index, _segment, participant in entries:
            speaker = _clean(participant.get(participant_speaker_field))
            name = _clean(participant.get(name_field))
            if speaker and name:
                names_by_speaker.setdefault(speaker, []).append(name)
        handles = resolve_handle_names(names_by_speaker)
    presenter_voices: list[dict[str, Any]] = []
    if presenter_min_share is not None:
        counts["presenter_voices_settled"] = 0
    if handles and presenter_min_share is not None:
        # 1.12.4: before the presenter is named from the handle, so a settled voice
        # names the presenter like a consistent one does.
        presenter_voices = settle_presenter_voices(
            entries,
            presenters,
            handles,
            speaker_field=participant_speaker_field,
            name_field=name_field,
            name_as_spoken_field=name_as_spoken_field,
            write_name_field=write_name_field,
            min_share=presenter_min_share,
        )
        counts["presenter_voices_settled"] = len(presenter_voices)
    for speaker, presenter in presenters.items():
        if presenter.get("name"):
            continue
        handle = handles.get(speaker)
        if handle and handle["status"] == "resolved":
            # Not on the title card, but named consistently by the analysis.
            presenter["name"] = handle["name"]

    # A name the analysis gave on a presenter's speaker id that is somebody else is
    # KEPT — it is never overwritten — and reported, because one of the two is wrong.
    conflicts: list[dict[str, Any]] = []
    for index, _segment, participant in entries:
        speaker = _clean(participant.get(participant_speaker_field))
        presenter = presenters.get(speaker)
        if presenter is None or not presenter.get("name"):
            continue
        current = _clean(participant.get(name_field))
        written = analysis_names.get(id(participant), "")
        if not current:
            continue
        if any(
            n
            and (
                _similarity(n, presenter["name"]) >= select_threshold
                or _one_person(n, presenter["name"])
            )
            for n in (current, written)
        ):
            continue
        conflicts.append(
            {
                "speaker_id": speaker,
                "item_index": index,
                "name": current,
                "presenter": presenter["name"],
            }
        )

    def contradicted(segment: dict[str, Any], speaker: str, name: str) -> bool:
        """Whether this item's own frames show someone else on this id, by majority."""
        start = _seconds(segment.get(item_start_field))
        end = _seconds(segment.get(item_end_field))
        if start is None or end is None:
            return False
        readings = Counter(
            person for at, person in readings_by_speaker.get(speaker, []) if start <= at <= end
        )
        top = _clear_person(_group_people(list(readings.items()), honorifics))
        if top is None or top["count"] < 2:
            return False
        person = top["person"]
        return _similarity(person, name) < select_threshold and not _one_person(person, name)

    # ---- pass 2: nameless slots filled from presenter evidence and handles -----
    remaining: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for index, segment, participant in entries:
        speaker = _clean(participant.get(participant_speaker_field))
        if _clean(participant.get(name_field)):
            continue
        own = _record_candidates(speaker_names.get(speaker))
        presenter = presenters.get(speaker)
        if presenter is not None and presenter.get("name"):
            name = presenter["name"]
            chosen = None
            origin = "own_turn"
            mine = [
                c
                for c in own
                if _matches_presenter(c["name"], presenter, presenter_match_threshold, honorifics)
                or (
                    phonetic
                    and _matches_presenter(
                        c["name"],
                        presenter,
                        presenter_match_threshold,
                        honorifics,
                        phonetic_floor=floor,
                    )
                    and phonetic_ok(c["name"], speaker)
                )
            ]
            if mine:
                chosen, _s = _best_by_similarity(mine, name)
            elif presenter.get("card"):
                chosen = {"name": presenter["card"], "count": 0, "role": "", "organization": ""}
                origin = presenter.get("card_origin") or "own_turn"
            elif cross_turn_candidates:
                best, cross_sim = _best_by_similarity(cross_turn_candidates, name)
                if best is not None and cross_sim >= cross_turn_threshold:
                    chosen, origin = _pool_entry(best), "cross_turn"
            participant[name_field] = name
            participant["name_origin"] = "presenter"
            if presenter.get("card"):
                # The presenter's spelling is the title card's.
                participant["name_source"] = "lower_third"
                if presenter.get("title"):
                    participant["name_title"] = presenter["title"]
            if chosen is not None:
                _bind_card(
                    participant,
                    chosen,
                    write_name_field=write_name_field,
                    origin=origin,
                    verified=True,
                )
                enriched += 1
                matched.add(speaker)
            counts["presenter_fills"] += 1
            continue

        handle = handles.get(speaker)
        if (
            one_per_speaker
            and handle is not None
            and any(
                p is not participant
                and isinstance(p, dict)
                and _clean(p.get(participant_speaker_field)) == speaker
                and _clean(p.get(name_field))
                for p in _as_list(_walk(segment, participants_path or None))
            )
        ):
            remaining.append((index, segment, participant))
            continue
        if handle is not None and handle["status"] == "resolved":
            name = handle["name"]
            if presenter is None and contradicted(segment, speaker, name):
                # This item's own captions name somebody else on this id by a clear
                # majority: the handle is not carried into it.
                handle["contradicted_items"].append(index)
                remaining.append((index, segment, participant))
                continue
            # A card that names another speaker id's presenter is theirs, never this
            # speaker's.
            own_ok = [c for c in own if not matches_other_presenter(c["name"], speaker)]
            chosen, sim = None, None
            origin = "own_turn"
            best_own, own_sim = _best_by_similarity(own_ok, name)
            if best_own is not None and own_sim >= select_threshold:
                chosen, sim = best_own, own_sim
            elif cross_turn_candidates:
                pool_ok = [
                    c
                    for c in cross_turn_candidates
                    if not matches_other_presenter(c["name"], speaker)
                ]
                best, cross_sim = _best_by_similarity(pool_ok, name)
                if best is not None and cross_sim >= cross_turn_threshold:
                    chosen, sim, origin = _pool_entry(best), cross_sim, "cross_turn"
            by_sound_fill = (
                phonetic
                and chosen is not None
                and sim is not None
                and sim < promote_threshold
                and origin == "own_turn"
                and _sounds_alike(chosen["name"], name, select_threshold, honorifics)
                and phonetic_ok(chosen["name"], speaker)
            )
            if (
                chosen is not None
                and sim is not None
                and (sim >= promote_threshold or by_sound_fill)
            ):
                write_card_name(participant, chosen["name"])
                participant["name_source"] = "lower_third"
                if by_sound_fill:
                    note_phonetic(index, participant, name, chosen["name"])
            else:
                participant[name_field] = name
            participant["name_origin"] = "speaker_handle"
            if chosen is not None:
                _bind_card(
                    participant,
                    chosen,
                    write_name_field=write_name_field,
                    origin=origin,
                    verified=True,
                )
                enriched += 1
                matched.add(speaker)
            handle["filled"] += 1
            counts["handle_fills"] += 1
            continue
        remaining.append((index, segment, participant))

    # ---- pass 3: what is still nameless takes its own turn's card --------------
    # Known names are read AFTER pass 2, so a presenter's or a handle's name is known
    # to every other speaker id.
    names_on: dict[str, set[str]] = {}
    for _index, _segment, participant in entries:
        speaker = _clean(participant.get(participant_speaker_field))
        name = _clean(participant.get(name_field))
        if name:
            names_on.setdefault(speaker, set()).add(name)
    for speaker, presenter in presenters.items():
        if presenter.get("name"):
            names_on.setdefault(speaker, set()).add(presenter["name"])

    for _index, segment, participant in remaining:
        speaker = _clean(participant.get(participant_speaker_field))
        candidates = _record_candidates(speaker_names.get(speaker))
        if guard_nameless and item_local_cards:
            # (D31a) The item's own card first: one id can carry two clip speakers
            # (Valdermoor in one item, Reeder in another), so the asset-wide majority can
            # name the wrong one here.
            start = _seconds(segment.get(item_start_field))
            end = _seconds(segment.get(item_end_field))
            local = (
                _item_person(readings_by_speaker.get(speaker, []), start, end, honorifics)
                if start is not None and end is not None
                else None
            )
            known = {n for sid, names in names_on.items() if sid != speaker for n in names}
            if local is not None and not any(
                local["person"].casefold() == k.casefold() or _one_person(local["person"], k)
                for k in known
            ):
                card = next(
                    (c for c in candidates if c["name"] == local["card"]),
                    {
                        "name": local["card"],
                        "count": local["count"],
                        "role": "",
                        "organization": "",
                    },
                )
                _bind_card(
                    participant,
                    card,
                    write_name_field=write_name_field,
                    origin="own_turn",
                    verified=False,
                )
                write_card_name(participant, card["name"])
                participant["name_source"] = "lower_third"
                names_on.setdefault(speaker, set()).add(participant[name_field])
                counts["item_local_bound"] += 1
                counts["nameless_bound"] += 1
                enriched += 1
                matched.add(speaker)
                continue

        if not candidates:
            continue

        def owned(card: dict[str, Any], speaker: str = speaker) -> bool:
            return exclusive_cards and _card_owned_elsewhere(
                card,
                speaker,
                owners=names_on,
                speaker_names=speaker_names,
                threshold=owner_threshold,
            )

        known = {n for sid, names in names_on.items() if sid != speaker for n in names}
        # 1.12.0: a card on screen across more voices than maxCardSpeakers names none of
        # them, and a card another speaker owns is not this voice's.
        free = [
            c
            for c in _few_speakers(candidates, card_speakers or {}, max_card_speakers)
            if not owned(c)
        ]
        if not free:
            # Every card here is another speaker's. Counted as 1.7.0's refusal when 1.7.0
            # would have refused it too (it names a person known on another id), else as
            # withheld by the ownership rule.
            person = _strip_honorific(_clean(candidates[0]["name"]), honorifics)
            refused = any(
                person.casefold() == k.casefold() or _one_person(person, k) for k in known
            )
            counts["nameless_refused" if refused else "cards_withheld"] += 1
            continue
        # An owned card is no evidence about this voice: the rest are grouped without it.
        candidates = free
        if not guard_nameless:
            # 1.2.0: the most-frequent card, untested.
            chosen = candidates[0]
            _bind_card(
                participant,
                chosen,
                write_name_field=write_name_field,
                origin="own_turn",
                verified=True,
            )
            participant[name_field] = chosen["name"]
            participant["name_source"] = "lower_third"
            enriched += 1
            matched.add(speaker)
            continue
        groups = _group_people(
            [(c["name"], int(c.get("count") or 1)) for c in candidates], honorifics
        )
        top = _clear_person(groups)
        known = {n for sid, names in names_on.items() if sid != speaker for n in names}
        if top is None or any(
            top["person"].casefold() == k.casefold() or _one_person(top["person"], k) for k in known
        ):
            counts["nameless_refused"] += 1
            continue
        card = next(c for c in candidates if c["name"] == top["card"])
        _bind_card(
            participant,
            card,
            write_name_field=write_name_field,
            origin="own_turn",
            # Chosen by count, never tested against a name: not verified.
            verified=False,
        )
        write_card_name(participant, card["name"])
        participant["name_source"] = "lower_third"
        names_on.setdefault(speaker, set()).add(participant[name_field])
        counts["nameless_bound"] += 1
        enriched += 1
        matched.add(speaker)

    if report is not None:
        report["speaker_handles"] = handles
        if presenter_min_share is not None:
            report["presenter_voices"] = presenter_voices
        report["conflicts"] = conflicts
        report["counts"] = counts
        report["phonetic_bindings"] = [phonetic_rows[s] for s in sorted(phonetic_rows)]
    return enriched, matched


# ---------------------------------------------------------------------------
# The card's organisation (1.4.0)
# ---------------------------------------------------------------------------

#: Letter-and-digit words of an organisation name. Punctuation between them ("AT&T",
#: "O'NEIL") is kept as printed when a display form is written.
_ORG_TOKEN = re.compile(r"[^\W_]+")

#: First words that make a card line a role or tenure line, never an organisation:
#: "IN THE HARGROVE ADMINISTRATION", "FORMER CIA DIRECTOR". An entry ending in "-" is a
#: prefix ("EX-CIA"). Only the first whitespace word is tested, so "AT&T" (``at&t``)
#: and "HARBOR INSTITUTE FOR PEACE" are not role lines. Overridable per pipeline
#: via ``roleLineLeadingWords``.
_ROLE_LINE_LEADING_WORDS = (
    "in",
    "at",
    "for",
    "from",
    "former",
    "formerly",
    "ex",
    "of",
    "as",
    "under",
    "during",
    "then",
    "previously",
    "ex-",
)

#: Office, role or tenure words: a card line holding one, as a whole word, is a role
#: line. Some real bodies hold one ("Food and Drug Administration") and are then not
#: used to fill an empty affiliation: a missing affiliation is what 1.3.0 already
#: wrote, while a role line filled as an organisation is a wrong entity. Overridable
#: per pipeline via ``roleLineWords``.
_ROLE_LINE_WORDS = (
    "administration",
    "campaign",
    "transition",
    "presidency",
    "cabinet",
    "tenure",
    "term",
    "era",
    "retired",
    "former",
    "president",
    "vice",
    "secretary",
    "ambassador",
    "adviser",
    "advisor",
    "senator",
    "congressman",
    "congresswoman",
    "representative",
    "governor",
    "mayor",
    "chairman",
    "chairwoman",
    "chair",
    "ceo",
    "cfo",
    "coo",
    "founder",
    "director",
    "spokesperson",
    "spokesman",
    "spokeswoman",
    "correspondent",
    "anchor",
    "reporter",
    "analyst",
    "contributor",
    "candidate",
)

#: Small words a filled, all-caps organisation keeps in lower case when not first.
_FILL_SMALL_WORDS = frozenset({"of", "for", "the", "and", "on", "in", "at", "de", "du", "la", "le"})

_VOWELS = frozenset("aeiouy")

#: Where the merge reads a bound card's organisation; written by the card binding.
_CARD_ORG_FIELD = "on_screen_organization"

_ROLE_LINE_STRIP = ".,:;()\"'"


def _org_text(value: Any) -> str | None:
    """A usable organisation string, or ``None``: non-strings and over-long text are
    treated as absent, never as an error."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text or len(text) > _MAX_NAME_CHARS:
        return None
    return text


def _org_tokens(text: str) -> list[str]:
    return [t.casefold() for t in _ORG_TOKEN.findall(text)]


def _same_org_spelling(spoken: str, card: str, threshold: float) -> str:
    """Why a card organisation is or is not the spoken one spelled differently.

    Returns ``promoted``, ``different`` or ``token_count``. The whole strings must be
    similar, then hold as many words, then every differing word pair must be similar:
    "Bramley Institution" / "Kenwood Institution" is 0.718 as a whole but its
    differing pair is 0.267, and "Northwind" / "NORTHWIND NEWS" adds a word.
    """
    if _similarity(spoken, card) < threshold:
        return "different"
    ours, theirs = _org_tokens(spoken), _org_tokens(card)
    if len(ours) != len(theirs) or not ours:
        return "token_count"
    for a, b in zip(ours, theirs, strict=True):
        if a != b and difflib.SequenceMatcher(None, a, b).ratio() < threshold:
            return "different"
    return "promoted"


def _promoted_case(spoken: str, card: str) -> str:
    """The card's spelling in display case, borrowing each word's casing from speech.

    A card that is not all caps is used as read. An all-caps word equal to its aligned
    spoken word after case folding takes the spoken casing ("IBM", "of", "Solutions");
    any other word is title-cased ("DOKK" -> "Dokk"). Punctuation is kept as printed.
    """
    if card != card.upper():
        return card
    spoken_words = _ORG_TOKEN.findall(spoken)
    position = iter(range(len(spoken_words)))

    def recase(match: re.Match[str]) -> str:
        word = match.group(0)
        index = next(position, None)
        if index is not None and spoken_words[index].casefold() == word.casefold():
            return spoken_words[index]
        return word.title()

    return _ORG_TOKEN.sub(recase, card)


def _fill_case(card: str) -> str:
    """A readable form of a card organisation filled with no spoken name to follow.

    Not all caps: used as read. All caps: each word title-cased, small words lower
    case when not first, and a word with no vowel kept as printed ("CNBC"). A
    vowel-bearing acronym ("NATO") becomes "Nato"; the web step may restore its case.
    """
    if card != card.upper():
        return card
    first = True

    def recase(match: re.Match[str]) -> str:
        nonlocal first
        word = match.group(0)
        folded = word.casefold()
        was_first, first = first, False
        if not was_first and folded in _FILL_SMALL_WORDS:
            return folded
        if not any(ch in _VOWELS for ch in folded):
            return word
        return word.title()

    return _ORG_TOKEN.sub(recase, card)


def is_role_line(text: str, leading_words: Any, role_words: Any) -> bool:
    """Whether a card line names a role or tenure rather than an organisation."""
    words = [w.strip(_ROLE_LINE_STRIP).casefold() for w in text.split()]
    words = [w for w in words if w]
    if not words:
        return False
    head = words[0]
    for lead in leading_words:
        if (lead.endswith("-") and head.startswith(lead)) or head == lead:
            return True
    return any(w in role_words for w in words)


#: US states, DC and Puerto Rico as a party/state card line writes them (1.7.0): the
#: full name, the USPS code and the AP abbreviation.
_US_STATE_NAMES = [
    "Alabama",
    "Alaska",
    "Arizona",
    "Arkansas",
    "California",
    "Colorado",
    "Connecticut",
    "Delaware",
    "Florida",
    "Georgia",
    "Hawaii",
    "Idaho",
    "Illinois",
    "Indiana",
    "Iowa",
    "Kansas",
    "Kentucky",
    "Louisiana",
    "Maine",
    "Maryland",
    "Massachusetts",
    "Michigan",
    "Minnesota",
    "Mississippi",
    "Missouri",
    "Montana",
    "Nebraska",
    "Nevada",
    "Ohio",
    "Oklahoma",
    "Oregon",
    "Pennsylvania",
    "Tennessee",
    "Texas",
    "Utah",
    "Vermont",
    "Virginia",
    "Washington",
    "Wisconsin",
    "Wyoming",
] + [
    "New Hampshire",
    "New Jersey",
    "New Mexico",
    "New York",
    "North Carolina",
    "North Dakota",
    "Rhode Island",
    "South Carolina",
    "South Dakota",
    "West Virginia",
    "District of Columbia",
    "Puerto Rico",
]
_US_STATE_CODES = [
    "AL",
    "AK",
    "AZ",
    "AR",
    "CA",
    "CO",
    "CT",
    "DE",
    "FL",
    "GA",
    "HI",
    "ID",
    "IL",
    "IN",
    "IA",
    "KS",
    "KY",
    "LA",
    "ME",
    "MD",
    "MA",
    "MI",
    "MN",
    "MS",
    "MO",
    "MT",
    "NE",
    "NV",
    "NH",
    "NJ",
    "NM",
    "NY",
    "NC",
    "ND",
    "OH",
    "OK",
    "OR",
    "PA",
    "RI",
    "SC",
    "SD",
    "TN",
    "TX",
    "UT",
    "VT",
    "VA",
    "WA",
    "WV",
    "WI",
    "WY",
    "DC",
    "PR",
]
_US_STATE_AP = [
    "Ala",
    "Ariz",
    "Ark",
    "Calif",
    "Colo",
    "Conn",
    "Del",
    "Fla",
    "Ga",
    "Ill",
    "Ind",
    "Kan",
    "Kans",
    "Ky",
    "La",
    "Md",
    "Mass",
    "Mich",
    "Minn",
    "Miss",
    "Mo",
    "Mont",
    "Neb",
    "Nebr",
    "Nev",
    "N.H",
    "N.J",
    "N.M",
    "N.Y",
    "N.C",
    "N.D",
    "Okla",
    "Ore",
    "Pa",
    "R.I",
    "S.C",
    "S.D",
    "Tenn",
    "Tex",
    "Vt",
    "Va",
    "Wash",
    "W.Va",
    "Wis",
    "Wyo",
]
_STATE = (
    "(?:"
    + "|".join(
        sorted(
            (re.escape(s) for s in _US_STATE_NAMES + _US_STATE_CODES + _US_STATE_AP),
            key=len,
            reverse=True,
        )
    )
    + r")\.?"
)
_PARTY_LETTER = r"[RDI]"
_PARTY_WORD = r"(?:Republican|Democrat|Democratic|Independent|GOP)"
_DISTRICT = r"(?:\s*-\s*(?:\d{1,2}|AL))?"
#: A party and a state (or district), and nothing else.
_PARTY_LINES = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        # "(R) Alabama", "(D) New York", "(R), Alabama"
        rf"^\(\s*{_PARTY_LETTER}\s*\)\s*,?\s*{_STATE}{_DISTRICT}$",
        # "R, Alabama"
        rf"^{_PARTY_LETTER}\s*,\s*{_STATE}{_DISTRICT}$",
        # "(R-GA)", "(D-NY)", "R-Ala.", "(R-NY-21)", "R - Ala."
        rf"^\(?\s*{_PARTY_LETTER}\s*-\s*{_STATE}{_DISTRICT}\s*\)?$",
        # "Republican, Alabama", "Democrat of New York", "Republican - Georgia"
        rf"^{_PARTY_WORD}\s*(?:,|-|\u2013|of)\s*{_STATE}{_DISTRICT}$",
    )
)


def _party_case(card: str) -> str:
    """A party/state line in display case: "(R) ALABAMA" -> "(R) Alabama".

    Not all caps: used as read. All caps: a word of three letters or more is
    title-cased and a small word not first is lower case; a party letter, a state code
    and a district stay as printed ("(R-GA)", "(D-NY-21)").
    """
    if card != card.upper():
        return card
    first = True

    def recase(match: re.Match[str]) -> str:
        nonlocal first
        word = match.group(0)
        was_first, first = first, False
        if not was_first and word.casefold() in _FILL_SMALL_WORDS:
            return word.casefold()
        return word.title() if len(word) >= 3 else word

    return _ORG_TOKEN.sub(recase, card)


def is_party_line(text: str) -> bool:
    """Whether a card line is a party and a US state or district, and nothing else.

    "(R) ALABAMA", "(R-GA)", "(D-NY)", "R-Ala." and "Republican, Alabama" are; a party
    alone ("GOP"), a state alone ("Alabama"), "Republican National Committee" and
    "University of Alabama" are not.
    """
    line = " ".join(str(text).split())
    return any(p.match(line) for p in _PARTY_LINES)


def promote_affiliations(
    entries: list[tuple[int, dict[str, Any]]],
    *,
    speaker_field: str,
    affiliation_field: str,
    as_spoken_field: str,
    threshold: float,
    fill: bool,
    leading_words: tuple[str, ...] | list[str],
    role_words: frozenset[str] | set[str],
    reject_party_lines: bool = False,
) -> dict[str, Any]:
    """Let a verified card's organisation fix the spoken affiliation, in place.

    ``entries`` is ``(item_index, participant)`` for every participant. Returns the
    report: ``counts`` (``affiliations_promoted``, ``affiliations_confirmed``,
    ``affiliations_filled``, ``affiliations_kept``) and ``rows`` (``promoted``,
    ``filled``, ``kept``). Only a participant whose card carried an organisation is
    looked at, so an organisation only spoken is never touched.

    With ``reject_party_lines`` (1.7.0) a card organisation that is a party/state line
    (:func:`is_party_line`) is never promoted, confirmed or filled: it is written as
    ``party`` in display case and reported under ``kept`` with ``reason: party_line``.
    """
    counts = {
        "affiliations_promoted": 0,
        "affiliations_confirmed": 0,
        "affiliations_filled": 0,
        "affiliations_kept": 0,
    }
    rows: dict[str, list[dict[str, Any]]] = {"promoted": [], "filled": [], "kept": []}
    for index, participant in entries:
        card = _org_text(participant.get(_CARD_ORG_FIELD))
        if card is None:
            continue
        raw = participant.get(affiliation_field)
        spoken = _org_text(raw)
        absent = raw is None or (isinstance(raw, str) and not raw.strip())
        verified = participant.get("name_on_screen_verified") is True

        if reject_party_lines and is_party_line(card):
            participant["party"] = _party_case(card)
            reason = "party_line"
        elif spoken is None and absent:
            if not any(ch.isalpha() for ch in card):
                # No letter at all: not an organisation name, and nothing to report.
                continue
            if not fill:
                reason = "fill_disabled"
            elif not verified:
                reason = "unverified_card"
            elif is_role_line(card, leading_words, role_words):
                reason = "role_line"
            else:
                reason = "filled"
        elif spoken is None:
            # Present but unusable (not text, or too long to be a name): left alone.
            reason = "different"
        elif not verified:
            reason = "unverified_card"
        elif spoken.casefold() == card.casefold():
            participant["affiliation_source"] = "lower_third"
            counts["affiliations_confirmed"] += 1
            continue
        else:
            reason = _same_org_spelling(spoken, card, threshold)

        if reason == "promoted":
            participant[as_spoken_field] = spoken
            participant[affiliation_field] = _promoted_case(spoken, card)
            participant["affiliation_source"] = "lower_third"
            counts["affiliations_promoted"] += 1
            bucket = "promoted"
        elif reason == "filled":
            participant[affiliation_field] = _fill_case(card)
            participant["affiliation_source"] = "lower_third"
            counts["affiliations_filled"] += 1
            bucket = "filled"
        else:
            counts["affiliations_kept"] += 1
            bucket = "kept"
        rows[bucket].append(
            {
                "item": index,
                "speaker_id": _clean(participant.get(speaker_field)) or None,
                "affiliation": participant.get(affiliation_field)
                if isinstance(participant.get(affiliation_field), str)
                else None,
                "on_screen_organization": card,
                "reason": reason,
            }
        )
    return {"counts": counts, "rows": rows}


def _word_list(config: dict[str, Any], key: str, default: tuple[str, ...]) -> list[str]:
    """A list of non-empty words, case-folded; ``[]`` disables the test it feeds."""
    value = config.get(key, list(default))
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(
            f"merge-onscreen-names: {key} must be a list of non-empty strings, got {value!r}"
        )
    return [v.strip().casefold() for v in value]


def _flag(config: dict[str, Any], key: str, default: bool = True) -> bool:
    """A 1.3.0 switch: ``default`` unless set. Anything but a boolean is a config bug."""
    value = config.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"merge-onscreen-names: {key} must be a boolean, got {value!r}")
    return value


def _optional_kinds(config: dict[str, Any], key: str, default: list[str]) -> set[str]:
    """Item kinds, case-folded; ``[]`` turns off the behaviour they feed."""
    value = config.get(key, default)
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError(
            f"merge-onscreen-names: {key} must be a list of non-empty strings, got {value!r}"
        )
    return {v.strip().casefold() for v in value}


def _text(config: dict[str, Any], key: str, default: str) -> str:
    value = config.get(key, default)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"merge-onscreen-names: {key} must be a non-empty string, got {value!r}")
    return value.strip()


def _kinds(config: dict[str, Any], key: str, default: list[str]) -> list[str]:
    value = config.get(key, default)
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(v, str) and v.strip() for v in value)
    ):
        raise ValueError(
            f"merge-onscreen-names: {key} must be a non-empty list of non-empty strings, "
            f"got {value!r}"
        )
    return [v.strip() for v in value]


def _min_items(config: dict[str, Any], key: str, default: int) -> int:
    value = config.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"merge-onscreen-names: {key} must be an integer >= 1, got {value!r}")
    if float(value) != int(value) or int(value) < 1:
        raise ValueError(f"merge-onscreen-names: {key} must be an integer >= 1, got {value!r}")
    return int(value)


def _ratio(config: dict[str, Any], key: str, default: float, *, allow_zero: bool) -> float:
    value = config.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"merge-onscreen-names: {key} must be a number, got {value!r}")
    low_ok = value >= 0 if allow_zero else value > 0
    if not low_ok or value > 1:
        bound = "0 <= x <= 1" if allow_zero else "0 < x <= 1"
        raise ValueError(f"merge-onscreen-names: {key} must satisfy {bound}, got {value!r}")
    return float(value)


# ---------------------------------------------------------------------------
# Voices heard in an item (1.5.0)
# ---------------------------------------------------------------------------

#: Where an item lists the people it mentions; a silent participant moves here.
_MENTIONS_FIELD = "mentioned_people"


def cue_rows(raw: Any, *, start_field: str, speaker_field: str) -> list[tuple[float, str]] | None:
    """``(start seconds, speaker id)`` per cue, or ``None`` when the cues are unusable.

    ``raw`` is what normalize-partition takes: a list of cue objects or its JSON
    string (load-output emits a string). Unparseable text, a non-list, or a list with
    no row holding both fields is unusable.
    """
    value = raw
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, list):
        return None
    rows: list[tuple[float, str]] = []
    for cue in value:
        if not isinstance(cue, dict):
            continue
        at = _seconds(cue.get(start_field))
        speaker = _clean(cue.get(speaker_field))
        if at is None or not speaker:
            continue
        rows.append((at, speaker))
    return rows or None


def speakers_between(rows: list[tuple[float, str]], start: float, end: float) -> set[str]:
    """The speaker ids with a cue starting inside ``[start, end]``."""
    return {speaker for at, speaker in rows if start <= at <= end}


# ---------------------------------------------------------------------------
# Interview boundaries from the transcript cues (1.6.0)
# ---------------------------------------------------------------------------

#: The item kinds the boundary rules read. Constants, as measured.
_INTERVIEW_KIND = "interview"
_JOINABLE_KINDS = frozenset({"untyped", "monologue"})
_CLIP_KIND = "clip"
#: Rule f only moves presenter cues starting this close to the interview's end; the
#: default of ``refineBoundaries.closingWindowSeconds`` (1.7.0).
_CLOSING_WINDOW_SECONDS = 3.0
#: The item fields the rules move, union and split, as normalize-partition emits them.
_PARTS_FIELD = "participants"
_PART_SPEAKER_FIELD = "speaker_id"
_PART_NAME_FIELD = "name"
_EVIDENCE_FIELD = "name_evidence_start_time"
_LOCATION_EVIDENCE_FIELD = "evidence_start_time"
_TIMED_LISTS = ("mentioned_people", "mentioned_organizations")
_UNION_LISTS = (
    ("mentioned_people", "name"),
    ("mentioned_organizations", "name"),
    ("locations", "name"),
    ("topics", "category"),
)
_MAX_TOPICS = 4
#: refined[].rule per rule, in the order they run.
_RULE_NAMES = ("lead_in", "tail", "turn_snap", "guest_change", "closing_thanks")
_REFINE_KEYS = (
    "enabled",
    "leadInSeconds",
    "tailSeconds",
    "presenterShare",
    "minGuestTurns",
    "closingWords",
    "closingWindowSeconds",
)


def _positive(config: dict[str, Any], key: str, default: float) -> float:
    value = config.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"merge-onscreen-names: {key} must be a number > 0, got {value!r}")
    return float(value)


def _refine_config(config: dict[str, Any]) -> dict[str, Any] | None:
    """The validated ``refineBoundaries`` block, or ``None`` when absent or disabled.

    Every key is checked even when ``enabled`` is false, and an unknown key is fatal:
    a misspelt key would otherwise switch a rule back to its default unnoticed.
    """
    block = config.get("refineBoundaries")
    if block is None:
        return None
    if not isinstance(block, dict):
        raise ValueError(f"merge-onscreen-names: refineBoundaries must be an object, got {block!r}")
    unknown = sorted(str(k) for k in block if k not in _REFINE_KEYS)
    if unknown:
        raise ValueError(
            "merge-onscreen-names: refineBoundaries has unknown key(s) "
            + ", ".join(f"refineBoundaries.{k}" for k in unknown)
        )
    scoped = {f"refineBoundaries.{k}": v for k, v in block.items()}
    enabled = _flag(scoped, "refineBoundaries.enabled")
    out = {
        "lead_in": _positive(scoped, "refineBoundaries.leadInSeconds", 45.0),
        "tail": _positive(scoped, "refineBoundaries.tailSeconds", 30.0),
        "presenter_share": _ratio(scoped, "refineBoundaries.presenterShare", 0.6, allow_zero=False),
        "min_guest_turns": _min_items(scoped, "refineBoundaries.minGuestTurns", 2),
        "closing_words": _word_list(scoped, "refineBoundaries.closingWords", ("thank",)),
        "closing_window": _positive(
            scoped, "refineBoundaries.closingWindowSeconds", _CLOSING_WINDOW_SECONDS
        ),
    }
    return out if enabled else None


def _clip_voice_turns(config: dict[str, Any]) -> int:
    """``clipVoiceMaxTurns``: an integer >= 0, 1 when absent; 0 turns the rule off."""
    value = config.get("clipVoiceMaxTurns", 1)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(
            f"merge-onscreen-names: clipVoiceMaxTurns must be an integer >= 0, got {value!r}"
        )
    return value


def _min_seconds(config: dict[str, Any], key: str) -> float | None:
    """A number >= 0, or ``None`` when the key is absent (the rule it feeds is off)."""
    if key not in config:
        return None
    value = config[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"merge-onscreen-names: {key} must be a number >= 0, got {value!r}")
    return float(value)


#: The keys of one extraSegmentItems spec: segmentItems' plus outputField and
#: payloadNames (1.7.0).
_EXTRA_SEGMENT_KEYS = (
    "outputField",
    "onlyWhen",
    "labelPath",
    "payloadPaths",
    "payloadPath",
    "skipInserted",
    "payloadNames",
)
#: Output keys a spec may not overwrite.
_RESERVED_OUTPUTS = frozenset(
    {
        "analysis",
        "items",
        "segments",
        "segment_items",
        "segment_item_count",
        "on_screen_names",
        "on_screen_unmatched",
        "on_screen_placed",
        "presenters",
        "speaker_handles",
        "merge_counts",
        "phonetic_bindings",
        "silent_participants",
        "affiliations",
        "refined",
        "backchannel_participants",
        "unified_variants",
    }
)


def _extra_segment_specs(config: dict[str, Any]) -> list[dict[str, Any]]:
    """The validated ``extraSegmentItems`` list; ``[]`` when absent.

    Each spec is an object with a non-empty ``outputField`` that is unique and not one
    of this node's own outputs, the ``segmentItems`` keys, and an optional
    ``payloadNames`` mapping a payload field to one item list path or a list of them.
    Anything else is fatal before any work.
    """
    value = config.get("extraSegmentItems")
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(
            f"merge-onscreen-names: extraSegmentItems must be a list of objects, got {value!r}"
        )
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for index, spec in enumerate(value):
        where = f"extraSegmentItems[{index}]"
        if not isinstance(spec, dict):
            raise ValueError(f"merge-onscreen-names: {where} must be an object, got {spec!r}")
        unknown = sorted(str(k) for k in spec if k not in _EXTRA_SEGMENT_KEYS)
        if unknown:
            raise ValueError(
                f"merge-onscreen-names: {where} has unknown key(s) "
                + ", ".join(f"{where}.{k}" for k in unknown)
            )
        field = spec.get("outputField")
        if not isinstance(field, str) or not field.strip():
            raise ValueError(
                f"merge-onscreen-names: {where}.outputField must be a non-empty string, "
                f"got {field!r}"
            )
        field = field.strip()
        if field in _RESERVED_OUTPUTS or field in seen:
            raise ValueError(
                f"merge-onscreen-names: {where}.outputField {field!r} is reserved or repeated"
            )
        seen.add(field)
        names = spec.get("payloadNames", {})
        if not isinstance(names, dict):
            raise ValueError(
                f"merge-onscreen-names: {where}.payloadNames must be an object, got {names!r}"
            )
        normalized: dict[str, list[str]] = {}
        for target, paths in names.items():
            listed = [paths] if isinstance(paths, str) else paths
            if (
                not isinstance(listed, list)
                or not listed
                or not all(isinstance(x, str) and x.strip() for x in listed)
            ):
                raise ValueError(
                    f"merge-onscreen-names: {where}.payloadNames.{target} must be a path or "
                    f"a non-empty list of paths, got {paths!r}"
                )
            normalized[str(target)] = [x.strip() for x in listed]
        out.append({**spec, "outputField": field, "payloadNames": normalized})
    return out


def _card_frames(
    frames: list[dict[str, Any]],
    *,
    speaker_field: str,
    analysis_field: str,
    name_card_field: str,
    time_field: str,
) -> dict[str, list[tuple[float, dict[str, Any]]]]:
    """Per speaker id, ``(time, analysis)`` of every name-card frame with a parseable time."""
    out: dict[str, list[tuple[float, dict[str, Any]]]] = {}
    for frame in frames:
        analysis = _walk(frame, analysis_field)
        if not isinstance(analysis, dict) or not bool(analysis.get(name_card_field)):
            continue
        speaker = _clean(frame.get(speaker_field))
        at = _seconds(frame.get(time_field))
        if speaker and at is not None:
            out.setdefault(speaker, []).append((at, analysis))
    return out


def cue_records(
    raw: Any, *, start_field: str, end_field: str, speaker_field: str, text_field: str
) -> list[dict[str, Any]] | None:
    """Every cue with a start and an end, or ``None`` when the cues are unusable.

    Each record is ``{start, end, start_raw, end_raw, speaker, text}``: seconds to
    compare, the cue's own values to write back as a boundary (so a refined item
    starts and ends exactly where a cue does, as normalize-partition left it), the
    speaker id (``None`` when the cue has none) and the text (``""`` when absent).
    Unparseable text, a non-list or a list with no timed cue is unusable, as for
    :func:`cue_rows`.
    """
    value = raw
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if not isinstance(value, list):
        return None
    records: list[dict[str, Any]] = []
    for cue in value:
        if not isinstance(cue, dict):
            continue
        start = _seconds(cue.get(start_field))
        end = _seconds(cue.get(end_field))
        if start is None or end is None:
            continue
        text = cue.get(text_field)
        records.append(
            {
                "start": start,
                "end": end,
                "start_raw": cue.get(start_field),
                "end_raw": cue.get(end_field),
                "speaker": _clean(cue.get(speaker_field)) or None,
                "text": text if isinstance(text, str) else "",
            }
        )
    return records or None


def _on_side(entry: dict[str, Any], field: str, cut: float, *, first: bool) -> bool:
    """Whether a split keeps ``entry`` in the part before ``cut`` (``first``) or after.

    An entry with no evidence time stays in the first part only.
    """
    at = _seconds(entry.get(field)) if entry.get(field) else None
    if at is None:
        return first
    return at < cut if first else at >= cut


class _Refiner:
    """Rules c, d, g and f over a normalized partition (port of the
    measured prototype; rules a and b are not shipped)."""

    def __init__(
        self,
        items: list[dict[str, Any]],
        cues: list[dict[str, Any]],
        *,
        kind_field: str,
        start_field: str,
        end_field: str,
        lead_in: float,
        tail: float,
        presenter_share: float,
        min_guest_turns: int,
        closing_words: list[str],
        closing_window: float = _CLOSING_WINDOW_SECONDS,
    ) -> None:
        self.items = copy.deepcopy(items)
        self.cues = cues
        self.kind_field = kind_field
        self.start_field = start_field
        self.end_field = end_field
        self.lead_in = lead_in
        self.tail = tail
        self.min_guest_turns = min_guest_turns
        self.closing_window = closing_window
        self.closing = [re.compile(r"\b" + re.escape(w), re.IGNORECASE) for w in closing_words]
        self.refined: list[dict[str, Any]] = []
        talk: dict[str, float] = {}
        for c in self.cues:
            if c["speaker"]:
                talk[c["speaker"]] = talk.get(c["speaker"], 0.0) + max(0.0, c["end"] - c["start"])
        top = max(talk, key=talk.__getitem__) if talk else None
        # The top talker plus every voice heard in at least presenter_share of the
        # interview items (a two-anchor programme has two), read once before any rule.
        interviews = [it for it in self.items if self.kind(it) == _INTERVIEW_KIND]
        share: dict[str, int] = {}
        for it in interviews:
            for sid in self.voices(it):
                share[sid] = share.get(sid, 0) + 1
        self.presenters = {top} | {
            s for s, k in share.items() if interviews and k / len(interviews) >= presenter_share
        }
        self.presenters.discard(None)

    # --- helpers -------------------------------------------------------------
    def kind(self, it: dict[str, Any]) -> Any:
        return it.get(self.kind_field)

    def start(self, it: dict[str, Any]) -> float:
        return _seconds(it[self.start_field])  # type: ignore[return-value]

    def end(self, it: dict[str, Any]) -> float:
        return _seconds(it[self.end_field])  # type: ignore[return-value]

    def cues_of(self, it: dict[str, Any]) -> list[dict[str, Any]]:
        a, b = self.start(it), self.end(it)
        return [c for c in self.cues if a <= c["start"] <= b]

    def voices(self, it: dict[str, Any]) -> dict[str, int]:
        out: dict[str, int] = {}
        for c in self.cues_of(it):
            if c["speaker"]:
                out[c["speaker"]] = out.get(c["speaker"], 0) + 1
        return out

    def dur(self, it: dict[str, Any]) -> float:
        return self.end(it) - self.start(it)

    def closes(self, cue: dict[str, Any]) -> bool:
        return any(p.search(cue["text"]) for p in self.closing)

    def span(self, it: dict[str, Any]) -> dict[str, Any]:
        return {"start_time": it[self.start_field], "end_time": it[self.end_field]}

    def _union(
        self, into: dict[str, Any], other: dict[str, Any], *, keep_kind: str
    ) -> dict[str, Any]:
        """Fold ``other`` into ``into`` (adjacent). Lists are unioned without duplicates."""
        first, second = (into, other) if self.start(into) <= self.start(other) else (other, into)
        res = copy.deepcopy(into)
        res[self.start_field], res[self.end_field] = first[self.start_field], second[self.end_field]
        res[self.kind_field] = keep_kind
        by: dict[str, dict[str, Any]] = {}
        for p in (into.get(_PARTS_FIELD) or []) + (other.get(_PARTS_FIELD) or []):
            sid = p.get(_PART_SPEAKER_FIELD)
            if not sid:
                continue
            if sid not in by or (not by[sid].get(_PART_NAME_FIELD) and p.get(_PART_NAME_FIELD)):
                by[sid] = copy.deepcopy(p)
        if keep_kind == _INTERVIEW_KIND:
            res[_PARTS_FIELD] = list(by.values())
        for key, k in _UNION_LISTS:
            seen: set[str] = set()
            out: list[Any] = []
            for e in (into.get(key) or []) + (other.get(key) or []):
                v = str(e.get(k) or "").casefold()
                if v and v not in seen:
                    seen.add(v)
                    out.append(copy.deepcopy(e))
            if key == "topics":
                out = out[:_MAX_TOPICS]
            res[key] = out
        return res

    def _move_cues(
        self,
        donor: dict[str, Any],
        receiver: dict[str, Any],
        moved: list[dict[str, Any]],
        *,
        voiced_only: bool = False,
    ) -> None:
        """Move the cues ``moved`` (a contiguous run at the donor's edge) to the receiver.

        With ``voiced_only`` a moved voice joins the receiver's participants only when it
        already had a cue there: a presenter thanking a correspondent closes the report
        without becoming its participant (rule f).
        """
        voiced = set(self.voices(receiver))
        m0, m1 = moved[0], moved[-1]
        rest = [c for c in self.cues_of(donor) if c not in moved]
        if m0["start"] <= self.start(donor) + 1e-6:  # head of donor
            receiver[self.end_field] = m1["end_raw"]
            donor[self.start_field] = rest[0]["start_raw"] if rest else m1["end_raw"]
        else:  # tail of donor
            receiver[self.start_field] = m0["start_raw"]
            donor[self.end_field] = rest[-1]["end_raw"] if rest else m0["start_raw"]
        a, b = m0["start"], m1["start"]
        for key in _TIMED_LISTS:
            keep, move = [], []
            for e in donor.get(key) or []:
                t = _seconds(e.get(_EVIDENCE_FIELD)) if e.get(_EVIDENCE_FIELD) else None
                (move if t is not None and a <= t <= b else keep).append(e)
            donor[key] = keep
            have = {str(e.get("name") or "").casefold() for e in receiver.get(key) or []}
            receiver[key] = (receiver.get(key) or []) + [
                e for e in move if str(e.get("name") or "").casefold() not in have
            ]
        left = set(self.voices(donor))
        moved_ids = {c["speaker"] for c in moved}
        donor_parts = {p.get(_PART_SPEAKER_FIELD): p for p in donor.get(_PARTS_FIELD) or []}
        if self.kind(receiver) == _INTERVIEW_KIND:
            have = {p.get(_PART_SPEAKER_FIELD) for p in receiver.get(_PARTS_FIELD) or []}
            for sid in moved_ids - have:
                if sid in donor_parts and (not voiced_only or sid in voiced):
                    receiver.setdefault(_PARTS_FIELD, []).append(copy.deepcopy(donor_parts[sid]))
        donor[_PARTS_FIELD] = [
            p for p in donor.get(_PARTS_FIELD) or [] if p.get(_PART_SPEAKER_FIELD) in left
        ]

    # --- rules ---------------------------------------------------------------
    def rule_c(self) -> None:
        """Lead-in / tail: a short single-voice item joins the adjacent interview."""
        changed = True
        while changed:
            changed = False
            its = self.items
            speech = [k for k, x in enumerate(its) if self.cues_of(x)]
            for i, it in enumerate(its):
                if self.kind(it) not in _JOINABLE_KINDS:
                    continue
                if speech and i in (speech[0], speech[-1]):
                    continue  # the opening headlines and the closing summary stay
                v = self.voices(it)
                if len(v) != 1:
                    continue
                sid = next(iter(v))
                nxt = its[i + 1] if i + 1 < len(its) else None
                prv = its[i - 1] if i > 0 else None
                after_clip = prv is not None and self.kind(prv) == _CLIP_KIND
                if (
                    nxt
                    and self.kind(nxt) == _INTERVIEW_KIND
                    and not after_clip
                    and self.dur(it) <= self.lead_in
                    and sid in self.voices(nxt)
                ):
                    its[i + 1] = self._union(nxt, it, keep_kind=_INTERVIEW_KIND)
                    self.refined.append(
                        {"rule": "lead_in", "from": self.span(it), "to": nxt[self.start_field]}
                    )
                    del its[i]
                    changed = True
                    break
                if (
                    prv
                    and self.kind(prv) == _INTERVIEW_KIND
                    and self.dur(it) <= self.tail
                    and sid in self.voices(prv)
                ):
                    its[i - 1] = self._union(prv, it, keep_kind=_INTERVIEW_KIND)
                    self.refined.append(
                        {"rule": "tail", "from": self.span(it), "to": prv[self.start_field]}
                    )
                    del its[i]
                    changed = True
                    break

    def rule_d(self) -> None:
        """Turn snap: B's leading cues of a voice leaving A's conversation move to A."""
        its = self.items
        for i in range(1, len(its)):
            a, b = its[i - 1], its[i]
            if self.kind(a) != _INTERVIEW_KIND or self.kind(b) != _INTERVIEW_KIND:
                continue
            va = set(self.voices(a))
            cb = self.cues_of(b)
            first_new = next((k for k, c in enumerate(cb) if c["speaker"] not in va), None)
            if first_new is None or first_new == 0:
                continue
            lead = cb[:first_new]
            after = {c["speaker"] for c in cb[first_new:]}
            leavers = [
                c["speaker"]
                for c in lead
                if c["speaker"] not in self.presenters and c["speaker"] not in after
            ]
            if not leavers:
                continue
            last = max(k for k, c in enumerate(lead) if c["speaker"] in leavers)
            moved = lead[: last + 1]
            self.refined.append(
                {"rule": "turn_snap", "from": b[self.start_field], "to": moved[-1]["end_raw"]}
            )
            self._move_cues(b, a, moved)

    def rule_g(self) -> None:
        """Guest change: split an interview where its guests change completely.

        A split point lies between two cues when no non-presenter voice speaks on both
        sides and each side has a guest taking at least ``min_guest_turns`` separate
        turns (a played-in clip is one turn). The cut goes right after the first side's
        last guest cue, so the presenter's next words open the second interview.
        """
        presenters = self.presenters

        def turns(seq: list[dict[str, Any]]) -> dict[str, int]:
            t: dict[str, int] = {}
            prev = None
            for c in seq:
                sid = c["speaker"]
                if sid != prev and sid not in presenters:
                    t[sid] = t.get(sid, 0) + 1
                prev = sid
            return t

        out: list[dict[str, Any]] = []
        for it in self.items:
            if self.kind(it) != _INTERVIEW_KIND:
                out.append(it)
                continue
            cl = [c for c in self.cues_of(it) if c["speaker"]]
            cut = None
            for k in range(1, len(cl)):
                left, right = turns(cl[:k]), turns(cl[k:])
                if set(left) & set(right):
                    continue
                if (
                    max(left.values(), default=0) >= self.min_guest_turns
                    and max(right.values(), default=0) >= self.min_guest_turns
                ):
                    last_guest = max(
                        i for i, c in enumerate(cl[:k]) if c["speaker"] not in presenters
                    )
                    cut = last_guest + 1
                    break
            if cut is None:
                out.append(it)
                continue
            first, second = copy.deepcopy(it), copy.deepcopy(it)
            first[self.end_field] = cl[cut - 1]["end_raw"]
            second[self.start_field] = cl[cut]["start_raw"]
            t = cl[cut]["start"]
            for part in (first, second):
                is_first = part is first
                ids = set(self.voices(part))
                part[_PARTS_FIELD] = [
                    p for p in it.get(_PARTS_FIELD) or [] if p.get(_PART_SPEAKER_FIELD) in ids
                ]
                for key in _TIMED_LISTS:
                    part[key] = [
                        e
                        for e in it.get(key) or []
                        if _on_side(e, _EVIDENCE_FIELD, t, first=is_first)
                    ]
                part["locations"] = [
                    e
                    for e in it.get("locations") or []
                    if _on_side(e, _LOCATION_EVIDENCE_FIELD, t, first=is_first)
                ]
            self.refined.append(
                {"rule": "guest_change", "from": self.span(it), "to": second[self.start_field]}
            )
            out += [first, second]
        self.items = out

    def rule_f(self) -> None:
        """Closing thanks: the presenter's thanks opening the next item close the interview.

        Only presenter cues starting at most ``closing_window`` seconds after the
        interview's end are read (3 s unless ``closingWindowSeconds`` says otherwise).

        Like rule c, it never takes cues from a clip or from the first or last item with
        speech (the opening headlines, the closing summary). A break tease after an
        interview does give them up: in one measured programme, two of the four thanks open one.
        """
        if not self.closing:
            return
        its = self.items
        # A move leaves the donor at least one cue, so these indices hold for the loop.
        speech = [k for k, x in enumerate(its) if self.cues_of(x)]
        for i in range(len(its) - 1):
            a, b = its[i], its[i + 1]
            if self.kind(a) != _INTERVIEW_KIND:
                continue
            if self.kind(b) == _CLIP_KIND or (speech and i + 1 in (speech[0], speech[-1])):
                continue
            cb = self.cues_of(b)
            run: list[dict[str, Any]] = []
            for c in cb:
                if (
                    c["speaker"] not in self.presenters
                    or c["start"] - self.end(a) > self.closing_window
                ):
                    break
                run.append(c)
                if self.closes(c):
                    break
            if run and self.closes(run[-1]) and len(run) < len(cb):
                self.refined.append(
                    {"rule": "closing_thanks", "from": a[self.end_field], "to": run[-1]["end_raw"]}
                )
                self._move_cues(b, a, run, voiced_only=True)

    def run(self) -> list[dict[str, Any]]:
        self.rule_c()
        self.rule_d()
        self.rule_g()
        self.rule_f()
        return self.items


def refine_boundaries(
    items: list[Any],
    cues: list[dict[str, Any]],
    *,
    kind_field: str,
    start_field: str,
    end_field: str,
    lead_in: float,
    tail: float,
    presenter_share: float,
    min_guest_turns: int,
    closing_words: list[str],
    closing_window: float = _CLOSING_WINDOW_SECONDS,
) -> tuple[list[Any], list[dict[str, Any]]]:
    """Run rules c, d, g, f (in that order) on a normalized partition.

    ``cues`` are :func:`cue_records`. Returns ``(items, refined)``: new items (the
    input is not mutated) and one ``{rule, from, to}`` per change. A partition holding
    a non-object item or an item whose times do not parse is returned as given, with
    no change: the rules need every item's span.
    """
    for it in items:
        if (
            not isinstance(it, dict)
            or _seconds(it.get(start_field)) is None
            or _seconds(it.get(end_field)) is None
        ):
            return items, []
    refiner = _Refiner(
        items,
        cues,
        kind_field=kind_field,
        start_field=start_field,
        end_field=end_field,
        lead_in=lead_in,
        tail=tail,
        presenter_share=presenter_share,
        min_guest_turns=min_guest_turns,
        closing_words=closing_words,
        closing_window=closing_window,
    )
    return refiner.run(), refiner.refined


def _segment_items(
    out: list[dict[str, Any]],
    spec: Any,
    start_field: str,
    end_field: str,
) -> list[dict[str, Any]]:
    """Project the final items into ``{timeRange, payload}`` write-ready rows.

    A verbatim copy of normalize-partition 1.2.0's ``_segment_items``, so the timeline
    lane is written from the refined boundaries the entity graph is built on, in the
    same shape normalize-partition emits (``rate`` 1: the fields are seconds), plus
    one 1.7.0 key, ``payloadNames`` (extraSegmentItems): each payload field gets the
    ``name`` values of the item lists it names, without case-folded duplicates, in
    order, and is left out when there are none.
    """
    if not isinstance(spec, dict):
        return []

    only = spec.get("onlyWhen")
    keep_path = None
    keep_values: set[str] = set()
    if isinstance(only, dict):
        keep_path = only.get("path")
        keep_values = {str(v) for v in (only.get("equals") or [])}

    label_path = spec.get("labelPath")
    payload_paths = spec.get("payloadPaths") or {}
    payload_path = str(spec.get("payloadPath") or "").strip()
    skip_inserted = bool(spec.get("skipInserted", False))

    rows: list[dict[str, Any]] = []
    for item in out:
        if not isinstance(item, dict):
            continue
        if skip_inserted and item.get("_inserted"):
            continue
        if keep_path and keep_values and str(_walk(item, keep_path)) not in keep_values:
            continue
        start = _seconds(item.get(start_field))
        end = _seconds(item.get(end_field))
        if start is None or end is None:
            continue
        duration = end - start
        if duration < 0:
            continue
        payload: dict[str, Any] = {}
        if payload_path:
            whole = _walk(item, payload_path)
            if isinstance(whole, dict):
                payload.update(
                    {k: v for k, v in whole.items() if v is not None and v != "" and v != []}
                )
        if label_path:
            label = _walk(item, label_path)
            if label not in (None, ""):
                payload["label"] = str(label)
        for target, source in payload_paths.items():
            value = _walk(item, source)
            if value not in (None, ""):
                payload[str(target)] = value
        for target, sources in (spec.get("payloadNames") or {}).items():
            names: list[str] = []
            for source in sources:
                for entry in _as_list(_walk(item, source)):
                    name = _clean(entry.get("name")) if isinstance(entry, dict) else ""
                    if name and name.casefold() not in {n.casefold() for n in names}:
                        names.append(name)
            if names:
                payload[str(target)] = names
        rows.append(
            {
                "timeRange": {
                    "start_time": {"value": start, "rate": 1},
                    "duration": {"value": duration, "rate": 1},
                },
                "payload": payload,
            }
        )
    return rows


def move_silent_participants(
    segments: list[Any],
    rows: list[tuple[float, str]],
    *,
    participants_path: str,
    speaker_field: str,
    name_field: str,
    name_as_spoken_field: str,
    item_start_field: str,
    item_end_field: str,
) -> list[dict[str, Any]]:
    """Move a participant whose voice has no cue in its item to the item's mentions.

    In place; returns ``[{item, speaker_id, name}]``. An announced person who never
    speaks is not a participant ("joining us now is …" before a break). A named one is
    appended to ``mentioned_people`` with ``moved_from: participants`` unless the same
    person is already listed there; an unnamed one is dropped. normalize-partition snaps
    every item to cue boundaries, so every cue of an item starts inside it. An item
    whose times do not parse is left alone.
    """
    moved: list[dict[str, Any]] = []
    for index, item in enumerate(segments):
        if not isinstance(item, dict):
            continue
        start = _seconds(item.get(item_start_field))
        end = _seconds(item.get(item_end_field))
        participants = _walk(item, participants_path or None)
        if start is None or end is None or not isinstance(participants, list):
            continue
        heard = speakers_between(rows, start, end)
        keep: list[Any] = []
        for p in participants:
            speaker = _clean(p.get(speaker_field)) if isinstance(p, dict) else ""
            if not speaker or speaker in heard:
                keep.append(p)
                continue
            name = _clean(p.get(name_field))
            moved.append({"item": index, "speaker_id": speaker, "name": name or None})
            if not name:
                continue
            mentions = item.get(_MENTIONS_FIELD)
            if not isinstance(mentions, list):
                mentions = []
                item[_MENTIONS_FIELD] = mentions
            if any(
                isinstance(m, dict) and _one_person(_clean(m.get("name")), name) for m in mentions
            ):
                continue
            mentions.append(
                {
                    "name": name,
                    "name_as_spoken": p.get(name_as_spoken_field),
                    "name_evidence_start_time": p.get("name_evidence_start_time"),
                    "name_spelling_corrected": p.get("name_spelling_corrected"),
                    "role": p.get("role"),
                    "affiliation": p.get("affiliation"),
                    "moved_from": "participants",
                }
            )
        if len(keep) != len(participants):
            participants[:] = keep
    return moved


def cue_presenters(
    segments: list[Any],
    cues: list[dict[str, Any]],
    *,
    kind_field: str,
    start_field: str,
    end_field: str,
    presenter_share: float,
) -> set[str]:
    """The voices the boundary rules treat as presenters, read from the cues (1.7.0).

    The top talker over all cues plus every voice with a cue in at least
    ``presenter_share`` of the interview items, as :class:`_Refiner` computes them, so
    a two-anchor programme keeps both anchors when the presenter pre-pass is not ``ok``.
    ``cues`` are :func:`cue_records`. An item whose times do not parse is skipped.
    """
    talk: dict[str, float] = {}
    for c in cues:
        if c["speaker"]:
            talk[c["speaker"]] = talk.get(c["speaker"], 0.0) + max(0.0, c["end"] - c["start"])
    out: set[str] = {max(talk, key=talk.__getitem__)} if talk else set()
    interviews = 0
    share: dict[str, int] = {}
    for it in segments:
        if not isinstance(it, dict) or it.get(kind_field) != _INTERVIEW_KIND:
            continue
        a, b = _seconds(it.get(start_field)), _seconds(it.get(end_field))
        if a is None or b is None:
            continue
        interviews += 1
        for sid in {c["speaker"] for c in cues if c["speaker"] and a <= c["start"] <= b}:
            share[sid] = share.get(sid, 0) + 1
    out |= {s for s, k in share.items() if interviews and k / interviews >= presenter_share}
    return out


def move_backchannel_participants(
    segments: list[Any],
    cues: list[dict[str, Any]],
    *,
    min_seconds: float,
    exempt: set[str],
    participants_path: str,
    speaker_field: str,
    name_field: str,
    name_as_spoken_field: str,
    item_start_field: str,
    item_end_field: str,
) -> list[dict[str, Any]]:
    """Take out of an item a participant who does not really speak in it.

    In place; returns ``[{item, speaker_id, name, seconds}]``. ``seconds`` is the sum of
    the durations of that speaker id's cues starting inside the item (:func:`cue_records`
    rows). Below ``min_seconds`` the voice only backchannels ("Yeah.", 0.40 s) and is not
    a participant: a named one moves to ``mentioned_people`` with ``moved_from:
    participants`` and ``reason: backchannel`` unless the same person is already listed
    there (as :func:`move_silent_participants` does); an unnamed one is dropped. A voice
    in ``exempt`` (the presenters) and a participant with no speaker id stay. An item
    whose times do not parse is left alone.
    """
    moved: list[dict[str, Any]] = []
    for index, item in enumerate(segments):
        if not isinstance(item, dict):
            continue
        start = _seconds(item.get(item_start_field))
        end = _seconds(item.get(item_end_field))
        participants = _walk(item, participants_path or None)
        if start is None or end is None or not isinstance(participants, list):
            continue
        spoken: dict[str, float] = {}
        for c in cues:
            if c["speaker"] and start <= c["start"] <= end:
                spoken[c["speaker"]] = spoken.get(c["speaker"], 0.0) + max(
                    0.0, c["end"] - c["start"]
                )
        keep: list[Any] = []
        for p in participants:
            speaker = _clean(p.get(speaker_field)) if isinstance(p, dict) else ""
            seconds = spoken.get(speaker, 0.0)
            if not speaker or speaker in exempt or seconds >= min_seconds:
                keep.append(p)
                continue
            name = _clean(p.get(name_field))
            moved.append(
                {
                    "item": index,
                    "speaker_id": speaker,
                    "name": name or None,
                    "seconds": round(seconds, 3),
                }
            )
            if not name:
                continue
            mentions = item.get(_MENTIONS_FIELD)
            if not isinstance(mentions, list):
                mentions = []
                item[_MENTIONS_FIELD] = mentions
            if any(
                isinstance(m, dict) and _one_person(_clean(m.get("name")), name) for m in mentions
            ):
                continue
            mentions.append(
                {
                    "name": name,
                    "name_as_spoken": p.get(name_as_spoken_field),
                    "name_evidence_start_time": p.get("name_evidence_start_time"),
                    "name_spelling_corrected": p.get("name_spelling_corrected"),
                    "role": p.get("role"),
                    "affiliation": p.get("affiliation"),
                    "moved_from": "participants",
                    "reason": "backchannel",
                }
            )
        if len(keep) != len(participants):
            participants[:] = keep
    return moved


#: A turn shorter than this beside a clip voice's ("Yeah.", a cough diarized as a voice)
#: is not who the clip voice speaks to; the next one out is.
_CLIP_NEIGHBOUR_SECONDS = 2.0


def _bracketed(runs: list[list[Any]], speaker_id: str, exempt: set[str]) -> bool:
    """Every substantive turn beside this voice's (``runs``: the item's turns, in order)
    is a presenter's, or the item's edge."""
    for at, (who, _) in enumerate(runs):
        if who != speaker_id:
            continue
        for step in (-1, 1):
            k = at + step
            while 0 <= k < len(runs) and (
                runs[k][0] == speaker_id or runs[k][1] < _CLIP_NEIGHBOUR_SECONDS
            ):
                k += step
            if 0 <= k < len(runs) and runs[k][0] not in exempt:
                return False
    return True


def withdraw_clip_voices(
    segments: list[Any],
    cues: list[dict[str, Any]],
    *,
    max_turns: int,
    min_guest_turns: int,
    exempt: set[str],
    presenter_share: float = 0.6,
    kinds: set[str],
    kind_field: str,
    participants_path: str,
    speaker_field: str,
    name_field: str,
    name_as_spoken_field: str,
    item_start_field: str,
    item_end_field: str,
) -> list[dict[str, Any]]:
    """Take a clip played inside an interview out of its participants (1.12.2).

    In place; returns ``[{item, speaker_id, name, turns}]``. The partition prompt lists
    "every speaker_id with a cue in an interview segment ... including the voice of a
    clip played inside it", so a soundbite (a central banker, a candidate, a minister)
    played into a conversation became a participant of the interview and was minted as
    a person who took part in it. On a news programme that put a cruise-line chief,
    heard in a 21 s clip, on an analyst's speaker id as a guest of the restaurant
    interview.

    A turn is a maximal run of one speaker id's consecutive cues starting inside the
    item (:func:`cue_records` rows). A voice is a clip voice of an item of one of
    ``kinds`` when it is not in ``exempt`` (the presenters), takes at most ``max_turns``
    turns there, some other non-presenter voice takes at least ``min_guest_turns``, and
    the turns beside its own (past any shorter than 2 s) are a presenter's or the item's
    edge: a conversation is going on, a presenter plays the clip in and picks up after
    it, and nobody in the conversation answers it. A co-anchor's one question that a
    guest answers is a participation and stays. An item with no such
    conversation (a correspondent's report, a guest whose answers diarization merged
    into the host) is left alone, except (1.12.3) a named voice whose speaker id holds
    other named people's conversations (``min_guest_turns``) in other items and never
    this person's, in an item the presenters speak at least ``presenter_share`` of: one
    voice is one person, so the one bracketed turn is a recording
    diarization put on that guest's voice. A named clip voice moves to ``mentioned_people``
    (``moved_from: participants``, ``reason: clip_voice``) unless the same person is
    already there; an unnamed one is dropped.
    """
    #: index -> (item, participants, the item's turns in order [speaker id, seconds],
    #: turns per speaker id).
    scanned: list[tuple[int, dict[str, Any], list[Any], list[list[Any]], dict[str, int]]] = []
    for index, item in enumerate(segments):
        if not isinstance(item, dict):
            continue
        if kinds and str(item.get(kind_field) or "").strip().casefold() not in kinds:
            continue
        start = _seconds(item.get(item_start_field))
        end = _seconds(item.get(item_end_field))
        participants = _walk(item, participants_path or None)
        if start is None or end is None or not isinstance(participants, list):
            continue
        runs: list[list[Any]] = []
        for c in sorted(cues, key=lambda r: r["start"]):
            if not (start <= c["start"] <= end) or not c["speaker"]:
                continue
            if runs and runs[-1][0] == c["speaker"]:
                runs[-1][1] += max(0.0, c["end"] - c["start"])
            else:
                runs.append([c["speaker"], max(0.0, c["end"] - c["start"])])
        turns: dict[str, int] = {}
        for speaker_id, _ in runs:
            turns[speaker_id] = turns.get(speaker_id, 0) + 1
        scanned.append((index, item, participants, runs, turns))

    #: 1.12.3: speaker id -> [(item index, name)] for each named non-presenter who holds
    #: a conversation on that voice (at least ``min_guest_turns`` turns) in an item.
    guests: dict[str, list[tuple[int, str]]] = {}
    for index, _item, participants, _runs, turns in scanned:
        for p in participants:
            if not isinstance(p, dict):
                continue
            speaker = _clean(p.get(speaker_field))
            name = _clean(p.get(name_field))
            if (
                speaker
                and name
                and speaker not in exempt
                and turns.get(speaker, 0) >= min_guest_turns
            ):
                guests.setdefault(speaker, []).append((index, name))

    moved: list[dict[str, Any]] = []
    for index, item, participants, runs, turns in scanned:
        spoken = sum(sec for _who, sec in runs)
        keep: list[Any] = []
        for p in participants:
            speaker = _clean(p.get(speaker_field)) if isinstance(p, dict) else ""
            name = _clean(p.get(name_field)) if isinstance(p, dict) else ""
            conversation = any(
                n >= min_guest_turns
                for other, n in turns.items()
                if other != speaker and other not in exempt
            )
            # 1.12.3: with no conversation around it, a named voice is still a clip when
            # its speaker id holds other people's conversations elsewhere in the
            # programme and never this person's, and the presenters speak at least
            # ``presenter_share`` of the item (a guest answering at length is kept). One voice is one person; a soundbite
            # diarization put on a guest's voice (in an item whose own guest it merged
            # into the host) is the recording, not the guest.
            others = [n for i, n in guests.get(speaker, ()) if i != index]
            elsewhere = (
                bool(name)
                and bool(others)
                and not any(_one_person(o, name) for o in others)
                and spoken > 0
                and sum(sec for who, sec in runs if who in exempt) >= presenter_share * spoken
            )
            if (
                not speaker
                or speaker in exempt
                or turns.get(speaker, 0) == 0
                or turns[speaker] > max_turns
                or not (conversation or elsewhere)
                or not _bracketed(runs, speaker, exempt)
            ):
                keep.append(p)
                continue
            moved.append(
                {
                    "item": index,
                    "speaker_id": speaker,
                    "name": name or None,
                    "turns": turns[speaker],
                }
            )
            if not name:
                continue
            mentions = item.get(_MENTIONS_FIELD)
            if not isinstance(mentions, list):
                mentions = []
                item[_MENTIONS_FIELD] = mentions
            if any(
                isinstance(m, dict) and _one_person(_clean(m.get("name")), name) for m in mentions
            ):
                continue
            mentions.append(
                {
                    "name": name,
                    "name_as_spoken": p.get(name_as_spoken_field),
                    "name_evidence_start_time": p.get("name_evidence_start_time"),
                    "name_spelling_corrected": p.get("name_spelling_corrected"),
                    "role": p.get("role"),
                    "affiliation": p.get("affiliation"),
                    "moved_from": "participants",
                    "reason": "clip_voice",
                }
            )
        if len(keep) != len(participants):
            participants[:] = keep
    return moved


# ---------------------------------------------------------------------------
# One person under two spellings (1.7.0)
# ---------------------------------------------------------------------------

#: The participant fields that already name a person; a mention equal to one of them
#: (case-folded) is that person and is not renamed.
_KNOWN_NAME_FIELDS = ("name", "name_as_spoken", "name_on_screen", "name_before_web")
_HEARD_AS_FIELD = "name_heard_as"


def _gendered_pair(a: str, b: str) -> bool:
    """Eric/Erica, Paul/Paula, Louis/Louise: one given name is the other plus a or e."""
    x, y = sorted((a.casefold(), b.casefold()), key=len)
    return len(y) == len(x) + 1 and y.startswith(x) and y[-1] in "ae"


def _spoken_variant_of(
    mention: str, card: str, floor: float, honorifics: frozenset[str] | set[str]
) -> bool:
    """Whether ``mention`` is ``card`` misheard: alike, same surname, no gendered pair."""
    if mention.casefold() == card.casefold():
        return False
    if not _sounds_alike(mention, card, floor, honorifics):
        return False
    tm = _sound_tokens(_strip_honorific(mention, honorifics))
    tc = _sound_tokens(_strip_honorific(card, honorifics))
    if tm[-1].casefold() != tc[-1].casefold():
        return False
    return not any(
        x.casefold() != y.casefold() and _gendered_pair(x, y)
        for x, y in zip(tm[:-1], tc[:-1], strict=True)
    )


def unify_spoken_variants(
    segments: list[Any],
    *,
    participants_path: str,
    on_screen_speakers_field: str,
    name_as_spoken_field: str,
    floor: float,
    honorifics: frozenset[str] | set[str],
) -> list[dict[str, Any]]:
    """Give a mention the card name of the one person it is a spoken variant of.

    In place; returns ``[{item, mention, name}]``. The targets are the asset's
    card-verified people: participants with ``name_source: lower_third`` and on-screen
    speakers. A mentioned person whose name is not already a participant's name or
    alias is renamed when exactly one target qualifies under
    :func:`_spoken_variant_of`: it then carries the card name, keeps the variant as
    ``name_as_spoken`` (when empty) and is marked ``name_unified: phonetic_card``; every
    participant and on-screen entry of that person records the variant as
    ``name_heard_as`` (when empty), so the entity keeps it as an alias.
    """
    cards: list[str] = []
    known: set[str] = set()
    holders: list[dict[str, Any]] = []
    for item in segments:
        if not isinstance(item, dict):
            continue
        for p in _as_list(_walk(item, participants_path or None)):
            if not isinstance(p, dict):
                continue
            for field in _KNOWN_NAME_FIELDS:
                if _clean(p.get(field)):
                    known.add(_clean(p.get(field)).casefold())
            if _clean(p.get("name")) and p.get("name_source") == "lower_third":
                holders.append(p)
        for e in _as_list(item.get(on_screen_speakers_field)):
            if isinstance(e, dict) and _clean(e.get("name")):
                holders.append(e)
    for holder in holders:
        name = _clean(holder.get("name"))
        if name.casefold() not in {c.casefold() for c in cards}:
            cards.append(name)

    unified: list[dict[str, Any]] = []
    for index, item in enumerate(segments):
        if not isinstance(item, dict):
            continue
        for m in _as_list(item.get(_MENTIONS_FIELD)):
            if not isinstance(m, dict):
                continue
            name = _clean(m.get("name"))
            if not name or name.casefold() in known:
                continue
            hits = [c for c in cards if _spoken_variant_of(name, c, floor, honorifics)]
            if len(hits) != 1:
                continue
            card = hits[0]
            if not _clean(m.get(name_as_spoken_field)):
                m[name_as_spoken_field] = name
            m["name"] = card
            m["name_unified"] = "phonetic_card"
            for holder in holders:
                if _clean(holder.get("name")).casefold() == card.casefold() and not _clean(
                    holder.get(_HEARD_AS_FIELD)
                ):
                    holder[_HEARD_AS_FIELD] = name
            unified.append({"item": index, "mention": name, "name": card})
    return unified


def _presenters(
    segments: list[Any],
    frames: list[dict[str, Any]],
    *,
    enabled: bool,
    participants_path: str,
    participant_speaker_field: str,
    participant_name_field: str,
    name_as_spoken_field: str,
    item_kind_field: str,
    item_kinds: list[str],
    item_start_field: str,
    min_items: int,
    min_share: float,
    select_threshold: float,
    frame_speaker_field: str,
    frame_analysis_field: str,
    name_card_field: str,
    name_field: str,
    verbatim_field: str,
    frame_time_field: str,
    honorifics: frozenset[str] | set[str],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The presenter pre-pass: who they are, and which title-card name is whose.

    Returns ``(report, presenters)``. ``presenters`` maps each presenter's speaker id
    to what the merge needs (name, paired title card, the analysis' names for them);
    it is empty unless the status is ``ok``, so no presenter rule fires otherwise.
    """
    report: dict[str, Any] = {
        "status": "disabled",
        "interview_items": 0,
        "speakers": [],
        "title_names": [],
        "conflicts": [],
    }
    if not enabled:
        return report, {}
    found = identify_presenters(
        segments,
        participants_path=participants_path,
        participant_speaker_field=participant_speaker_field,
        item_kind_field=item_kind_field,
        item_kinds=item_kinds,
        item_start_field=item_start_field,
        min_items=min_items,
        min_share=min_share,
    )
    report["status"] = found["status"]
    report["interview_items"] = found["interview_items"]
    if found["status"] == "too_many":
        report["candidate_ids"] = sorted(found["ids"])
    if found["status"] != "ok":
        return report, {}

    ids = sorted(found["ids"])
    spoken: dict[str, list[str]] = {s: [] for s in ids}
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        for p in _as_list(_walk(segment, participants_path or None)):
            if not isinstance(p, dict):
                continue
            speaker = _clean(p.get(participant_speaker_field))
            if speaker not in spoken:
                continue
            for field in (participant_name_field, name_as_spoken_field):
                name = _clean(p.get(field))
                if name and name.casefold() not in {r.casefold() for r in spoken[speaker]}:
                    spoken[speaker].append(name)

    title_people = read_title_people(
        frames,
        set(ids),
        found["first_start"],
        speaker_field=frame_speaker_field,
        analysis_field=frame_analysis_field,
        name_card_field=name_card_field,
        name_field=name_field,
        verbatim_field=verbatim_field,
        time_field=frame_time_field,
        honorifics=honorifics,
    )
    paired = pair_presenters(
        ids, spoken, title_people, threshold=select_threshold, honorifics=honorifics
    )
    presenters: dict[str, dict[str, Any]] = {}
    for speaker in ids:
        pair = paired.get(speaker) or {}
        presenters[speaker] = {
            "name": pair.get("name"),
            "title": pair.get("title"),
            "card": pair.get("card"),
            "card_speaker_id": pair.get("card_speaker_id"),
            "card_origin": pair.get("card_origin"),
            "similarity": pair.get("similarity"),
            "spoken": spoken[speaker],
        }
        report["speakers"].append(
            {
                "speaker_id": speaker,
                "items": found["ids"][speaker],
                "name": pair.get("name"),
                "card": pair.get("card"),
                "card_speaker_id": pair.get("card_speaker_id"),
                "similarity": pair.get("similarity"),
                "spoken": list(spoken[speaker]),
            }
        )
    report["title_names"] = [p["name"] for p in title_people]
    return report, presenters


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Join the lower-third lane's per-frame names into the transcript analysis."""
    log = ctx.logger or logger
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}

    frames_path = config.get("framesPath") or "frames"
    frame_speaker_field = str(config.get("frameSpeakerField") or "speaker_id")
    frame_analysis_field = str(config.get("frameAnalysisField") or "analysis")
    name_card_field = str(config.get("nameCardField") or "nameCard")
    name_field = str(config.get("nameField") or "name")
    role_field = str(config.get("roleField") or "role")
    org_field = str(config.get("orgField") or "organization")

    # ``config.get(..., default)`` — NOT ``or`` — so an explicit empty string is
    # honored as "the analysis IS the input root". normalize-partition emits the
    # segments at the root (``items``/``segments``), with no ``analysis`` wrapper
    # key, so analysisPath="" is the correct way to point at it; coercing "" to
    # "analysis" would look for a key that does not exist and fail the node.
    analysis_path = config.get("analysisPath", "analysis")
    segments_path = str(config.get("segmentsPath") or "segments")
    participants_path = str(config.get("participantsPath") or "participants")
    participant_speaker_field = str(config.get("participantSpeakerField") or "speaker_id")
    write_name_field = str(config.get("writeNameField") or "name_on_screen")

    # The transcript analysis arrives as this node's PRIMARY input (inputs.data);
    # the frame readings arrive as a SECOND input. The middleware only drives
    # inputs.data from the primary edge and files every other input under
    # inputs.inputs (keyed by upstream alias), so the frames are NOT in .data —
    # look for them there first, then across the secondary inputs.
    participant_name_field = str(config.get("participantNameField") or "name")
    # Where the spoken (ASR) name goes when a card is promoted to canonical; must
    # match an aliasPath in the downstream collect-entities spec so the spoken
    # rendering survives as an alias. Thresholds are tunable without a rebuild:
    # selection rejects a card unrelated to the speaker, promotion rewrites the
    # canonical name only when the card is clearly the same name spelled better.
    name_as_spoken_field = str(config.get("nameAsSpokenField") or "name_as_spoken")
    select_threshold = float(config.get("nameSimilarityThreshold", 0.45))
    promote_threshold = float(config.get("namePromoteThreshold", 0.72))
    # Where the second name on a two-anchor card survives. The reader has one ``name``
    # slot per frame and fills it with the first name it sees, so the co-anchor exists
    # only in the verbatim list.
    verbatim_field = str(config.get("verbatimField") or "verbatimText")
    # Set to 1.01 to switch the cross-turn fallback OFF entirely (no similarity can
    # reach it), which restores 1.0.0's behaviour exactly.
    cross_turn_threshold = float(config.get("crossTurnThreshold", 0.72))
    # Where a captioned non-participant is filed, per item. Must match the itemsPath of
    # the downstream collect-entities spec that turns these into entities; nothing
    # reads it otherwise, which is precisely the state 1.1.0 left it in.
    on_screen_speakers_field = str(config.get("onScreenSpeakersField") or "on_screen_speakers")
    item_start_field = str(config.get("itemStartField") or "start_time")
    item_end_field = str(config.get("itemEndField") or "end_time")
    frame_time_field = str(config.get("frameTimeField") or "time")
    # A pipeline may override the title list; an empty list disables stripping without
    # disabling placement.
    raw_honorifics = config.get("honorifics")
    abbreviations = (
        {str(h).rstrip(".").casefold() for h in raw_honorifics}
        if isinstance(raw_honorifics, list)
        else _HONORIFICS
    )
    # 1.5.0. Each switch off (placeOnParticipantIds on) restores 1.4.0 for its rule.
    phonetic = _flag(config, "phoneticNameMatch")
    place_on_participant_ids = _flag(config, "placeOnParticipantIds", False)
    strip_titles = _flag(config, "stripCardTitles")
    confirm_names = _flag(config, "confirmNamesFromCards")
    title_words = {
        w.rstrip(".") for w in _word_list(config, "titleWords", tuple(sorted(_TITLE_WORDS)))
    }
    honorifics = TitleRules(abbreviations, title_words, split=strip_titles)
    move_silent = _flag(config, "moveSilentParticipants")
    item_local = _flag(config, "itemLocalCards")
    join_kinds = _optional_kinds(config, "joinItemKinds", ["interview"])
    cue_start_field = _text(config, "cueStartField", "start_time")
    cue_speaker_field = _text(config, "cueSpeakerField", "speaker_id")
    # 1.6.0. No refineBoundaries block (or enabled false) and no segmentItems: 1.5.0.
    cue_end_field = _text(config, "cueEndField", "end_time")
    cue_text_field = _text(config, "cueTextField", "text")
    refine = _refine_config(config)
    segment_spec = config.get("segmentItems")
    if segment_spec is not None and not isinstance(segment_spec, dict):
        raise ValueError(
            f"merge-onscreen-names: segmentItems must be an object, got {segment_spec!r}"
        )
    raw_cues = config.get("cues")
    # False restores 1.1.0's output exactly: the unmatched list is still reported, just
    # not placed.
    place_unmatched = config.get("placeUnmatchedCards", True) is not False
    # 1.3.0. Each switch restores 1.2.0's output for its own behaviour.
    propagate = _flag(config, "propagateSpeakerNames")
    presenter_guard = _flag(config, "presenterGuard")
    guard_nameless = _flag(config, "guardNamelessBinding")
    item_kind_field = _text(config, "itemKindField", "kind")
    presenter_kinds = _kinds(config, "presenterItemKinds", ["interview"])
    presenter_min_items = _min_items(config, "presenterMinItems", 3)
    presenter_min_share = _ratio(config, "presenterMinShare", 0.6, allow_zero=False)
    presenter_match = _ratio(config, "presenterMatchThreshold", 0.6, allow_zero=True)
    # 1.4.0. False restores 1.3.0's output exactly, fill included.
    promote_orgs = _flag(config, "promoteAffiliations")
    fill_orgs = _flag(config, "fillAffiliations")
    affiliation_field = _text(config, "affiliationField", "affiliation")
    affiliation_as_spoken_field = _text(config, "affiliationAsSpokenField", "affiliation_as_spoken")
    if affiliation_as_spoken_field == affiliation_field:
        raise ValueError(
            "merge-onscreen-names: affiliationAsSpokenField must differ from affiliationField, "
            f"got {affiliation_as_spoken_field!r} for both"
        )
    affiliation_threshold = _ratio(config, "affiliationPromoteThreshold", 0.72, allow_zero=False)
    role_leading = _word_list(config, "roleLineLeadingWords", _ROLE_LINE_LEADING_WORDS)
    role_words = frozenset(_word_list(config, "roleLineWords", _ROLE_LINE_WORDS))
    # 1.7.0. Every key absent: 1.6.0's output.
    min_participant_seconds = _min_seconds(config, "minParticipantSeconds")
    reject_party = _flag(config, "rejectPartyLines", False)
    unify_variants = _flag(config, "unifySpokenVariants", False)
    place_each_person = _flag(config, "placeEachCardPerson", False)
    extra_segment_specs = _extra_segment_specs(config)
    # 1.12.1. On by default; false gives 1.12.0's output.
    withdraw_unattested = _flag(config, "withdrawUnattestedNames")
    # 1.12.2. One turn by default; 0 gives 1.12.1's output.
    clip_voice_turns = _clip_voice_turns(config)
    frames = _as_list(_walk(data, frames_path or None))
    if not frames:
        for secondary in (getattr(inputs, "inputs", None) or {}).values():
            sec_data = getattr(secondary, "data", None)
            found = _as_list(
                _walk(sec_data if isinstance(sec_data, dict) else {}, frames_path or None)
            )
            if found:
                frames = found
                break
    # 1.12.0: readings from earlier runs and the speaker re-map (a live hour's
    # incremental pipeline). Empty by default, which reads only this run's frames.
    prior = _list_setting(config.get("priorReadings"), "priorReadings")
    speaker_map = _map_setting(config.get("speakerMap"))
    new_frames = len(frames)
    if prior or speaker_map:
        frames = join_readings(
            prior,
            frames,
            time_field=frame_time_field,
            speaker_field=frame_speaker_field,
            speaker_map=speaker_map,
        )
    analysis = _walk(data, analysis_path or None)
    if not isinstance(analysis, dict):
        raise ValueError(
            f"merge-onscreen-names: no analysis object at analysisPath={analysis_path!r}; "
            "wire this node's analysis input from the transcript lane."
        )

    frame_dicts = [f for f in frames if isinstance(f, dict)]
    speaker_names = aggregate_names(
        frame_dicts,
        speaker_field=frame_speaker_field,
        analysis_field=frame_analysis_field,
        name_card_field=name_card_field,
        name_field=name_field,
        role_field=role_field,
        org_field=org_field,
        honorifics=honorifics,
    )

    pool = cross_turn_pool(
        frame_dicts,
        analysis_field=frame_analysis_field,
        name_card_field=name_card_field,
        name_field=name_field,
        role_field=role_field,
        org_field=org_field,
        verbatim_field=verbatim_field,
        honorifics=honorifics,
    )
    joint_split = count_joint_frames(
        frame_dicts,
        analysis_field=frame_analysis_field,
        name_card_field=name_card_field,
        name_field=name_field,
        honorifics=honorifics,
    )

    all_segments = _as_list(_walk(analysis, segments_path or None))

    # 1.5.0: a voice with no cue in its item is announced, not a participant.
    # Runs first, so a silent id never counts toward a presenter.
    cues_given = raw_cues is not None and not (isinstance(raw_cues, str) and not raw_cues.strip())
    rows = (
        cue_rows(raw_cues, start_field=cue_start_field, speaker_field=cue_speaker_field)
        if cues_given
        else None
    )
    cues_unusable = 1 if cues_given and rows is None else 0
    if cues_unusable:
        log.warning(
            "MERGE_ONSCREEN_CUES_UNUSABLE",
            extra={
                "journal_event": "MERGE_ONSCREEN_CUES_UNUSABLE",
                "cue_start_field": cue_start_field,
                "cue_speaker_field": cue_speaker_field,
                "correlation_id": ctx.correlation_id,
            },
        )
    # 1.6.0: interview boundaries from the cues, before every name pass,
    # so each later rule reads the spans the entity graph and the lane are built on.
    refined: list[dict[str, Any]] = []
    records = (
        cue_records(
            raw_cues,
            start_field=cue_start_field,
            end_field=cue_end_field,
            speaker_field=cue_speaker_field,
            text_field=cue_text_field,
        )
        if cues_given
        and (refine is not None or min_participant_seconds is not None or clip_voice_turns)
        else None
    )
    if refine is not None and cues_given:
        segments_list = _walk(analysis, segments_path or None)
        if records is not None and isinstance(segments_list, list):
            new_items, refined = refine_boundaries(
                segments_list,
                records,
                kind_field=item_kind_field,
                start_field=item_start_field,
                end_field=item_end_field,
                **refine,
            )
            if refined:
                # In place: merge_into_analysis and placement walk the analysis again.
                segments_list[:] = new_items
                all_segments[:] = new_items
    silent: list[dict[str, Any]] = []
    if rows is not None and move_silent:
        silent = move_silent_participants(
            all_segments,
            rows,
            participants_path=participants_path,
            speaker_field=participant_speaker_field,
            name_field=participant_name_field,
            name_as_spoken_field=name_as_spoken_field,
            item_start_field=item_start_field,
            item_end_field=item_end_field,
        )

    # 1.12.1: a name nothing in the programme says is withdrawn before the presenter
    # pre-pass reads the analysis, so it cannot make a voice's names ambiguous.
    unattested: list[dict[str, Any]] | None = None
    if withdraw_unattested and cues_given:
        text_records = records or cue_records(
            raw_cues,
            start_field=cue_start_field,
            end_field=cue_end_field,
            speaker_field=cue_speaker_field,
            text_field=cue_text_field,
        )
        if text_records is not None:
            unattested = withdraw_unattested_names(
                all_segments,
                [r["text"] for r in text_records],
                [
                    _clean(c.get("name"))
                    for record in speaker_names.values()
                    for c in _record_candidates(record)
                ]
                + [_clean(c.get("name")) for c in pool if isinstance(c, dict)],
                participants_path=participants_path,
                speaker_field=participant_speaker_field,
                name_field=participant_name_field,
                name_as_spoken_field=name_as_spoken_field,
                threshold=promote_threshold,
            )
            if unattested:
                log.info(
                    "MERGE_ONSCREEN_UNATTESTED_WITHDRAWN",
                    extra={
                        "journal_event": "MERGE_ONSCREEN_UNATTESTED_WITHDRAWN",
                        "withdrawn": len(unattested),
                        "correlation_id": ctx.correlation_id,
                    },
                )

    # Presenters are read from the analysis AS WRITTEN, before anything is bound.
    presenter_report, presenters = _presenters(
        all_segments,
        frame_dicts,
        enabled=presenter_guard,
        participants_path=participants_path,
        participant_speaker_field=participant_speaker_field,
        participant_name_field=participant_name_field,
        name_as_spoken_field=name_as_spoken_field,
        item_kind_field=item_kind_field,
        item_kinds=presenter_kinds,
        item_start_field=item_start_field,
        min_items=presenter_min_items,
        min_share=presenter_min_share,
        select_threshold=select_threshold,
        frame_speaker_field=frame_speaker_field,
        frame_analysis_field=frame_analysis_field,
        name_card_field=name_card_field,
        name_field=name_field,
        verbatim_field=verbatim_field,
        frame_time_field=frame_time_field,
        honorifics=honorifics,
    )
    # 1.7.0: a voice that only backchannels in an item is not its participant.
    # After the presenter pre-pass, which reads the analysis as written, and before any
    # name pass, so no handle, presenter or card fill ever reaches the slot.
    backchannel: list[dict[str, Any]] | None = None
    clip_voices: list[dict[str, Any]] | None = None
    exempt: set[str] = set()
    if records is not None and (min_participant_seconds is not None or clip_voice_turns):
        exempt = set(presenters) | cue_presenters(
            all_segments,
            records,
            kind_field=item_kind_field,
            start_field=item_start_field,
            end_field=item_end_field,
            presenter_share=refine["presenter_share"] if refine is not None else 0.6,
        )
    if min_participant_seconds is not None and records is not None:
        backchannel = move_backchannel_participants(
            all_segments,
            records,
            min_seconds=min_participant_seconds,
            exempt=exempt,
            participants_path=participants_path,
            speaker_field=participant_speaker_field,
            name_field=participant_name_field,
            name_as_spoken_field=name_as_spoken_field,
            item_start_field=item_start_field,
            item_end_field=item_end_field,
        )
    # 1.12.2: a clip played inside an interview is not one of its participants. After the
    # backchannel pass, before any name pass, so no card or handle ever names the slot.
    if clip_voice_turns and records is not None:
        clip_voices = withdraw_clip_voices(
            all_segments,
            records,
            max_turns=clip_voice_turns,
            min_guest_turns=refine["min_guest_turns"] if refine is not None else 2,
            exempt=exempt,
            presenter_share=refine["presenter_share"] if refine is not None else 0.6,
            kinds={k.casefold() for k in presenter_kinds},
            kind_field=item_kind_field,
            participants_path=participants_path,
            speaker_field=participant_speaker_field,
            name_field=participant_name_field,
            name_as_spoken_field=name_as_spoken_field,
            item_start_field=item_start_field,
            item_end_field=item_end_field,
        )
    if presenter_report["status"] == "too_many":
        log.info(
            "MERGE_ONSCREEN_PRESENTERS_TOO_MANY",
            extra={
                "journal_event": "MERGE_ONSCREEN_PRESENTERS_TOO_MANY",
                "presenter_candidates": len(presenter_report.get("candidate_ids") or []),
                "correlation_id": ctx.correlation_id,
            },
        )

    readings = timed_readings(
        frame_dicts,
        speaker_field=frame_speaker_field,
        analysis_field=frame_analysis_field,
        name_card_field=name_card_field,
        name_field=name_field,
        time_field=frame_time_field,
        honorifics=honorifics,
    )
    # 1.12.0: which speakers' turns showed each card name (case-folded), for the
    # nameless pass's card ownership.
    card_speakers: dict[str, set[str]] = {}
    for speaker, record in speaker_names.items():
        for cand in record.get("candidates") or []:
            card_speakers.setdefault(_clean(cand["name"]).casefold(), set()).add(speaker)
    max_card_speakers = int(config.get("maxCardSpeakers", 1))
    exclusive_cards = _flag(config, "exclusiveCardNames")
    one_per_speaker = _flag(config, "oneParticipantPerSpeaker")
    report: dict[str, Any] = {}
    enriched, matched = merge_into_analysis(
        analysis,
        speaker_names,
        segments_path=segments_path,
        participants_path=participants_path,
        participant_speaker_field=participant_speaker_field,
        write_name_field=write_name_field,
        name_field=participant_name_field,
        name_as_spoken_field=name_as_spoken_field,
        select_threshold=select_threshold,
        promote_threshold=promote_threshold,
        cross_turn_candidates=pool,
        cross_turn_threshold=cross_turn_threshold,
        presenters=presenters,
        presenter_match_threshold=presenter_match,
        propagate_speaker_names=propagate,
        guard_nameless=guard_nameless,
        readings_by_speaker=readings,
        item_start_field=item_start_field,
        item_end_field=item_end_field,
        honorifics=honorifics,
        report=report,
        phonetic=phonetic,
        confirm_names=confirm_names,
        item_local_cards=item_local,
        card_speakers=card_speakers,
        max_card_speakers=max_card_speakers,
        exclusive_cards=exclusive_cards,
        owner_threshold=float(config.get("cardOwnerThreshold", 0.72)),
        one_per_speaker=one_per_speaker,
        presenter_min_share=(
            presenter_min_share if _flag(config, "settlePresenterVoices") else None
        ),
    )
    # 1.12.0: one diarized voice is one person in each item, once every card is bound.
    collapsed = 0
    if one_per_speaker:
        collapsed = one_participant_per_speaker(
            analysis,
            segments_path=segments_path,
            participants_path=participants_path,
            speaker_field=participant_speaker_field,
            name_field=participant_name_field,
            name_as_spoken_field=name_as_spoken_field,
            mentioned_path=str(config.get("mentionedPeoplePath") or _MENTIONS_FIELD),
        )
    report["counts"]["participants_collapsed"] = collapsed
    presenter_report["conflicts"] = report["conflicts"]
    for entry in presenter_report["speakers"]:
        # An unpaired presenter may have been named by its speaker handle.
        entry["name"] = presenters.get(entry["speaker_id"], {}).get("name") or entry["name"]
    if report["conflicts"]:
        log.warning(
            "MERGE_ONSCREEN_PRESENTER_CONFLICT",
            extra={
                "journal_event": "MERGE_ONSCREEN_PRESENTER_CONFLICT",
                "speaker_ids": sorted({c["speaker_id"] for c in report["conflicts"]}),
                "conflict_count": len(report["conflicts"]),
                "correlation_id": ctx.correlation_id,
            },
        )

    # 1.4.0: the card's organisation, once every card is bound and before placement.
    affiliations: dict[str, Any] | None = None
    if promote_orgs:
        affiliations = promote_affiliations(
            [
                (index, p)
                for index, segment in enumerate(_as_list(_walk(analysis, segments_path or None)))
                if isinstance(segment, dict)
                for p in _as_list(_walk(segment, participants_path or None))
                if isinstance(p, dict)
            ],
            speaker_field=participant_speaker_field,
            affiliation_field=affiliation_field,
            as_spoken_field=affiliation_as_spoken_field,
            threshold=affiliation_threshold,
            fill=fill_orgs,
            leading_words=role_leading,
            role_words=role_words,
            reject_party_lines=reject_party,
        )
        report["counts"].update(affiliations["counts"])

    # Cards whose speaker never surfaced as a participant — captioned but not
    # (yet) a known voice. Reported, never dropped: the collector can create
    # them or route them to review.
    unmatched = [
        {"speaker_id": speaker, **record}
        for speaker, record in speaker_names.items()
        if speaker not in matched
    ]

    # ...and now PLACED, so a captioned person who speaks in a clip can reach the graph
    # as a speaker of the asset instead of only as something another segment mentioned.
    placed = 0
    placement: dict[str, Any] = {}
    if place_unmatched:
        segments = _as_list(_walk(analysis, segments_path or None))
        # Every speaker id a participant holds, named or not.
        participant_ids = {
            _clean(p.get(participant_speaker_field))
            for segment in segments
            if isinstance(segment, dict)
            for p in _as_list(_walk(segment, participants_path or None))
            if isinstance(p, dict) and _clean(p.get(participant_speaker_field))
        }
        # Every name the transcript already carries as a participant, ANYWHERE in the
        # asset — the scope collect-entities' excludeMatching uses, for the same reason:
        # within one asset a name that speaks somewhere is that speaker everywhere.
        known_names = {
            _clean(p.get(participant_name_field)).casefold()
            for segment in segments
            if isinstance(segment, dict)
            for p in _as_list(_walk(segment, participants_path or None))
            if isinstance(p, dict) and _clean(p.get(participant_name_field))
        }
        names_on: dict[str, set[str]] = {}
        for segment in segments:
            if not isinstance(segment, dict):
                continue
            for p in _as_list(_walk(segment, participants_path or None)):
                if isinstance(p, dict) and _clean(p.get(participant_name_field)):
                    names_on.setdefault(_clean(p.get(participant_speaker_field)), set()).add(
                        _clean(p.get(participant_name_field))
                    )
        join = None
        if join_kinds:
            join = {
                "kinds": join_kinds,
                "kind_field": item_kind_field,
                "readings": readings,
                "cue_speakers": (
                    (lambda a, b: speakers_between(rows, a, b)) if rows is not None else None
                ),
                "names_on": names_on,
                "participants_path": participants_path,
                "speaker_field": participant_speaker_field,
                "name_field": participant_name_field,
                "write_name_field": write_name_field,
                "mentions_field": _MENTIONS_FIELD,
                "clip_voices": {
                    (id(all_segments[m["item"]]), m["speaker_id"]) for m in clip_voices or []
                },
            }
        placed = place_unmatched_cards(
            segments,
            unmatched,
            [f for f in frames if isinstance(f, dict)],
            frame_speaker_field=frame_speaker_field,
            frame_analysis_field=frame_analysis_field,
            name_card_field=name_card_field,
            frame_time_field=frame_time_field,
            item_start_field=item_start_field,
            item_end_field=item_end_field,
            on_screen_speakers_field=on_screen_speakers_field,
            write_name_field=write_name_field,
            honorifics=honorifics,
            known_names=known_names,
            participant_ids=None if place_on_participant_ids else participant_ids,
            join=join,
            report=placement,
            split=(
                {
                    "readings": readings,
                    "cue_rows": rows,
                    "frames": _card_frames(
                        frame_dicts,
                        speaker_field=frame_speaker_field,
                        analysis_field=frame_analysis_field,
                        name_card_field=name_card_field,
                        time_field=frame_time_field,
                    ),
                    "role_field": role_field,
                    "org_field": org_field,
                }
                if place_each_person
                else None
            ),
        )
    report["counts"]["titles_stripped"] += placement.get("titles_stripped", 0)
    report["counts"]["unmatched_not_placed"] = placement.get("unmatched_not_placed", 0)
    report["counts"]["clip_speakers_joined"] = placement.get("clip_speakers_joined", 0)
    report["counts"]["silent_participants_moved"] = len(silent)
    report["counts"]["cues_unusable"] = cues_unusable
    if place_each_person:
        report["counts"]["card_persons_placed"] = placement.get("card_persons_placed", 0)
    if backchannel is not None:
        report["counts"]["backchannel_participants_moved"] = len(backchannel)
    if clip_voices is not None:
        report["counts"]["clip_voices_withdrawn"] = len(clip_voices)
    if unattested is not None:
        report["counts"]["unattested_names_withdrawn"] = len(unattested)
    # 1.7.0: after every name pass and placement, on the final names.
    variants: list[dict[str, Any]] | None = None
    if unify_variants:
        variants = unify_spoken_variants(
            _as_list(_walk(analysis, segments_path or None)),
            participants_path=participants_path,
            on_screen_speakers_field=on_screen_speakers_field,
            name_as_spoken_field=name_as_spoken_field,
            floor=select_threshold,
            honorifics=honorifics,
        )
        report["counts"]["spoken_variants_unified"] = len(variants)

    log.info(
        "MERGE_ONSCREEN_NAMES_COMPLETED",
        extra={
            "journal_event": "MERGE_ONSCREEN_NAMES_COMPLETED",
            "frames_seen": len(frames),
            "prior_readings": len(prior),
            "new_frames": new_frames,
            "speakers_named": len(speaker_names),
            "participants_enriched": enriched,
            "unmatched_cards": len(unmatched),
            "unmatched_placed": placed,
            "presenters_status": presenter_report["status"],
            "presenter_count": len(presenter_report["speakers"]),
            "joint_names_split": joint_split,
            **report["counts"],
            "boundaries_refined": len(refined),
            "correlation_id": ctx.correlation_id,
        },
    )

    out = dict(data)
    out[analysis_path or "analysis"] = analysis
    out["on_screen_names"] = speaker_names
    out["on_screen_unmatched"] = unmatched
    out["on_screen_placed"] = placed
    out["readings_joined"] = len(frames)
    out["participants_collapsed"] = collapsed
    out["cards_withheld"] = report["counts"]["cards_withheld"]
    presenter_report.pop("candidate_ids", None)
    out["presenters"] = presenter_report
    out["speaker_handles"] = report["speaker_handles"]
    if "presenter_voices" in report:
        out["presenter_voices"] = report["presenter_voices"]
    out["merge_counts"] = {"joint_names_split": joint_split, **report["counts"]}
    out["phonetic_bindings"] = report["phonetic_bindings"]
    out["silent_participants"] = silent
    if affiliations is not None:
        out["affiliations"] = affiliations["rows"]
    if refine is not None:
        out["merge_counts"]["boundaries_refined"] = {
            name: sum(1 for r in refined if r["rule"] == name) for name in _RULE_NAMES
        }
        out["refined"] = refined
    if segment_spec is not None:
        rows_out = _segment_items(
            _as_list(_walk(analysis, segments_path or None)),
            segment_spec,
            item_start_field,
            item_end_field,
        )
        out["segment_items"] = rows_out
        out["segment_item_count"] = len(rows_out)
    if backchannel is not None:
        out["backchannel_participants"] = backchannel
    if clip_voices is not None:
        out["clip_voices"] = clip_voices
    if unattested is not None:
        out["unattested_names"] = unattested
    if variants is not None:
        out["unified_variants"] = variants
    for spec in extra_segment_specs:
        out[spec["outputField"]] = _segment_items(
            _as_list(_walk(analysis, segments_path or None)),
            spec,
            item_start_field,
            item_end_field,
        )
    return NodeOutput(data=out)

"""Join ASR words into text, and map character spans back to times.

THE PROBLEM THIS SOLVES

SaT reports sentence boundaries as CHARACTER offsets into the text it was given. The
pipeline needs them as SECONDS. The only bridge is the ASR word list, which carries both a
word's text and its timing — so a sentence's start is the start of the first word inside
its character span, and its end is the end of the last.

That works only if the text SaT was given and the text the offsets are interpreted against
are byte-for-byte identical. Two nodes are involved — one submits, one collects — so the
join is defined once here and both use it. It is a plain single-space join with no
normalisation, no punctuation insertion and no case folding, because every one of those
would shift offsets and there is no way to notice: a sentence would simply start one word
late, every time, and the transcript would still look well formed.

To make the requirement enforceable rather than merely documented, :func:`text_digest`
lets the submitting side record what it sent and the collecting side prove it rebuilt the
same thing. A mismatch means the word list changed between the two steps, and continuing
would attribute every sentence to slightly the wrong audio.

WHY A SENTENCE'S TIME IS NOT ITS SPAN'S INTERPOLATION

One could estimate a time by scaling the character offset across the asset's duration.
That is wrong in a way that looks right: speech rate varies, silence occupies time but no
characters, and a pause before a dramatic line would place its boundary inside the
previous sentence. Words are the only ground truth about when a character was spoken.

"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "JOIN",
    "Word",
    "join_words",
    "map_span_to_words",
    "sentence_confidence",
    "sentences_with_times",
    "text_digest",
]

#: The separator. A single space, fixed. Changing it changes every offset SaT returns.
JOIN = " "


@dataclass(frozen=True)
class Word:
    """One ASR word with its timing and its place in the joined text."""

    index: int
    text: str
    start: float
    end: float
    #: Half-open character span in the joined text.
    char_start: int
    char_end: int
    #: Model confidence in this word, in [0, 1], or None when none was reported.
    #:
    #: None rather than 0.0 because these are averaged into a sentence's ``confidence``
    #: (m2cv6's rule), and a word with no measurement must not be counted as a word the
    #: model was certain was wrong.
    probability: float | None = None


def join_words(words: Sequence[dict[str, Any]]) -> tuple[str, list[Word]]:
    """Join word rows into one string, recording each word's character span.

    Accepts ``word`` or ``text`` for the token — Whisper's own output uses ``word``, and
    the transcript document this pipeline builds uses it too, but a normaliser in between
    may rename it and failing on that would be gratuitous.

    Words whose text is empty after stripping are SKIPPED rather than joined as empty
    tokens, because an empty token would contribute a separator and shift every subsequent
    offset by one. Their timings are not lost in any meaningful sense: an empty word has no
    characters for a sentence boundary to land on.

    Raises:
        ValueError: On a row that is not an object or whose times are not numeric, naming
            the index. A word with no usable time cannot anchor a boundary, and silently
            defaulting it to zero would drag a sentence's start to the top of the asset.
    """
    pieces: list[str] = []
    out: list[Word] = []
    cursor = 0

    for index, row in enumerate(words):
        if not isinstance(row, dict):
            raise ValueError(f"words[{index}] is not an object")
        raw = row.get("word", row.get("text"))
        token = "" if raw is None else str(raw).strip()
        if not token:
            continue
        try:
            start = float(row["start"])
            end = float(row["end"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"words[{index}] needs numeric start/end: {exc}") from exc

        if pieces:
            cursor += len(JOIN)
        pieces.append(token)
        raw_probability = row.get("probability")
        probability = None
        if isinstance(raw_probability, (int, float)) and not isinstance(raw_probability, bool):
            candidate = float(raw_probability)
            if 0.0 <= candidate <= 1.0:
                probability = candidate
        out.append(
            Word(
                index=index,
                text=token,
                start=start,
                end=end,
                char_start=cursor,
                char_end=cursor + len(token),
                probability=probability,
            )
        )
        cursor += len(token)

    return JOIN.join(pieces), out


def text_digest(text: str) -> str:
    """SHA-256 of the joined text.

    Carried across the async boundary instead of the text itself: a transcript is tens of
    kilobytes and a Step Functions payload is 256 KiB shared with everything else in the
    execution, while a digest is 64 characters and answers the only question that matters —
    did both sides build the same string?
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sentence_confidence(words: Sequence[Word]) -> float:
    """A sentence's confidence: the mean of its words' probabilities.

    m2cv6's rule, verbatim from its ``transcribe.py``:
    ``round(sum(w["probability"] for w in sent_words) / len(sent_words), 3)``. Every
    sentence this pipeline emitted carried 0.0 before this existed — not because the value
    was lost in transit but because nothing ever computed one.

    Words with NO reported probability are excluded from the mean rather than counted as
    zero. Counting them would make a sentence look badly decoded in proportion to how many
    of its words the aligner declined to score, which is the opposite of the truth. A
    sentence in which nothing was scored returns 0.0, which is what the field held before
    and is the only honest answer when there is no measurement at all.
    """
    scored = [w.probability for w in words if w.probability is not None]
    if not scored:
        return 0.0
    return round(sum(scored) / len(scored), 3)


def map_span_to_words(words: Sequence[Word], char_start: int, char_end: int) -> list[Word]:
    """The words a half-open character span covers.

    A word counts as covered when it OVERLAPS the span rather than being contained by it.
    Containment would drop a word that a boundary lands inside — which happens whenever
    SaT cuts mid-token — and dropping the first word of a sentence moves its start to the
    second, silently.
    """
    return [w for w in words if w.char_start < char_end and w.char_end > char_start]


def _owning_span(word: Word, spans: Sequence[tuple[int, int]], claimants: Sequence[int]) -> int:
    """Which of several overlapping spans a boundary-straddling word belongs to.

    The span covering MORE of the word's characters wins; ties go to the earlier span, which is
    the continuation reading and keeps the result deterministic.

    This exists because overlap-based selection is deliberately generous — see
    :func:`map_span_to_words` — and generosity applied to BOTH sides of a boundary hands the same
    word to two sentences. SaT cuts at a subword token's ``char_end``, which can sit inside a
    word, so that is reachable rather than hypothetical. The consequences were all silent:
    sentence N+1 starting before sentence N ended, the word's probability entering two sentence
    confidence means, and its index appearing in two ``word_id_range`` pairs.

    Resolving it here rather than by trimming spans afterwards keeps the invariant that every
    word belongs to exactly one sentence, which is what the ranges are supposed to express.
    """
    best = claimants[0]
    best_share = -1
    for index in claimants:
        start, end = spans[index]
        share = min(word.char_end, end) - max(word.char_start, start)
        if share > best_share:
            best, best_share = index, share
    return best


def sentences_with_times(
    spans: Sequence[dict[str, Any]],
    words: Sequence[Word],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Attach times to SaT's character spans, returning ``(timed, untimed)``.

    A span covering no words comes back in ``untimed`` rather than being given a guessed
    time or dropped. It is a real possibility — SaT can cut around text that no word
    anchors — and both alternatives are worse: a guess misplaces the sentence, and a drop
    loses transcript text.

    Be clear about what that does and does not achieve: the text survives in the RETURNED
    ``untimed`` list, and ``split-sentences`` publishes it — but no pipeline consumes it, so the
    text is lost from ``final_transcript.json`` anyway. The list is evidence, not a rescue. The
    handler warns when it is non-empty for that reason.

    Every word belongs to EXACTLY ONE sentence. Overlap-based selection is generous by design, so
    a word a boundary lands inside used to be handed to both neighbours; see :func:`_owning_span`.

    Each timed sentence carries ``word_id_range`` as the half-open ``[first, last + 1)``
    index pair.

    **This is NOT the shape the m2cv6 transcript document uses**, which this docstring claimed
    until it was checked. m2cv6's ranges are INCLUSIVE ``[first, last]``: its sentence 0 is
    "All right, here we are." — five words, ids 0-4 — and carries ``[0, 4]``, with the next
    sentence starting at 5. Ours emits ``[0, 3]`` for a three-word sentence and the next starts
    at 3, so consecutive ranges share an index. The two are detectable apart purely from seam
    structure: on the checked-in artefacts, m2cv6's 214 seams all abut and our 244 all share.

    Half-open is KEPT deliberately, and the reason is that m2cv6's field is not self-consistent.
    Slicing ``words[word_id_range]`` and comparing with ``text`` reconstructs 22 of 22 sentences
    here, against 10 of 12 and 17 of 21 in the two m2cv6 references — its failures pull in the
    next sentence's first word. Adopting its convention for "artefact compatibility" would
    import that. Its TIMING semantics are consistently inclusive (``end == words[last].end`` on
    33 of 33 checked sentences); only the text range drifts.

    So a consumer reading both document kinds must branch on the convention rather than assume
    one. Nothing in this repository reads the field today, which is why the mismatch survived.
    """
    timed: list[dict[str, Any]] = []
    untimed: list[dict[str, Any]] = []

    # Character offsets per span, validated up front so the exclusive assignment below has the
    # whole picture before it decides anything.
    offsets: list[tuple[int, int]] = []
    for index, span in enumerate(spans):
        if not isinstance(span, dict):
            raise ValueError(f"sentences[{index}] is not an object")
        try:
            offsets.append((int(span["start"]), int(span["end"])))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"sentences[{index}] needs integer character offsets: {exc}") from exc

    # Assign every word to EXACTLY ONE span. `map_span_to_words` is deliberately generous, and
    # applying that generosity to both sides of a boundary handed one word to two sentences —
    # see `_owning_span` for what that broke and why it is reachable.
    owned: dict[int, list[Word]] = {index: [] for index in range(len(offsets))}
    for word in words:
        claimants = [
            index
            for index, (start, end) in enumerate(offsets)
            if word.char_start < end and word.char_end > start
        ]
        if not claimants:
            continue
        owned[
            _owning_span(word, offsets, claimants) if len(claimants) > 1 else claimants[0]
        ].append(word)

    for index, span in enumerate(spans):
        char_start, char_end = offsets[index]
        text = str(span.get("text") or "")
        covered = owned[index]
        if not covered:
            untimed.append(
                {
                    "id": index,
                    "text": text,
                    "char_start": char_start,
                    "char_end": char_end,
                    "reason": "no ASR word overlaps this character span",
                }
            )
            continue

        timed.append(
            {
                "id": len(timed),
                "text": text,
                "start": covered[0].start,
                "end": covered[-1].end,
                "char_start": char_start,
                "char_end": char_end,
                "word_id_range": [covered[0].index, covered[-1].index + 1],
                "confidence": sentence_confidence(covered),
            }
        )

    return timed, untimed

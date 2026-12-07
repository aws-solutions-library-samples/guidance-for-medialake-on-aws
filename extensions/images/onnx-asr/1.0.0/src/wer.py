"""Word error rate, and an honest account of what this repo can and cannot measure.

B5 owes a "WER baseline recorded" as the MM-ALT gate's input, and that gate is a
"measurable WER advantage on lyrics" for MM-ALT. Beating a baseline that does not say what
it measured is not a gate, so this module is deliberate about the distinction it turns on.

**WER NEEDS GROUND TRUTH, AND THIS REPO HAS NONE.** A word error rate is only a word error
rate against a HUMAN transcript. A repo-wide search for WER/jiwer/levenshtein finds this
file and the design docs' own acceptance criteria — no corpus, no reference transcripts.
Producing lyrics from memory or from the model's own output and calling the result a WER
would be inventing the measurement, so :class:`ReferenceKind` makes the two cases
structurally different and :func:`evaluate` REFUSES to report a WER against a machine pin.

So there are two jobs here, and only one of them is currently possible:

``GROUND_TRUTH``
    A human transcript. Gives a real WER, and is what the Phase-2 gate needs. **Nothing in
    this repo carries one yet** — obtaining it means licensed lyrics or paid transcription,
    which is a procurement decision rather than a coding task.

``MACHINE_PIN``
    This model's own output, captured on the target platform. Gives NO quality signal
    whatsoever — it cannot, it is the model grading itself — but it is a real regression
    detector: an unrelated rebuild that perturbs the decode moves the distance off zero
    and something fails loudly. That is the same bargain
    ``onnx-inference/tests/test_reference_equivalence.py`` strikes, and it says so.

**WHY A PIN MUST BE PLATFORM-STAMPED.** int8 greedy decode is bit-identical on repeat
within a platform and NOT portable across them: the same six artifacts and the same code
produced 33 cues locally (macOS arm64) and 29 on Lambda arm64, because quantised kernels
differ and greedy decoding amplifies a tie-break into a different sentence. A pin generated
anywhere but the target therefore fails on its first honest run, looking exactly like a
decode bug. :func:`evaluate` carries ``platform`` through so a mismatch is reported as a
mismatch rather than as a quality regression.

"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from enum import Enum

__all__ = [
    "EditCounts",
    "Evaluation",
    "ReferenceKind",
    "evaluate",
    "normalise",
    "word_edit_counts",
    "wer",
]


class ReferenceKind(str, Enum):
    """What a reference transcript IS — the distinction the whole module turns on.

    A string flag would let a machine pin be reported as a WER by a caller that never
    thought about it. An enum plus :func:`evaluate`'s refusal makes that a type error
    instead of a plausible-looking number.
    """

    #: A human transcript. The only kind a WER may be computed against.
    GROUND_TRUTH = "ground_truth"
    #: This model's own output on the target platform. A regression detector, NOT a
    #: quality measure — the model cannot grade itself.
    MACHINE_PIN = "machine_pin"


@dataclass(frozen=True)
class EditCounts:
    """Substitutions, insertions and deletions, kept separate on purpose.

    A single distance hides which way a transcript is wrong, and for ASR the difference is
    diagnostic rather than cosmetic: a run of INSERTIONS is the decode-loop signature this
    model shows on sung audio (``probableLoop``), while DELETIONS are dropped audio — one
    is a decoding fault and the other usually a segmentation or cropping fault.
    """

    substitutions: int
    insertions: int
    deletions: int
    reference_words: int

    @property
    def total(self) -> int:
        return self.substitutions + self.insertions + self.deletions

    @property
    def rate(self) -> float:
        """Errors per reference word.

        Zero reference words with zero errors is 0.0, not a division by zero: two empty
        transcripts agree perfectly. Zero reference words with errors is 1.0 rather than
        infinity, because a rate above 1 is meaningful for insertions and an infinity is
        not comparable to anything.
        """
        if self.reference_words == 0:
            return 0.0 if self.total == 0 else 1.0
        return self.total / self.reference_words


@dataclass(frozen=True)
class Evaluation:
    """One transcript scored against one reference."""

    reference_kind: ReferenceKind
    counts: EditCounts
    platform: str
    reference_platform: str
    #: Populated ONLY for a ground-truth reference. ``None`` against a machine pin, and
    #: that is the refusal, not a missing value.
    word_error_rate: float | None
    #: Always populated. Against a pin this is the regression signal; against ground truth
    #: it equals ``word_error_rate``.
    distance_rate: float
    platform_matches: bool

    @property
    def is_regression(self) -> bool:
        """True when a MACHINE_PIN comparison found any difference at all.

        Only meaningful for a pin, and only on the platform the pin was taken on — a
        cross-platform comparison differs for a reason that is not a regression, which is
        why ``platform_matches`` gates it.
        """
        return (
            self.reference_kind is ReferenceKind.MACHINE_PIN
            and self.platform_matches
            and self.counts.total > 0
        )


#: Everything that is not a word character or whitespace. Punctuation is dropped rather
#: than treated as a token: Whisper's comma placement in sung text is not a transcription
#: fact, and scoring it would make a baseline move on changes nobody cares about.
_PUNCTUATION = re.compile(r"[^\w\s]", flags=re.UNICODE)
_WHITESPACE = re.compile(r"\s+")


def normalise(text: str) -> list[str]:
    """Lower-case, strip punctuation, collapse whitespace, return words.

    NFKC first, and NOT for the reason it is tempting to give. Typographic versus ASCII
    apostrophes (``I’ll`` / ``I'll``) need no normalisation at all here — neither is a word
    character, so the punctuation strip below removes both and they already agree. A comment
    claiming otherwise, and a test asserting it, both passed while NFKC did nothing; the
    mutation that deleted this line left the suite green.

    What NFKC actually does is fold compatibility forms that the punctuation strip cannot
    touch because they ARE word characters: the ``ﬁ`` ligature becomes ``fi``, and
    full-width Latin ``ｍａｋｅ`` becomes ``make``. Both are real for a lyrics corpus that is
    not all English — the second in particular appears wherever CJK-locale tooling has
    touched the text — and without folding they score as substitutions against an ASCII
    reference.
    """
    folded = unicodedata.normalize("NFKC", text).lower()
    return _WHITESPACE.sub(" ", _PUNCTUATION.sub(" ", folded)).strip().split()


def word_edit_counts(reference: str, hypothesis: str) -> EditCounts:
    """Levenshtein over WORDS, with the three operations reported separately.

    Full DP rather than a rolling row, because the backtrace is what separates the three
    counts and the transcripts here are hundreds of words, not millions. Ties resolve
    substitution → deletion → insertion; the total is identical either way and only the
    split shifts, so the order is fixed for reproducibility rather than correctness.
    """
    ref = normalise(reference)
    hyp = normalise(hypothesis)
    n, m = len(ref), len(hyp)

    # cost[i][j] = distance between ref[:i] and hyp[:j]
    cost = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        cost[i][0] = i
    for j in range(1, m + 1):
        cost[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            if ref[i - 1] == hyp[j - 1]:
                cost[i][j] = cost[i - 1][j - 1]
            else:
                cost[i][j] = 1 + min(
                    cost[i - 1][j - 1],  # substitute
                    cost[i - 1][j],  # delete
                    cost[i][j - 1],  # insert
                )

    subs = ins = dels = 0
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and ref[i - 1] == hyp[j - 1] and cost[i][j] == cost[i - 1][j - 1]:
            i, j = i - 1, j - 1
        elif i > 0 and j > 0 and cost[i][j] == cost[i - 1][j - 1] + 1:
            subs += 1
            i, j = i - 1, j - 1
        elif i > 0 and cost[i][j] == cost[i - 1][j] + 1:
            dels += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return EditCounts(substitutions=subs, insertions=ins, deletions=dels, reference_words=n)


def wer(reference: str, hypothesis: str) -> float:
    """Errors per reference word. See :class:`EditCounts.rate` for the empty cases."""
    return word_edit_counts(reference, hypothesis).rate


def evaluate(
    *,
    reference: str,
    hypothesis: str,
    reference_kind: ReferenceKind,
    platform: str,
    reference_platform: str,
) -> Evaluation:
    """Score one transcript, refusing to call a machine pin a word error rate.

    ``word_error_rate`` is ``None`` for a ``MACHINE_PIN``, and that omission is the point:
    a caller that wants to report a WER has to have supplied ground truth, and one that
    reports ``distance_rate`` as a WER is doing so visibly.
    """
    counts = word_edit_counts(reference, hypothesis)
    matches = platform == reference_platform
    return Evaluation(
        reference_kind=reference_kind,
        counts=counts,
        platform=platform,
        reference_platform=reference_platform,
        word_error_rate=(counts.rate if reference_kind is ReferenceKind.GROUND_TRUTH else None),
        distance_rate=counts.rate,
        platform_matches=matches,
    )

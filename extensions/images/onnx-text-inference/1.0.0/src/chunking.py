"""Token windowing, probability stitching, and sentence assembly for SaT.

THE CONSTRAINT THAT SHAPES ALL OF THIS

``sat-3l-sm`` is an XLM-R derivative with ``max_position_embeddings: 514``, and the
exported graph accepts **exactly 512 tokens**. Measured, not inferred: 512 runs, 513
fails with ``indices element out of data bounds`` from
``/roberta/embeddings/position_embeddings/Gather``. A transcript is far longer than
that, so the text is windowed and the per-token boundary probabilities are stitched
back into one sequence.

WHY THE STITCH IS "MOST CONTEXT WINS" RATHER THAN AN AVERAGE

A token's boundary probability depends on the words either side of it. At a window
edge the model can only see one side, so its answer there is systematically worse — not
noisier, worse in a direction. Averaging an edge estimate with a well-contexted one
drags the good estimate toward the bad one; taking the estimate from the window where
the token sits furthest from either edge discards the bad one outright. The choice is
deterministic (ties break toward the earlier window), so a re-run splits identically —
which matters because sentence boundaries decide the clustering units downstream, and
unstable boundaries mean unstable speaker labels.

WHY BOUNDARIES ARE RETURNED AS CHARACTER SPANS

The tokenizer reports a ``(start, end)`` char span per token, so a boundary maps back
into the ORIGINAL string exactly. That is what lets the caller align a sentence to word
timings: the alternative — reconstructing text from tokens — has to undo the metaspace
marker and guess where whitespace was, and it silently corrupts any text whose
normalisation was not the identity.

"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

#: The graph's hard sequence limit. Measured against the pinned export; see the module
#: docstring. This is not ``max_position_embeddings`` (514) — RoBERTa reserves two.
MAX_SEQUENCE_TOKENS: Final = 512

#: Default advance between windows. Half the window, so every token that is not within
#: a quarter-window of the text's own start or end gets at least one estimate with a
#: full quarter-window of context on both sides.
DEFAULT_STRIDE_TOKENS: Final = 256

#: Probability above which a token is treated as ending a sentence. wtpsplit's own
#: default threshold for the SaT family.
DEFAULT_THRESHOLD: Final = 0.025


class ChunkingError(ValueError):
    """The requested windowing cannot be satisfied."""


@dataclass(frozen=True)
class TokenWindow:
    """One inference window over the token sequence.

    ``start``/``end`` index the FULL token sequence, so a window's probabilities can be
    written back to their global positions without arithmetic at the call site.
    """

    index: int
    start: int
    end: int

    @property
    def length(self) -> int:
        return self.end - self.start


def plan_token_windows(
    num_tokens: int,
    *,
    max_tokens: int = MAX_SEQUENCE_TOKENS,
    stride: int = DEFAULT_STRIDE_TOKENS,
) -> list[TokenWindow]:
    """Windows of at most ``max_tokens`` covering every token.

    The final window is ANCHORED to the end rather than truncated, matching the audio
    path's reasoning: a short trailing window has less context than every other, and
    the end of a transcript is where the closing sentence lives.

    Raises:
        ChunkingError: On a non-positive size, or a stride exceeding the window, which
            would leave tokens no window covers — silent loss of a sentence boundary
            rather than a slower run.
    """
    if max_tokens < 1:
        raise ChunkingError(f"max_tokens must be at least 1, got {max_tokens}")
    if stride < 1:
        raise ChunkingError(f"stride must be at least 1, got {stride}")
    if stride > max_tokens:
        raise ChunkingError(
            f"stride {stride} exceeds window {max_tokens}, which would leave tokens "
            "that no window covers"
        )
    if num_tokens <= 0:
        return []
    if num_tokens <= max_tokens:
        return [TokenWindow(0, 0, num_tokens)]

    windows: list[TokenWindow] = []
    start = 0
    index = 0
    while start + max_tokens <= num_tokens:
        windows.append(TokenWindow(index, start, start + max_tokens))
        start += stride
        index += 1
    if windows[-1].end < num_tokens:
        anchored = num_tokens - max_tokens
        windows.append(TokenWindow(index, anchored, num_tokens))
    return windows


def stitch_probabilities(
    per_window: Sequence[Sequence[float]],
    windows: Sequence[TokenWindow],
    num_tokens: int,
) -> list[float]:
    """Combine overlapping windows into one probability per token.

    For each token the estimate kept is the one from the window where it sits furthest
    from an edge — see the module docstring on why this is not an average.

    Raises:
        ChunkingError: If a window's probability count does not match its length, or if
            some token ended up with no estimate. Both mean the windows and the model
            output disagree, and continuing would silently shift every boundary after
            the discrepancy.
    """
    if len(per_window) != len(windows):
        raise ChunkingError(f"{len(per_window)} probability rows for {len(windows)} windows")

    stitched: list[float] = [-1.0] * num_tokens
    margin: list[int] = [-1] * num_tokens

    for probabilities, window in zip(per_window, windows, strict=True):
        if len(probabilities) != window.length:
            raise ChunkingError(
                f"window {window.index} covers {window.length} tokens but produced "
                f"{len(probabilities)} probabilities"
            )
        for offset, value in enumerate(probabilities):
            position = window.start + offset
            # Distance to the nearer edge of THIS window: how much context the model
            # had on the thinner side.
            context = min(offset, window.length - 1 - offset)
            # Strictly greater, so an earlier window wins a tie and the result does not
            # depend on iteration order.
            if context > margin[position]:
                margin[position] = context
                stitched[position] = float(value)

    missing = [i for i, m in enumerate(margin) if m < 0]
    if missing:
        raise ChunkingError(
            f"{len(missing)} token(s) received no probability, first at index "
            f"{missing[0]} — the windows do not cover the sequence"
        )
    return stitched


@dataclass(frozen=True)
class SentenceSpan:
    """One sentence as a half-open character range over the original text."""

    index: int
    start: int
    end: int
    text: str


def sentences_from_boundaries(
    text: str,
    offsets: Sequence[tuple[int, int]],
    probabilities: Sequence[float],
    *,
    threshold: float = DEFAULT_THRESHOLD,
) -> list[SentenceSpan]:
    """Cut ``text`` after every token whose probability crosses ``threshold``.

    Tokens with an empty char span — the specials ``<s>`` and ``</s>``, whose spans are
    ``(0, 0)`` — are skipped rather than treated as zero-length sentences.

    The final sentence is emitted even without a closing boundary. ASR output routinely
    ends mid-thought, and dropping the tail would discard real transcript text, which
    is the one failure here that loses data rather than merely misplacing a cut.
    """
    if len(offsets) != len(probabilities):
        raise ChunkingError(f"{len(offsets)} offsets against {len(probabilities)} probabilities")

    spans: list[SentenceSpan] = []
    start: int | None = None
    last_end: int | None = None

    for (char_start, char_end), probability in zip(offsets, probabilities, strict=True):
        if char_end <= char_start:
            continue
        if start is None:
            start = char_start
        last_end = char_end
        if probability > threshold:
            body = text[start:char_end].strip()
            if body:
                spans.append(SentenceSpan(len(spans), start, char_end, body))
            start = None
            last_end = None

    if start is not None and last_end is not None:
        body = text[start:last_end].strip()
        if body:
            spans.append(SentenceSpan(len(spans), start, last_end, body))
    return spans

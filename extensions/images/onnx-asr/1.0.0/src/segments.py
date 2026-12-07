"""Chunk planning, cue assembly, overlap merging and quality signals.

WHY CHUNKING EXISTS AT ALL

Whisper's encoder has a FIXED 30-second input. Anything longer is a sequence of
inferences, and everything hard about long-form transcription lives in the seams
between them.

THE OVERLAP IS THE POINT, AND SO IS DEDUPLICATING IT

Cutting at exactly 30 s cuts words in half, and a word split across two chunks is
usually mis-transcribed in BOTH. So chunks overlap, which means the overlap region is
transcribed twice and the duplicate has to be removed. Naive concatenation yields
visibly stuttered transcripts ("...and then she said she said the light...") — the
failure is obvious in prose and easy to miss in a machine-read lane.

Dedup here is by TIME, not by text. A text-similarity merge sounds more precise and is
worse: repeated lyrics are the normal case in music ("hot to go, hot to go, hot to
go"), so a text matcher deletes real repetition. Overlap is a property of the chunk
plan, which is known exactly, so time is both simpler and correct — a cue whose centre
falls in the previous chunk's authoritative span is a duplicate, whatever it says.

WHISPER LOOPS ON MUSIC, AND THAT MATTERS MORE HERE THAN FOR SPEECH

Sung audio pushes Whisper into repetition loops far more than speech does — it will
emit the same line dozens of times, each with plausible timestamps. Detecting that is
not the same as deduplicating overlap: a loop is many cues inside ONE chunk. The
compression ratio below is the signal for it, and it is reported rather than acted on,
because "this region transcribed badly" is a judgement for the caller and the WER
baseline, not something to silently truncate.

"""

from __future__ import annotations

import math
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final

#: Above this, the text is repetitive enough to be a probable decode loop. 2.4 is the
#: threshold openai/whisper itself uses for its `compression_ratio_threshold`, kept
#: rather than re-derived so the number has a provenance.
#:
#: Measured separation on theatrical content (GLTH_202, 823 sentences): every real sentence
#: sat at or below a ratio of 0.88 at the 95th percentile, while the two runaway decodes sat
#: at 9.38 and 32.87. Any threshold between roughly 1.5 and 9 divides them, so 2.4 is not a
#: knife-edge on this material.
COMPRESSION_RATIO_LOOP_THRESHOLD: Final = 2.4

#: Below this mean token logprob a chunk is judged too unlikely to keep, and the fallback
#: ladder tries again. openai/whisper's `logprob_threshold`, and faster-whisper's default,
#: so m2cv6 inherits the same number by not overriding it.
#:
#: Safe against real content here by measurement rather than assertion: batch scores on
#: GLTH_202 ran 0.644 to 0.748, i.e. mean logprobs of about -0.44 to -0.29, so -1.0 (a score
#: of 0.368) sits well clear of ordinary speech and does not put every chunk on the ladder.
LOG_PROB_FALLBACK_THRESHOLD: Final = -1.0

#: The temperatures a failed chunk is retried at. DEFAULT IS ONE RUNG — the ladder is OFF — and
#: this is now a measurement rather than a missing capability.
#:
#: The mechanism is complete and faithful to m2cv6: `_decode_sampled` draws `best_of` five
#: hypotheses per temperature on the batch axis and keeps the best, which is what faster-whisper
#: does and what this port previously lacked. Enabling it is a one-value change.
#:
#: It was enabled, deployed and measured, and it does not pay on this material:
#:
#:     baseline, no ladder             WER 0.1861 / 0.1795   (runaway in some runs)
#:     ladder, best_of=1               WER 0.2221 / 0.2570
#:     ladder, best_of=5 batched       WER 0.2865            transcription ~2x slower
#:
#: WHY FIVE SAMPLES DO NOT HELP. The passage that degenerates is sung music, and a distribution
#: over non-speech is degenerate in every draw — all five hypotheses failed the compression test,
#: so the settle rule correctly kept the temperature-0 beam result and the runaway survived. That
#: run's worst span was 447 words of "be able to be able" at ratio 21.39, from the BEAM path.
#: More candidates cannot help when every candidate is drawn from the same bad distribution.
#:
#: The cost is not free either: the ladder roughly doubled the transcription stage (68-minute
#: runs), and before the total-work bound existed it failed the pipeline outright three times on
#: the caller's wait budget.
#:
#: So the capability is here for parity and for the next attempt, and the default reflects what
#: was measured. The remaining idea worth pricing is a deterministic repetition ban during the
#: decode — one pass, no sampling, and it attacks the runaway where it is generated.
DEFAULT_TEMPERATURES: Final = (0.0,)

#: openai/whisper's ladder — pass this to turn the mechanism on.
UPSTREAM_TEMPERATURES: Final = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)

#: A cue ending within this of the chunk's audio end is treated as CUT OFF by the window
#: rather than finished. One Whisper timestamp tick is 0.02 s and a real utterance almost
#: never ends flush against an arbitrary boundary, so 0.2 s is ten ticks of tolerance and
#: still an order of magnitude below the shortest word.
DEFAULT_EDGE_TOLERANCE_SECONDS: Final = 0.2

#: The next chunk must begin at least this far past the current one's start. Without a
#: floor a chunk whose only cue ends immediately would reseek to almost where it began and
#: the loop would crawl (or, at zero, never terminate).
DEFAULT_MIN_ADVANCE_SECONDS: Final = 1.0

#: The most audio a reseek may hand back to the next chunk.
#:
#: This is the COST bound, and it is the reason the dynamic loop cannot degenerate. A window
#: whose speech stops early — 3 seconds of talk and then 27 of silence — has a long
#: unaccounted tail, and seeking to the last cue's end would re-decode almost the whole
#: window for nothing. Clamping the giveback makes the worst-case stride
#: ``chunk - giveback`` = 20 s, so the decode cost is bounded at 1.5x a non-overlapping plan
#: and is slightly CHEAPER than the 25 s fixed stride this replaced.
#:
#: Ten seconds is chosen against what it has to recover: an utterance the window declined
#: because it could not finish it. Whisper closes a cue every few seconds, so a straddling
#: fragment longer than ten seconds would need ten seconds of continuous speech carrying no
#: timestamp at all. Beyond that the fragment is given up rather than paid for.
DEFAULT_MAX_GIVEBACK_SECONDS: Final = 10.0


@dataclass(frozen=True)
class Chunk:
    """One encoder-sized window of audio.

    ``start_seconds``/``end_seconds`` are what gets transcribed, and a chunk owns everything
    it decodes: the previous chunk stopped exactly where this one begins, because
    :func:`advance_after_chunk` seeks to an utterance boundary rather than striding by a
    fixed amount. There is therefore no overlap to adjudicate and no "authoritative from"
    to carry — an earlier version of this dataclass had one, and the rule that consumed it
    deleted every utterance that straddled a seam.
    """

    index: int
    start_seconds: float
    end_seconds: float

    @property
    def duration_seconds(self) -> float:
        return self.end_seconds - self.start_seconds


@dataclass(frozen=True)
class ChunkAdvance:
    """What to keep from a decoded chunk, and where the next one starts.

    ``keep`` is this chunk's accepted cues; ``seek_seconds`` is the next chunk's start.
    ``dropped_truncated`` counts trailing cues withheld because the window cut them off —
    they are not lost, they are re-decoded by the next chunk, which now begins where they
    begin instead of somewhere inside them.
    """

    seek_seconds: float
    keep: list[dict[str, Any]]
    dropped_truncated: int
    reseeked: bool


def open_chunk(
    seek_seconds: float, *, index: int, total_seconds: float, chunk_seconds: float
) -> Chunk:
    """The chunk that starts at ``seek_seconds``, clamped to the audio's end."""
    return Chunk(
        index=index,
        start_seconds=seek_seconds,
        end_seconds=min(seek_seconds + chunk_seconds, total_seconds),
    )


def advance_after_chunk(
    cues: Sequence[dict[str, Any]],
    chunk: Chunk,
    *,
    total_seconds: float,
    edge_tolerance_seconds: float = DEFAULT_EDGE_TOLERANCE_SECONDS,
    min_advance_seconds: float = DEFAULT_MIN_ADVANCE_SECONDS,
    max_giveback_seconds: float = DEFAULT_MAX_GIVEBACK_SECONDS,
) -> ChunkAdvance:
    """Decide where the next chunk starts, and which of this chunk's cues survive.

    THE PROBLEM THIS SOLVES, WHICH WAS MEASURED AND NOT HYPOTHETICAL

    A fixed 30 s window with a 5 s overlap and a hard "cues before ``authoritative_from``
    belong to the previous chunk" rule deletes speech. On a 608 s reference asset it deleted
    two utterances outright — 9 words at one seam and 22 at another, 55 words of 575 missing
    overall — because the two rules disagree about who owns an utterance that straddles a
    boundary:

    * the EARLIER chunk declines it: Whisper will not open a cue it cannot finish inside the
      window, so the chunk simply ends early and the straddling utterance is never emitted;
    * the LATER chunk transcribes it, but its cue begins before ``authoritative_from``, so
      the merge drops it as a duplicate of a cue that does not exist.

    The damage is not limited to the missing words. A chunk that starts in the middle of an
    utterance gives the decoder no sentence opening, and Whisper then returns that whole
    chunk uncased and unpunctuated — which downstream is worse than the lost words, because
    sentence segmentation has nothing to split on and joins minutes of speech into one
    "sentence" spanning the silence between them.

    THE FIX IS THE ALGORITHM WHISPER ITSELF USES: advance to the end of the last cue that
    finished inside the window, not by a fixed stride. Every chunk then begins at an
    utterance boundary, there is no overlap to adjudicate, and no audio is transcribed twice.

    A trailing cue ending flush against the window (within ``edge_tolerance_seconds``) was
    cut off by the boundary, so it is withheld and the next chunk starts at or before ITS
    start — the cut-off text is decoded once, whole, by the chunk that can see all of it.

    WHAT BOUNDS THE COST. The reseek is clamped to ``max_giveback_seconds`` before the
    window end, so the stride can never fall below ``chunk - giveback``. Without that clamp a
    window holding three seconds of speech and twenty-seven of silence would reseek to second
    three and re-decode the silence forever; with it, this loop is strictly cheaper than the
    fixed 25 s stride it replaces.

    Two cases fall back to advancing the full window, which is the old behaviour and is
    always safe because it guarantees progress:

    * the chunk produced no cue at all, or the reseek would not clear
      ``min_advance_seconds`` past the chunk's start;
    * honouring the giveback clamp would put the seek PAST a withheld cue's start. Withholding
      is only correct when the cue is certain to be decoded again in full, so when the two
      constraints conflict the cue is kept and the window advances whole.
    """
    ordered = sorted(cues, key=lambda cue: (cue["start"], cue["end"]))

    def _whole_window() -> ChunkAdvance:
        return ChunkAdvance(
            seek_seconds=chunk.end_seconds,
            keep=list(ordered),
            dropped_truncated=0,
            reseeked=False,
        )

    if chunk.end_seconds >= total_seconds:
        # The final chunk: there is no next window, so nothing may be withheld and the seek
        # only has to terminate the loop.
        return ChunkAdvance(
            seek_seconds=total_seconds, keep=list(ordered), dropped_truncated=0, reseeked=False
        )

    edge = chunk.end_seconds - edge_tolerance_seconds
    keep = list(ordered)
    withheld: list[dict[str, Any]] = []
    while keep and keep[-1]["end"] >= edge:
        withheld.insert(0, keep.pop())

    if keep:
        # The end of the last cue that finished inside the window: an utterance boundary.
        target = keep[-1]["end"]
    elif withheld:
        # Everything this window produced was cut off by its own edge. Seek to where the
        # first of them begins so the next window opens on it.
        target = withheld[0]["start"]
    else:
        # The window produced nothing. There is no boundary to seek to, and handing back
        # audio that decoded to silence would only cost another pass over it.
        return _whole_window()

    seek = max(target, chunk.end_seconds - max_giveback_seconds)

    if seek <= chunk.start_seconds + min_advance_seconds or seek >= chunk.end_seconds:
        return _whole_window()
    if withheld and seek > withheld[0]["start"]:
        return _whole_window()

    return ChunkAdvance(
        seek_seconds=seek, keep=keep, dropped_truncated=len(withheld), reseeked=True
    )


@dataclass(frozen=True)
class BatchedSpan:
    """One speech span placed inside a concatenated decode batch.

    ``offset_seconds`` is where this span's audio begins within the batch; ``start_seconds``
    is where it begins in the asset. The pair is what maps a cue back.
    """

    index: int
    start_seconds: float
    end_seconds: float
    offset_seconds: float

    @property
    def duration_seconds(self) -> float:
        return self.end_seconds - self.start_seconds


#: Silence inserted between two spans concatenated into one batch.
#:
#: Concatenation removes the gap between spans, which is what makes the batch dense — but it
#: also makes two non-adjacent stretches of audio sound continuous, and Whisper reads across
#: the join. Measured on the parity clip with no seam, a batch packing three short regions
#: returned "Flight of work." and repeated "Yeah, you have." twice: words assembled across
#: audio seconds apart in the asset.
#:
#: A short silence gives the model the boundary it would have had, at a cost of a fraction of
#: a second of budget per span rather than the whole original gap. Deliberately much shorter
#: than the ~0.3 s a VAD needs to split a turn — the point is to interrupt the acoustic flow,
#: not to reproduce the pause.
DEFAULT_SEAM_SECONDS: Final = 0.25

#: Seconds of batch — speech PLUS seams — packed against Whisper's 30 s window.
#:
#: Batching exists because a window that is mostly SILENCE makes Whisper loop, and a short
#: speech region padded out to a length floor is exactly that. Measured on the parity clip,
#: with the same audio and the same code, only the window geometry differing:
#:
#: | window                                   | cues |
#: |------------------------------------------|-----:|
#: | 31.359–36.360 (a 1.0 s region padded to 5 s)  | **60** |
#: | 26.359–41.360 (the same region padded to 15 s)| **138** |
#: | 1.339–59.985 (all speech, natural gaps)  | 21 |
#:
#: Padding harder made it worse, which is what rules out "the window is too short" and
#: points at density instead. Concatenating spans drops the silence between them, so the
#: decoder sees speech for most of its window — m2cv6 does the same thing and logs
#: ``combined=26.4s``, a sum of speech rather than a time span.
#:
#: 28 s rather than 30 leaves room for the batch not to be cut mid-word by the encoder
#: boundary, and matches m2cv6's ``target=28s``.
DEFAULT_BATCH_BUDGET_SECONDS: Final = 28.0


def plan_batches(
    spans: Sequence[tuple[float, float]],
    *,
    budget_seconds: float = DEFAULT_BATCH_BUDGET_SECONDS,
    seam_seconds: float = DEFAULT_SEAM_SECONDS,
) -> list[list[BatchedSpan]]:
    """Pack spans into batches whose audio — speech plus seams — fits ``budget_seconds``.

    Greedy and order-preserving: spans are consumed in time order and a batch closes when
    the next span would overflow it. Order matters beyond tidiness — Whisper conditions on
    what it has already decoded, so keeping a programme's speech in sequence gives it the
    context it would have had, whereas a bin-packing shuffle would hand it a montage.

    The budget counts the SEAMS as well as the speech, so a batch can never exceed the
    encoder's window however many spans it packs.

    A span longer than the budget gets a batch of its own rather than being split: it is
    already dense enough not to need batching, and the chunk planner handles its length.
    """
    if budget_seconds <= 0:
        raise ValueError(f"budget must be positive, got {budget_seconds}")
    if seam_seconds < 0:
        raise ValueError(f"seam must not be negative, got {seam_seconds}")
    batches: list[list[BatchedSpan]] = []
    current: list[BatchedSpan] = []
    used = 0.0
    for index, (start, end) in enumerate(spans):
        duration = end - start
        if duration <= 0:
            continue
        seam = seam_seconds if current else 0.0
        if current and used + seam + duration > budget_seconds:
            batches.append(current)
            current = []
            used = 0.0
            seam = 0.0
        current.append(
            BatchedSpan(
                index=index,
                start_seconds=start,
                end_seconds=end,
                offset_seconds=used + seam,
            )
        )
        used += seam + duration
    if current:
        batches.append(current)
    return batches


def rebase_batch_cues(
    cues: Sequence[dict[str, Any]], batch: Sequence[BatchedSpan]
) -> list[dict[str, Any]]:
    """Map cues from batch time back to asset time, one span at a time.

    A cue belongs to the span containing its START. Its end is clamped to that span, because
    a cue running past a span boundary has run into audio that is not adjacent in the asset —
    letting it through would place a cue across a gap the batch removed, which is the one way
    concatenation can corrupt a timeline rather than merely shorten it.

    **A cue starting INSIDE a seam belongs to the span after it**, with its start moved to that
    span's first instant. Whisper stamps a cue's start at the previous cue's end, and the
    previous cue routinely ends in the silence the seam inserted, so the next utterance's start
    token lands in the seam while every word it carries was spoken in the following span.
    Dropping it deleted real speech: measured on AMI ES2003a,
    ``<15.00> And you're going to be the user interface designer.<19.00>`` against a seam of
    14.87-15.12 s, so the whole sentence vanished from a run that reported success; across ten
    AMI meetings the first 6 s after a seam lost words at +7.1 pp above m2cv6, against +1.9 pp
    everywhere else. A cue that lies wholly inside the seam still has no audio behind it and
    is still dropped — moving its start past its end leaves nothing, which the length check
    below already refuses.

    A cue starting beyond every span lies in the encoder's zero padding and is dropped, the
    same judgement ``_clamped_cue`` makes for an unbatched chunk. That is also why the
    boundary is half-open with no special case for the batch's final instant: every cue
    reaching this function came through ``cues_from_tokens``, which already dropped anything
    starting at or after the audio's end, so a cue whose start equals the batch length cannot
    occur. Inventing a zero-length home for it would be dead code that reads as a real rule.
    """
    rebased: list[dict[str, Any]] = []
    for cue in cues:
        cue_start = cue["start"]
        span = _span_at(batch, cue_start)
        if span is None:
            span = _span_after_seam(batch, cue_start)
            if span is None:
                continue
            cue_start = span.offset_seconds
        shift = span.start_seconds - span.offset_seconds
        start = cue_start + shift
        end = min(cue["end"] + shift, span.end_seconds)
        if end <= start:
            continue
        rebased.append({**cue, "start": start, "end": end})
    rebased.sort(key=lambda cue: (cue["start"], cue["end"]))
    return rebased


def _span_after_seam(batch: Sequence[BatchedSpan], moment: float) -> BatchedSpan | None:
    """The span that begins right after the seam holding ``moment``, or None past the last.

    Only a moment BETWEEN two spans is in a seam. One after the final span is padding, and one
    before the first cannot occur: the first span sits at offset 0.
    """
    for previous, following in zip(batch, batch[1:], strict=False):
        if previous.offset_seconds + previous.duration_seconds <= moment < following.offset_seconds:
            return following
    return None


def _span_at(batch: Sequence[BatchedSpan], moment: float) -> BatchedSpan | None:
    """The span whose half-open batch-time range holds ``moment``, or None for padding.

    Half-open matters at a seam: a cue starting exactly at span 0's end belongs to span 1,
    which begins at that instant, and the in-order scan gives that answer.
    """
    for span in batch:
        if span.offset_seconds <= moment < span.offset_seconds + span.duration_seconds:
            return span
    return None


def words_from_tokens(
    token_ids: Sequence[int],
    token_logprobs: Sequence[float],
    tokens: Any,
) -> list[dict[str, Any]]:
    """Group a token run into words, each with its own probability.

    m2cv6 publishes a per-word ``probability`` (``transcribe.py``: ``round(w.probability, 3)``)
    and derives every sentence's ``confidence`` from the mean of them. Both fields were 0.0 in
    every document this pipeline produced, because nothing upstream ever computed them — the
    decoder had the numbers and threw them away one frame after using them for the chunk mean.

    **A word boundary is a property of the token's first BYTE, not of decoded text.** In
    Whisper's BPE alphabet a token that begins a new word starts with 0x20; once a run of
    tokens has been decoded together that information is gone. So this walks tokens, asks
    each for its raw bytes, and starts a new word whenever the bytes begin with a space.

    The probability is ``exp(mean token logprob)`` over the word's own tokens, which is what
    faster-whisper reports as ``Word.probability`` and therefore what m2cv6 is comparing
    against — a per-token geometric mean, not a sum and not the chunk's mean.

    ``token_logprobs`` is positional against ``token_ids``. A short list is not padded: it
    means the decoder and this function disagree about what was generated, and inventing a
    probability for the remainder would put a confident-looking number on a word nobody
    scored.
    """
    if len(token_logprobs) != len(token_ids):
        raise ValueError(
            f"token_logprobs has {len(token_logprobs)} entries for {len(token_ids)} tokens; "
            "they are positional, so a mismatch means the two came from different decodes."
        )

    words: list[dict[str, Any]] = []
    buffer = bytearray()
    scores: list[float] = []

    def flush() -> None:
        if not buffer and not scores:
            return
        text = buffer.decode("utf-8", errors="replace").strip()
        if text and scores:
            words.append(
                {
                    "word": text,
                    "probability": round(math.exp(sum(scores) / len(scores)), 6),
                }
            )
        buffer.clear()
        scores.clear()

    for token_id, logprob in zip(token_ids, token_logprobs, strict=True):
        raw = tokens.token_bytes(int(token_id))
        if not raw:
            # A timestamp or special token: it belongs to no word, and it must not be
            # scored into the neighbouring one.
            continue
        if raw.startswith(b" ") and buffer:
            flush()
        buffer.extend(raw)
        scores.append(float(logprob))

    flush()
    return words


def cues_from_tokens(
    token_ids: list[int],
    tokens: Any,
    *,
    chunk: Chunk,
    token_logprobs: Sequence[float] | None = None,
) -> list[dict[str, Any]]:
    """Split one chunk's token stream into timestamped cues, in ASSET time.

    Whisper interleaves timestamp tokens with text as ``<|start|> text <|end|>``
    triples. This walks that structure and rebases each pair by the chunk's offset, so
    what comes out is asset-relative and the caller does no arithmetic.

    Cues are CLAMPED to the chunk's real audio end. The encoder input is zero-padded to
    30 s, and Whisper will occasionally emit a timestamp out in the padding; those cues
    describe silence that is not part of the asset. A cue starting at or after the real
    end is dropped, and one merely ending late is truncated.

    TEXT EMITTED BEFORE THE FIRST TIMESTAMP is kept, attributed to the chunk's start.
    Whisper normally opens with a timestamp token, but nothing in the decode loop forces
    it to: text is suppressed at the first position only when the timestamp mass beats the
    best text token, so the model is free to start with a word. This function used to
    discard those tokens — ``text_ids`` was only appended to once ``pending_start`` was
    set — which threw away decoded speech leaving no trace of having done so. Whether that
    path is what loses the first seconds of each window on the diarization clip is not
    established; discarding transcribed text silently is wrong either way.

    ``token_logprobs`` is positional against ``token_ids``. When supplied, each cue also
    carries ``words``: ``[{word, probability}]`` for the tokens inside it, which is what
    m2cv6 publishes per word and averages into each sentence's ``confidence``. Omitting it
    yields cues with no ``words`` key rather than words with a guessed probability.
    """
    if token_logprobs is not None and len(token_logprobs) != len(token_ids):
        raise ValueError(
            f"token_logprobs has {len(token_logprobs)} entries for {len(token_ids)} tokens"
        )

    cues: list[dict[str, Any]] = []
    pending_start: float | None = None
    text_ids: list[int] = []
    text_scores: list[float] = []

    def emit(start: float, end: float) -> None:
        """Close the open cue over the buffered tokens, if it has any text."""
        text = tokens.decode(text_ids).strip()
        if not text:
            return
        cue = _clamped_cue(start=start, end=end, text=text, chunk=chunk)
        if cue is None:
            return
        if token_logprobs is not None:
            cue["words"] = words_from_tokens(text_ids, text_scores, tokens)
        cues.append(cue)

    for index, token_id in enumerate(token_ids):
        if not tokens.is_timestamp(token_id):
            # Collected whether or not a cue is open. Before the first timestamp there is
            # no start to attribute text to yet, so it accumulates and the timestamp that
            # arrives next closes it against the chunk start.
            text_ids.append(token_id)
            if token_logprobs is not None:
                text_scores.append(float(token_logprobs[index]))
            continue

        stamp = tokens.timestamp_seconds(token_id)
        if pending_start is None:
            emit(chunk.start_seconds, chunk.start_seconds + stamp)
            pending_start = stamp
            text_ids = []
            text_scores = []
            continue

        emit(chunk.start_seconds + pending_start, chunk.start_seconds + stamp)
        # Whisper reuses a closing timestamp as the next cue's opening one, so the
        # stamp that ends this cue starts the next. Resetting to None instead would
        # drop every second cue.
        pending_start = stamp
        text_ids = []
        text_scores = []

    # An unclosed final cue: the model ran out of tokens before emitting its closing
    # timestamp. Kept, bounded by the chunk end, rather than discarded — dropping it
    # silently loses the last line of every chunk that hits the token budget.
    if pending_start is not None and text_ids:
        emit(chunk.start_seconds + pending_start, chunk.end_seconds)
    return cues


def _clamped_cue(*, start: float, end: float, text: str, chunk: Chunk) -> dict[str, Any] | None:
    """Build a cue clamped to the chunk's real audio, or None if it lies in the pad."""
    if start >= chunk.end_seconds:
        return None
    return {
        "start": max(0.0, start),
        "end": min(max(end, start), chunk.end_seconds),
        "text": text,
    }


def compression_ratio(text: str) -> float:
    """Ratio of raw to zlib-compressed length — the repetition/loop signal.

    High means repetitive. Whisper's own long-form decoder uses this to detect the
    failure mode where the model emits one phrase forever with plausible timestamps,
    which sung audio triggers far more often than speech.

    Empty text returns 0.0 rather than dividing by zero: no text is not repetitive
    text, and a NaN here would propagate into the quality block the caller filters on.
    """
    if not text:
        return 0.0
    encoded = text.encode("utf-8")
    compressed = zlib.compress(encoded, level=9)
    if not compressed:
        return 0.0
    return len(encoded) / len(compressed)


def text_of_tokens(token_ids: Sequence[int], tokens: Any) -> str:
    """The decoded TEXT of a token run, timestamps and special tokens dropped.

    For the compression-ratio test, which measures repetition in what a reader would see.
    Leaving the timestamps in would compress a run of near-identical ``<|x.xx|>`` tags
    alongside the words and inflate the ratio for every chunk equally.

    A function of the tokenizer rather than a method on the runner because the ratio test is
    pure text handling that wants testing without a model behind it — and because the decode
    loop already has the tokenizer to hand.
    """
    cut = int(tokens.eos_id)
    return tokens.decode([int(t) for t in token_ids if int(t) < cut]).strip()


def fallback_verdict(
    *,
    text: str,
    avg_logprob: float | None,
    compression_threshold: float = COMPRESSION_RATIO_LOOP_THRESHOLD,
    logprob_threshold: float = LOG_PROB_FALLBACK_THRESHOLD,
) -> dict[str, Any]:
    """Should this decode attempt be retried, and on which ground.

    openai/whisper's two fallback conditions, and only those two: text repetitive enough to
    be a loop, or a sequence the model itself scores as too unlikely. Returned as a record
    rather than a bare bool because the REASON is what makes a fallback readable in a log —
    "retried because the ratio hit 32.87" and "retried because the mean logprob was -1.4"
    are different failures with different remedies.

    ``repetitive`` is reported separately from ``retry`` because the two are used at
    different moments: ``retry`` decides whether to try again, and ``repetitive`` decides
    which attempt to settle for once the ladder is exhausted — upstream prefers an attempt
    that at least was not a loop, even if another scored higher.

    A missing ``avg_logprob`` cannot fail the logprob test. None means the decoder did not
    report one, and treating an absent measurement as a bad one would put every chunk on the
    ladder the moment that reporting broke.
    """
    ratio = compression_ratio(text)
    repetitive = ratio > compression_threshold
    unlikely = avg_logprob is not None and avg_logprob < logprob_threshold
    reasons = []
    if repetitive:
        reasons.append(f"compression ratio {ratio:.2f} > {compression_threshold}")
    if unlikely:
        reasons.append(f"mean logprob {avg_logprob:.3f} < {logprob_threshold}")
    return {
        "retry": repetitive or unlikely,
        "repetitive": repetitive,
        "unlikely": unlikely,
        "compressionRatio": round(ratio, 6),
        "reason": "; ".join(reasons),
    }


def quality_signals(
    *,
    text: str,
    avg_logprob: float | None,
    no_speech_prob: float | None,
) -> dict[str, Any]:
    """The quality block B5's AC requires, plus the loop verdict.

    ``score`` maps mean token log-probability into [0, 1] by ``exp``, which is just the
    per-token geometric-mean probability — a number with a meaning rather than a scaled
    heuristic. It is None when the decoder did not report logprobs, and None is
    published as-is: a missing measurement must not be rendered as a low score, because
    a consumer thresholding on it cannot tell the two apart.
    """
    ratio = compression_ratio(text)
    score = None
    if avg_logprob is not None:
        import math  # noqa: PLC0415 — only needed on this path

        score = round(math.exp(avg_logprob), 6)
    return {
        "score": score,
        "avgLogprob": None if avg_logprob is None else round(avg_logprob, 6),
        "noSpeechProb": None if no_speech_prob is None else round(no_speech_prob, 6),
        "compressionRatio": round(ratio, 6),
        "probableLoop": ratio > COMPRESSION_RATIO_LOOP_THRESHOLD,
    }

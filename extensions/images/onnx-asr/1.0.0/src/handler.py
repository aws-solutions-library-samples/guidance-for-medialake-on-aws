"""Whisper ONNX transcription runner.

Reads a 16 kHz mono WAV from S3, transcribes it in 30-second chunks that advance to the end
of the last utterance rather than by a fixed stride, and returns a
``TranscriptionResult``-shaped document: text, language, timestamped segments, duration, and
a quality block.

WHY THE CHUNKS ADVANCE DYNAMICALLY

A fixed stride with an overlap has to decide which chunk owns an utterance that straddles
the seam, and the rule this image used answered "the earlier one" while the decoder answered
"the later one" — so the utterance was dropped by both. Measured on the 608-second reference
asset: 55 of 575 words missing, two whole utterances gone, and the chunk that began
mid-utterance returned 25 seconds of text with no capitals and no punctuation, which then
defeated sentence segmentation downstream. ``segments.advance_after_chunk`` carries the
reasoning and the fix, which is the algorithm openai/whisper itself uses.

WHY THE GRAPH'S INPUT NAMES ARE DISCOVERED RATHER THAN HARDCODED

The merged decoder's signature is an EXPORT DETAIL, not part of Whisper. Optimum has
changed it across versions (``past_key_values.0.decoder.key`` vs
``past_key_values.0.self.key``; ``use_cache_branch`` present or absent), and a runner
with the names baked in fails on a re-pin with an ORT error naming a tensor rather than
naming the mismatch. So the shapes come from ``config.json``'s reviewed dimensions and
the NAMES come from ``session.get_inputs()`` at load. When the export changes, this
either adapts or says exactly which input it could not classify.

WHAT THE DECODE LOOP IS AND IS NOT

Beam search IS implemented (``beamSize``), and it DEFAULTS TO 1 — greedy — for a measured
operational reason rather than a missing feature.

Media2Cloud V6 runs ``asr_cfg.beam_size = 2``. It can afford to because it never decodes a
whole asset in one Lambda: its ``Map transcribe processing`` fans out over 6-minute dynamic
chunks at ``MaxConcurrency: 40``, so each invocation decodes minutes of speech. This image
is handed the WHOLE asset. Measured on the 608-second corpus asset: ~684 s of a 900 s
Lambda wall at beam 1. Beam 2 roughly doubles the decoder passes and would exceed the wall,
so raising the default is gated on the per-chunk fan-out (a known gap), not on this loop.

Greedy is also the honest baseline for B5's WER number — a beam-4 figure would flatter the
baseline that the MM-ALT gate has to beat, and the gate is only meaningful if both
sides are measured the same way.

The temperature-fallback ladder openai/whisper uses on a failed chunk remains absent, and
that is a deliberate difference: what this does instead is REPORT the failure through
``probableLoop`` and the quality score rather than silently retrying, so a bad region is
visible in the data.

"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final

import numpy as np

try:  # pragma: no cover - import shape differs between the image and the tests
    import asr_assets
    import audio_io
    import mel as mel_mod
    import segments as seg_mod
    from tokens import WhisperTokens
except ImportError:  # pragma: no cover
    from . import asr_assets, audio_io  # type: ignore[no-redef]
    from . import mel as mel_mod  # type: ignore[no-redef]
    from . import segments as seg_mod  # type: ignore[no-redef]
    from .tokens import WhisperTokens  # type: ignore[no-redef]

logger = logging.getLogger(__name__)
# The level goes on THIS logger, not through basicConfig.
#
# This used to read `if not logger.handlers: logging.basicConfig(level=INFO)`, which never
# worked in Lambda and is why this container was silent for its whole life — its CloudWatch
# stream held onnxruntime's cpuinfo warnings and a REPORT line, nothing about its own
# decoding. Two mistakes compounding: the guard tests the handlers on THIS module's logger,
# which are always empty so the branch always ran, and `basicConfig` is a documented no-op
# once the root logger already has a handler — which it does, because the Lambda bootstrap
# installs one before user code imports. So the level was never raised off the root's
# default WARNING and every `logger.info` was discarded.
#
# Setting the level here is enough and is the reliable form: a logger's own level gates its
# records, ancestor levels do not, and Lambda's root handler emits whatever reaches it. The
# basicConfig fallback stays for running outside Lambda, where root has no handler at all.
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO").upper())
if not logging.getLogger().handlers:  # pragma: no cover
    logging.basicConfig(level=logging.INFO)

#: Fallback only. The model this image runs is chosen by the FUNCTION it is deployed behind —
#: ``AUDIO_MODEL_ID`` and the bundle digests come from
#: the lambda-container driver — so hardcoding a name here made
#: ``provenance.model`` a claim about the code rather than about the run. It was wrong on the
#: parity path specifically: ``<prefix>-<env>-audio-whisper-large-v3-turbo-onnx`` loads
#: ``whisper-large-v3-turbo-onnx`` and every transcript it produced was labelled
#: ``whisper-small-onnx``, which is the one field an operator would trust to tell the two
#: apart. The constant survives as the value for a bare `python handler.py` outside Lambda.
DEFAULT_MODEL_ID: Final = "whisper-small-onnx"
RESULT_SCHEMA: Final = "audio.transcription-result.v1"

#: Fallback ceiling on decoder steps when the generation config does not say. Whisper's
#: own limit is ``max_length`` (448 = ``max_target_positions``), and that limit counts the
#: PROMPT TOO — exceeding it does not truncate, it fails: the positional embedding runs
#: out and the graph dies with a Reshape error inside ``optimum::if`` naming a
#: self-attention node, which says nothing about the real cause. Measured: a 3-token prompt
#: plus 448 generated tokens failed on call ~447. So the real cap is computed per chunk as
#: ``max_length - len(prompt)`` and this is only the floor for a config that omits it.
MAX_DECODE_STEPS: Final = 448

#: m2cv6's ``asr_cfg.beam_size``. NOT the default here — see the module docstring: it fans
#: out over 6-minute chunks and this image decodes whole assets, so beam 2 would exceed the
#: Lambda wall on a 10-minute asset.
M2CV6_BEAM_SIZE: Final = 2

#: Greedy. The default, and the only width that leaves a 608 s asset inside the wall.
DEFAULT_BEAM_SIZE: Final = 1

#: m2cv6 validates ``beam_size`` in 1..5; restated so a caller is told the same limit here.
MAX_BEAM_SIZE: Final = 5

#: Hypotheses drawn per fallback temperature, then ranked by mean logprob. openai/whisper's
#: ``best_of`` default, which faster-whisper inherits and m2cv6 therefore runs.
#:
#: This is what a sampled attempt needs to be worth comparing against the beam result it might
#: replace. With ONE sample the ladder measurably lost either way it settled — 0.2221 ranking by
#: score, 0.2570 keeping the beam — against a 0.1863-0.2362 baseline. All five rows go through
#: the graph together (see :meth:`WhisperRunner._decode_sampled`), so five hypotheses cost one
#: forward pass per step rather than five.
DEFAULT_BEST_OF: Final = 5

#: Seconds the fallback ladder leaves for the rest of the request before declining another
#: rung — the remaining chunks of the batch, the response assembly, and the margin between
#: this Lambda's ceiling and the deadline its CALLER is actually keeping.
#:
#: Not a guess, and not the obvious number either. The ladder's first live run failed the
#: pipeline: two windows were still 'processing' at 775.7 s against the transcribe node's
#: 780 s wait budget. The trap is that this function's own ceiling is 900 s, so a reserve
#: sized against the runtime's clock lets the ladder keep working until ~810 s — finishing
#: correctly, and 30 s after the only caller stopped listening. The gap that matters is
#: 900 - 780 = 120 s, and 150 s covers it with room for the response.
FALLBACK_RESERVE_SECONDS: Final = 150.0

#: The share of an invocation's time the fallback ladder may consume, across ALL of its chunks.
#:
#: The per-rung reserve above bounds ONE rung against the clock; it does not bound how many
#: chunks each spend rungs. Measured, that gap failed the pipeline twice more: a 120-second
#: window has ~3 chunks that fail the compression test, five rungs each at 41-74 s is ~750 s of
#: extra work on top of a 400-700 s base decode, and windows sat at 835-837 s against the
#: caller's 840 s budget. Narrowing the window to 90 s did not fix it, because what varies is
#: the speech density inside the window, not its wall width.
#:
#: So the ladder gets a fixed slice of the invocation and no more. The consequence is
#: deliberate and worth stating: on the most expensive windows the ladder will not run at all,
#: which is the right trade — those are exactly the windows where the caller is about to give up
#: on a job that is still running, and a bounded transcript with a runaway in it beats no
#: transcript.
FALLBACK_TIME_SHARE: Final = 0.25

#: Exponent on hypothesis length when scoring a finished beam. 1.0 is faster-whisper's
#: default (``length_penalty``), which is what m2cv6 gets by not overriding it. Without any
#: normalisation, beam search systematically prefers the SHORTEST hypothesis, because every
#: additional token adds a negative logprob — it would truncate cues rather than improve
#: them.
BEAM_LENGTH_PENALTY: Final = 1.0

#: Width, in TOKENS, of the repetition ban's n-gram. Zero disables the ban.
#:
#: This is the guard the temperature ladder was supposed to be and measurably was not. The
#: failure it addresses is a decode that re-emits the same phrase until the step budget runs
#: out: 447 words of "be able to be able" in the worst measured run, which cost 0.0927 docWER
#: (0.2865 against 0.1938 for the same transcript with the span removed). Sampling cannot fix
#: that — five draws from a degenerate distribution over sung audio are five degenerate
#: hypotheses, all of which fail the compression test, so the settle rule correctly keeps the
#: beam result and the runaway with it. A ban acts where the loop is GENERATED instead.
#:
#: Four tokens is roughly two or three words of Whisper BPE. It is small enough to catch a
#: short cycle quickly — the measured runaway cycles on three tokens — and any longer cycle
#: contains repeating 4-grams too, so one width covers both.
REPEAT_NGRAM_SIZE: Final = 4

#: How many times one n-gram may occur before the token that would complete it again is
#: banned. **This is not openai/whisper's or HuggingFace's parameter**, which is this with the
#: value 1, and 1 would be wrong here.
#:
#: Natural speech and especially song repeat themselves on purpose. "no, no, no, no" and a
#: chorus line sung twice are both real, and a ban at the first repeat deletes them — it would
#: trade a rare catastrophic error for a frequent small one. Two occurrences of the n-gram is
#: three passes over the phrase, which bounds the runaway near m2cv6's own behaviour (its worst
#: stutter is 28 words, against our 447) while leaving an honest repeat intact. For the cycle
#: that produced the 447 words — three tokens long — the bound is nine tokens.
#:
#: The scope limits the damage further: the count is per CHUNK, over that chunk's generated
#: tokens only, so a phrase repeated across an episode — or across cue boundaries in different
#: chunks — is untouched. Only three occurrences inside one ~30 s chunk are refused.
REPEAT_NGRAM_MAX_OCCURRENCES: Final = 2

_ENCODER: Final = "encoder_model_int8.onnx"
_DECODER: Final = "decoder_model_merged_int8.onnx"


def banned_repeat_tokens(
    text_tokens: Sequence[int], *, size: int, max_occurrences: int
) -> set[int]:
    """Tokens that would push an n-gram past ``max_occurrences`` occurrences.

    The context is the last ``size - 1`` tokens. Every n-gram in the history that STARTS with
    that same context contributes one occurrence for the token that completed it, and a token
    at or above the limit is returned for banning.

    ``max_occurrences=1`` makes this exactly HuggingFace's ``NoRepeatNGramLogitsProcessor``,
    which is the reference implementation this generalises rather than replaces — see
    :data:`REPEAT_NGRAM_MAX_OCCURRENCES` for why the shipped default is 2.

    **Stateless by construction, and that is load-bearing.** One :class:`LogitsRules` instance
    is shared by every beam of a beam search, so a table maintained across calls would count
    one hypothesis's n-grams against another's and ban tokens a beam never emitted. Rebuilding
    from the caller's own token list each step is O(len) against a decoder pass that costs
    milliseconds, and it cannot get that wrong.

    Args:
        text_tokens: The hypothesis's TEXT tokens, in order, timestamps already removed.
        size: The n-gram width. Below 2 there is no context and the ban is off.
        max_occurrences: Occurrences permitted before the completing token is banned.

    Returns:
        The token ids to mask. Empty whenever the history is shorter than one context.
    """
    if size < 2 or max_occurrences < 1 or len(text_tokens) < size:
        return set()
    context = tuple(text_tokens[-(size - 1) :])
    counts: dict[int, int] = {}
    for start in range(len(text_tokens) - size + 1):
        if tuple(text_tokens[start : start + size - 1]) == context:
            completing = text_tokens[start + size - 1]
            counts[completing] = counts.get(completing, 0) + 1
    return {token for token, count in counts.items() if count >= max_occurrences}


def repeat_ngram_settings(env: Mapping[str, str] | None = None) -> tuple[int, int]:
    """Resolve ``(size, max_occurrences)`` for the repetition ban.

    The defaults are the module constants; ``ASR_REPEAT_NGRAM_SIZE`` and
    ``ASR_REPEAT_NGRAM_MAX`` override them. The override exists because measuring this needs
    an A/B on the SAME image: without it, every candidate setting costs a container rebuild
    and a Lambda repoint — 15 minutes and a new digest to disprove one number. With it, an
    ``update-function-configuration`` is enough. CDK does not set either variable, so what
    ships is the constant.

    A value that is not a non-negative integer is ignored rather than raising: this runs at
    session construction, and a typo in an operator's env must not take the transcriber down.
    Size 0 disables the ban, which is the setting a baseline measurement needs.
    """
    source = os.environ if env is None else env
    size = REPEAT_NGRAM_SIZE
    occurrences = REPEAT_NGRAM_MAX_OCCURRENCES
    raw_size = source.get("ASR_REPEAT_NGRAM_SIZE")
    if raw_size:
        try:
            parsed = int(raw_size)
        except ValueError:
            logger.warning("ignoring ASR_REPEAT_NGRAM_SIZE=%r: not an integer", raw_size)
        else:
            if parsed >= 0:
                size = parsed
            else:
                logger.warning("ignoring ASR_REPEAT_NGRAM_SIZE=%r: negative", raw_size)
    raw_max = source.get("ASR_REPEAT_NGRAM_MAX")
    if raw_max:
        try:
            parsed_max = int(raw_max)
        except ValueError:
            logger.warning("ignoring ASR_REPEAT_NGRAM_MAX=%r: not an integer", raw_max)
        else:
            if parsed_max >= 1:
                occurrences = parsed_max
            else:
                logger.warning("ignoring ASR_REPEAT_NGRAM_MAX=%r: below 1", raw_max)
    return size, occurrences


class LogitsRules:
    """Whisper's decoding constraints, without which the model does not emit cues.

    NONE OF THIS IS OPTIONAL, and all of it was learned by running the real graph.

    **Suppression.** Given the prompt ``<|sot|> <|en|> <|transcribe|>``, the model's
    highest-probability next token is ``<|notimestamps|>`` (50363). Not appending that
    token to the prompt — which the earlier implementation was careful to do — achieves
    nothing, because the model simply chooses it, and every cue boundary disappears with
    it. Measured: 200 tokens of text and exactly ONE timestamp. So the token has to be
    SUPPRESSED, along with the 88 entries in ``generation_config.suppress_tokens`` (which
    remove non-speech artefacts) and ``begin_suppress_tokens`` at the first position
    (which stops the model opening with a space or an immediate EOS).

    **Timestamp pairing and monotonicity.** Whisper emits cues as ``<|t0|> text <|t1|>``,
    and nothing in the graph enforces that shape. Without the rules the model emits one
    opening timestamp and then text until the step budget runs out — which is what
    produced the observed 200-token repetition loop with no closing bound. So: timestamps
    must not decrease, three in a row is impossible, and after a completed pair the next
    token must open a new cue or end the sequence.

    **The sum-probability rule.** The one that actually closes cues. If the total
    probability mass over ALL timestamp tokens exceeds the best single text token's, a
    timestamp is forced. Whisper's own decoder does this, and without it a fluent model
    keeps preferring the next plausible word over ending the segment — which is precisely
    the failure mode that looks like a loop on sung audio.

    **The repetition ban.** The rule above is necessary and not sufficient: on degenerate
    audio the looping word's probability stays above the timestamp mass indefinitely, and the
    decode spends its whole step budget on one phrase. So an n-gram the hypothesis has
    already produced ``REPEAT_NGRAM_MAX_OCCURRENCES`` times cannot be completed again, which
    weakens the best text token enough for the sum-probability rule to fire and close the cue.
    See :func:`banned_repeat_tokens`; unlike the rest of this class it is a deviation from
    both Whisper and m2cv6, neither of which guards this at all.
    """

    def __init__(
        self,
        tokens: WhisperTokens,
        generation_config: dict[str, Any],
        *,
        repeat_ngram_size: int = REPEAT_NGRAM_SIZE,
        repeat_ngram_max_occurrences: int = REPEAT_NGRAM_MAX_OCCURRENCES,
    ) -> None:
        self._tokens = tokens
        self._repeat_size = repeat_ngram_size
        self._repeat_max = repeat_ngram_max_occurrences
        #: Monotonic, and deliberately NOT per hypothesis. The question these answer is "how
        #: often did the ban fire", which is a property of the decode as a whole; a beam search
        #: sharing one instance should contribute every beam's maskings to that total. Callers
        #: read a DELTA across a chunk (see :func:`transcribe_file`), so the fact that this
        #: object outlives a warm invocation does not matter.
        #:
        #: This exists because the ban's cost was first attributed from transcript diffs, and
        #: that attribution was WRONG — the difference turned out to be container-to-container
        #: variation in the ONNX decode, not the ban firing at all. A mechanism whose activity
        #: can only be inferred will be mis-attributed sooner or later.
        self.repeat_ban_steps = 0
        self.repeat_ban_tokens = 0
        #: Steps where the ban masked the token the decoder was ABOUT TO TAKE.
        #:
        #: This is the number that matters, and the first version of this instrumentation did not
        #: have it. Measured on a 90-second window of ordinary dialogue: 116 firings, 351 tokens
        #: masked — and a transcript byte-identical to the same window decoded with the ban
        #: disabled. The ban fires constantly and almost never BITES, because the n-grams it
        #: masks are continuations the model was not going to choose. Counting firings therefore
        #: overstates the mechanism's reach by two orders of magnitude, which is exactly the
        #: mistake that made the ban look expensive on clean audio.
        #:
        #: For a beam search this is an approximation: it compares against the top-1 of the row,
        #: while a width-2 search would also have considered the runner-up.
        self.repeat_ban_bites = 0
        suppress = set(generation_config.get("suppress_tokens") or [])
        # We want timestamps, so the token that turns them off is suppressed with the rest
        # rather than merely left out of the prompt.
        if tokens.no_timestamps_id is not None:
            suppress.add(tokens.no_timestamps_id)
        self._suppress = np.array(sorted(suppress), dtype=np.int64)
        self._begin_suppress = np.array(
            sorted(set(generation_config.get("begin_suppress_tokens") or [])), dtype=np.int64
        )
        # Whisper refuses an opening timestamp later than ~1 s into the window; a late
        # first cue means the model has decided to skip audio it was given.
        self._max_initial_index = generation_config.get("max_initial_timestamp_index")

    def apply(self, logits: np.ndarray, generated: list[int]) -> np.ndarray:
        """Mask ``logits`` in place-safe fashion and return them."""
        logits = logits.astype(np.float64, copy=True)
        if self._suppress.size:
            logits[self._suppress] = -np.inf
        if not generated and self._begin_suppress.size:
            logits[self._begin_suppress] = -np.inf

        begin = self._tokens.timestamp_begin
        last_was_ts = bool(generated) and generated[-1] >= begin
        # A MISSING penultimate token counts as a timestamp, matching upstream Whisper's
        # `len(seq) < 2 or seq[-2] >= timestamp_begin`.
        #
        # This read `len(generated) > 1 and ...`, treating "there is no penultimate" as
        # False, and it cost the first cue of every decode window. Whisper's grammar is
        # `<|start|> text… <|end|>`, so after the opening `<|0.00|>` the next token must be
        # TEXT. With the guard False the else branch ran instead and blocked all text,
        # forcing a second timestamp immediately: the model had no choice but to emit an
        # empty `<|0.00|>`–`<|X|>` pair, which carries no text and is correctly dropped, so
        # the transcript simply began at X.
        #
        # Measured on the diarization clip before the fix: every span opened with a silent
        # gap of 3.840 s, 3.860 s, 6.120 s, and one span produced no cues at all. It is
        # deterministic, and independent of window length and zero-padding — a 13 s span and
        # a completely full 30 s chunk both skipped exactly 3.840 s, which is what ruled out
        # the padding and window-geometry explanations this document chased first.
        penultimate_was_ts = len(generated) < 2 or generated[-2] >= begin

        if last_was_ts:
            if penultimate_was_ts:
                # Either the opening timestamp of the whole window, or the `<|end|><|start|>`
                # pair Whisper emits between cues. Both mean text comes next, so no third
                # timestamp is allowed.
                logits[begin:] = -np.inf
            else:
                # A single timestamp after text: it CLOSED a cue. What follows is the timestamp
                # that opens the next cue, or the end of the sequence — never text.
                #
                # EOS STAYS LEGAL, exactly as in openai/whisper's ApplyTimestampRules
                # (`logits[:eot] = -inf`) and CTranslate2's port, which m2cv6 runs. This used to
                # block EOS as well, and that one mask was a measured defect: `text <|t|> EOS` is
                # how Whisper says "no more speech", so with it refused the model was made to
                # open a cue it had nothing to put in, and filled it — "Okay. Okay. Okay." over
                # the zero padding, zero-length cues stacked on one timestamp. On 909 s of AMI
                # (IS1007a) 17 of 34 chunk decodes then failed the compression test at every
                # temperature, against 1 with EOS allowed, and every repetition-ban bite came
                # from these forced continuations (0 bites once EOS was legal).
                eos_logit = logits[self._tokens.eos_id]
                logits[:begin] = -np.inf
                logits[self._tokens.eos_id] = eos_logit

        # Monotonicity, openai/whisper's rule exactly: timestamps never decrease, and a CLOSING
        # timestamp is strictly later than the one that opened its cue ("force each segment to
        # have a nonzero length, to prevent infinite looping"). After a closing timestamp the
        # next cue may open at that same instant but not before it. This used to bound only a
        # closing timestamp, allow it to EQUAL the opening one, and put no floor at all on the
        # timestamp opening the next cue — which is what let a decode stack cue after
        # zero-length cue on one timestamp and loop there.
        emitted = [t for t in generated if t >= begin]
        if emitted:
            just_closed = last_was_ts and not penultimate_was_ts
            floor = emitted[-1] if just_closed else emitted[-1] + 1
            logits[begin:floor] = -np.inf

        if not generated and self._max_initial_index is not None:
            last_allowed = begin + int(self._max_initial_index)
            logits[last_allowed + 1 :] = -np.inf

        # The repetition ban, BEFORE the sum-probability rule, and the order is the whole
        # point. Masking the looping word does not by itself stop a loop — the model simply
        # takes its second choice and cycles on that instead. What stops it is that the rule
        # below then sees a distribution whose best TEXT token is much weaker, so the mass
        # already sitting on the timestamp tokens wins and the cue CLOSES. The ban does not
        # have to produce better text; it has to stop starving the one rule that can end the
        # segment. Applied after the grammar masks so a banned token cannot resurrect a
        # timestamp the grammar forbade.
        #
        # Timestamps are dropped from the history rather than counted. They are structure, not
        # language: with them in, a phrase re-emitted in the NEXT cue reads as a different
        # n-gram — `<|t|> <|t|> be able` never matches `to be able` — and the long runaways
        # span cue boundaries, which is exactly the case that would escape.
        #
        # EOS is never banned. It is below `timestamp_begin`, so it survives the text filter,
        # and masking it could leave a hypothesis with no way to terminate.
        if self._repeat_size >= 2 and generated:
            banned = banned_repeat_tokens(
                [t for t in generated if t < begin],
                size=self._repeat_size,
                max_occurrences=self._repeat_max,
            )
            banned.discard(self._tokens.eos_id)
            if banned:
                # Read the argmax BEFORE masking: "the token this step would have taken was
                # banned" is the only definition of impact that does not require a second decode
                # to evaluate.
                would_have_taken = int(np.argmax(logits))
                logits[np.fromiter(banned, dtype=np.int64, count=len(banned))] = -np.inf
                self.repeat_ban_steps += 1
                self.repeat_ban_tokens += len(banned)
                if would_have_taken in banned:
                    self.repeat_ban_bites += 1

        # The sum-probability rule, applied AFTER every mask so it sees the real
        # distribution the model is choosing from.
        shifted = logits - np.max(logits)
        logprobs = shifted - np.log(np.exp(shifted).sum())
        timestamp_mass = float(np.exp(logprobs[begin:]).sum())
        best_text = float(np.max(np.exp(logprobs[:begin]))) if begin > 0 else 0.0
        if timestamp_mass > best_text:
            logits[:begin] = -np.inf

        return logits


class TranscriptionRequestError(ValueError):
    """The request is malformed."""


def resolve_max_input_seconds(env: Mapping[str, str] | None = None) -> float | None:
    """The per-model input ceiling from ``AUDIO_MAX_INPUT_SECONDS``, or ``None`` if unbounded.

    CDK writes this per model from ``AudioModel.max_input_duration_seconds`` — 300 s for
    ``whisper-large-v3-turbo-onnx``, 1200 s for ``whisper-small-onnx`` — with the recorded
    intent that "a job that cannot finish should be refused with a number, not killed at 15
    minutes with a truncated log". **Nothing read it.** The variable has been set on every audio
    function since the models domain shipped and the refusal it documents never once happened;
    an over-long job instead runs to the Lambda timeout and surfaces as ``ExternalJobFailed``
    with a log that ends mid-decode.

    Zero, absent, or unparseable means unbounded. Unparseable is deliberately not fatal: this
    resolves on the request path, and an operator's typo must not take transcription down.
    """
    raw = (os.environ if env is None else env).get("AUDIO_MAX_INPUT_SECONDS")
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        logger.warning("ignoring AUDIO_MAX_INPUT_SECONDS=%r: not a number", raw)
        return None
    return value if value > 0 else None


def refuse_over_long_input(content_seconds: float, ceiling: float | None) -> None:
    """Raise if there is more audio to decode than this model may accept.

    **The ceiling is against the CONTENT, not the file.** Every diarization request passes the
    whole asset's WAV plus the speech regions of ONE window, so a file-length check would refuse
    a 3070-second asset on a 90-second window and take the whole pipeline down with it. What the
    ceiling protects is decode time, and decode time follows the regions.
    """
    if ceiling is None or content_seconds <= ceiling:
        return
    raise TranscriptionRequestError(
        f"{content_seconds:.1f}s of audio to transcribe exceeds this model's "
        f"AUDIO_MAX_INPUT_SECONDS of {ceiling:.0f}s — split the input into windows "
        f"(the transcribe fan-out does this) or use a model with a longer ceiling"
    )


# =============================================================================
# Pure helpers — everything above the infrastructure edge is unit-tested.
# =============================================================================


def _seeded_rng(samples: np.ndarray, temperature: float) -> np.random.Generator:
    """A generator seeded from the AUDIO, so a fallback is random but not unrepeatable.

    This is the one deliberate departure from upstream, and it exists because the goal here
    is consistency as much as accuracy. openai/whisper seeds its sampler from global state,
    so two runs of the same asset can differ on any chunk that reached the ladder — and the
    nine-run measurement that motivated this work showed our variance already came from
    exactly those chunks. Deriving the seed from the chunk's own samples plus the attempt's
    temperature keeps the sampling that escapes the loop while making the escape a function
    of the input, so a re-run of one asset produces one answer.

    SHA-256 of the sample bytes rather than a cheap checksum: two different chunks colliding
    would silently make them share a trajectory, and audio blocks are far too similar to each
    other to trust a weak hash with that.
    """
    digest = hashlib.sha256(np.ascontiguousarray(samples).tobytes()).digest()
    seed = int.from_bytes(digest[:8], "big") ^ int(round(temperature * 1000))
    return np.random.default_rng(seed & 0xFFFFFFFFFFFFFFFF)


def _choose_token(
    logprobs: np.ndarray, *, temperature: float, rng: np.random.Generator | None
) -> int:
    """The argmax, or a temperature-scaled sample when a fallback attempt asked for one.

    Sampling divides the LOGPROBS by the temperature before renormalising, which is the same
    operation as dividing logits — the two differ by a constant that the renormalisation
    removes. Doing it here rather than at the logits keeps every masking rule ahead of it
    intact: a token the grammar forbade is at -inf and stays at probability zero whatever the
    temperature, which a naive rescale of raw logits would not guarantee.
    """
    if temperature <= 0.0 or rng is None:
        return int(np.argmax(logprobs))
    scaled = logprobs / temperature
    finite = np.isfinite(scaled)
    if not finite.any():
        return int(np.argmax(logprobs))
    shifted = np.where(finite, scaled - scaled[finite].max(), -np.inf)
    weights = np.exp(shifted)
    total = weights.sum()
    if not np.isfinite(total) or total <= 0.0:
        return int(np.argmax(logprobs))
    return int(rng.choice(len(weights), p=weights / total))


@dataclass(frozen=True)
class DecodeAttempt:
    """One pass of the fallback ladder, kept so the ladder can choose between attempts."""

    ids: list[int]
    mean_logprob: float
    token_scores: list[float]
    temperature: float
    compression_ratio: float
    repetitive: bool
    #: Wall clock this attempt took. The ladder needs it to decide whether another rung fits
    #: in the time left, which is the difference between bounding a bad transcript and
    #: producing none at all.
    seconds: float = 0.0
    #: Wall clock of EVERY attempt that led here, this one included. The caller charges
    #: ``total_seconds - seconds`` against the invocation's fallback slice: the winning
    #: attempt is what the chunk costs anyway, and only the passes spent looking for it are
    #: the guard's own cost.
    total_seconds: float = 0.0


def decode_chunk_with_fallback(
    runner: Any,
    window: np.ndarray,
    *,
    prompt_ids: list[int],
    beam_size: int,
    temperatures: Sequence[float] = seg_mod.DEFAULT_TEMPERATURES,
    time_left: Callable[[], float] | None = None,
    reserve_seconds: float = FALLBACK_RESERVE_SECONDS,
) -> DecodeAttempt:
    """Decode one chunk, retrying at rising temperature while the result looks broken.

    openai/whisper's ``decode_with_fallback``, which faster-whisper inherits and m2cv6
    therefore runs. This port removed it after reading m2cv6's ``asr_cfg``, which carries
    only ``beam_size``, and concluding the ladder was absent; in fact m2cv6 forwards that
    dict into ``WhisperModel.transcribe()`` and overrides nothing else, so faster-whisper's
    defaults — this ladder, ``compression_ratio_threshold`` and ``log_prob_threshold`` —
    are all live at the default beam of 2.

    WHAT THE MEASUREMENT SAID. Nine executions, five ours and four m2cv6's, on the same
    theatrical audio: one sung passage near 1795 s degenerates in 3 of our 5 runs and in 4 of
    4 of m2cv6's, so the hallucination is shared. Its LENGTH was not. m2cv6 produced the same
    bounded 28-word stutter every time; we produced 214 words of "love, love, love" and a WER
    of 0.2383 against 0.1861 on the runs that escaped. This is the mechanism that bounds it.

    WHY THE FIRST ATTEMPT IS UNCHANGED. ``temperatures[0]`` is 0.0, which routes to the same
    beam search as before, so a chunk that was already fine costs exactly what it used to and
    decodes to exactly what it used to. Only a chunk that fails a test pays for another pass.

    WHY THE LADDER IS TIME-BOUNDED, which upstream's is not. Upstream runs in a process with
    no deadline; this runs in a Lambda with a 900 s ceiling, behind a caller whose own wait
    budget is 780 s. An unbounded ladder is not merely slower — measured, it FAILED the run:
    two windows sat at 'processing' past 775 s and the node gave up on jobs that were still
    going, so a guard against bad transcripts produced no transcript at all. A rung is
    therefore only attempted while there is measurably room for it: the time the previous
    attempt actually took, plus ``reserve_seconds`` for the rest of the request. Running out
    of budget is not a failure, it settles for the best attempt so far — exactly what
    exhausting the ladder does.

    WHEN EVERY ATTEMPT FAILS the first one is kept — the deterministic beam search — NOT the
    best-scoring sample. That is a deliberate departure from upstream and it was measured:
    ranking all attempts by score, as upstream does, sent WER from 0.1861 to 0.2221 on GLTH_202
    because 22 of the 34 chunks that entered the ladder found nothing clean and had their beam
    text replaced by a single sampled draw. Upstream can rank fairly because it samples
    ``best_of`` 5 hypotheses per temperature; this samples one. The rule here is therefore that
    the ladder may improve a chunk and may not make it worse.
    """
    attempts: list[DecodeAttempt] = []
    for temperature in temperatures:
        if attempts and time_left is not None:
            remaining = time_left()
            needed = attempts[-1].seconds + reserve_seconds
            if remaining < needed:
                logger.warning(
                    "stopping the fallback ladder after %d attempt(s): %.1fs left, the last "
                    "attempt took %.1fs and %.0fs is reserved for the rest of the request",
                    len(attempts),
                    remaining,
                    attempts[-1].seconds,
                    reserve_seconds,
                )
                break
        started = time.monotonic()
        ids, mean_logprob, token_scores = runner.transcribe_chunk(
            window, prompt_ids=prompt_ids, beam_size=beam_size, temperature=temperature
        )
        elapsed = time.monotonic() - started
        verdict = seg_mod.fallback_verdict(
            text=seg_mod.text_of_tokens(ids, runner.tokens),
            avg_logprob=mean_logprob if ids else None,
        )
        attempts.append(
            DecodeAttempt(
                ids=list(ids),
                mean_logprob=mean_logprob,
                token_scores=list(token_scores),
                temperature=temperature,
                compression_ratio=verdict["compressionRatio"],
                repetitive=verdict["repetitive"],
                seconds=elapsed,
                total_seconds=sum(a.seconds for a in attempts) + elapsed,
            )
        )
        if not verdict["retry"]:
            if temperature > 0.0:
                logger.info(
                    "chunk recovered at temperature %.1f after %d attempt(s)",
                    temperature,
                    len(attempts),
                )
            return attempts[-1]
        logger.info(
            "chunk decode rejected at temperature %.1f in %.1fs (%s), retrying",
            temperature,
            elapsed,
            verdict["reason"],
        )

    spent = sum(attempt.seconds for attempt in attempts)
    clean = [attempt for attempt in attempts if not attempt.repetitive]
    if clean:
        # `total_seconds` is restamped with the whole ladder's cost. Left as the chosen
        # attempt's own, settling on an early attempt would charge the invocation's fallback
        # slice nothing for the passes that were actually spent getting here.
        chosen = replace(max(clean, key=lambda a: a.mean_logprob), total_seconds=spent)
        logger.warning(
            "chunk settled after %d attempt(s) on the best non-repetitive attempt, "
            "temperature %.1f (ratio %.2f, mean logprob %.3f)",
            len(attempts),
            chosen.temperature,
            chosen.compression_ratio,
            chosen.mean_logprob,
        )
        return chosen

    # NOTHING RECOVERED, so keep the FIRST attempt — the deterministic beam search — rather
    # than the best-scoring of the samples.
    #
    # Upstream ranks all attempts by score here. Doing the same measurably lost accuracy: on
    # GLTH_202, 34 chunks entered the ladder and only 12 found a clean result, so 22 chunks had
    # their beam-2 text replaced by a sampled one and WER rose from 0.1861 to 0.2221 even though
    # every runaway had been eliminated. The asymmetry is in the sampling, not the ranking:
    # openai/whisper draws `best_of` 5 hypotheses per temperature and keeps the best, while this
    # decodes ONE — a single draw against a beam search is a coin flip that usually loses, and
    # ranking cannot repair a candidate set that weak.
    #
    # So the ladder may IMPROVE a chunk and may not make it worse. A chunk nothing could clean
    # up keeps exactly the text it had before this function existed.
    chosen = replace(attempts[0], total_seconds=spent)
    logger.warning(
        "chunk failed every attempt; keeping the temperature 0.0 beam result "
        "(ratio %.2f, mean logprob %.3f) rather than a sampled one",
        chosen.compression_ratio,
        chosen.mean_logprob,
    )
    return chosen


def classify_decoder_inputs(input_names: list[str]) -> dict[str, Any]:
    """Sort the merged decoder's inputs into the four roles the loop must fill.

    Returns a dict with ``input_ids``, ``encoder_hidden_states``, ``use_cache_branch``
    (or None), ``self_kv`` and ``cross_kv`` — the last two ordered lists of names, since
    the feed must pair each with the matching ``present`` output by position.

    Self- vs cross-attention cache is the distinction that matters and the one the names
    encode inconsistently. Self-attention cache GROWS each step and must be fed back;
    cross-attention cache is computed once from the encoder output and is CONSTANT. Feed
    a cross tensor where a self tensor belongs and the model still runs — it just
    attends to the wrong thing, and the transcript degrades without an error.
    """
    roles: dict[str, Any] = {
        "input_ids": None,
        "encoder_hidden_states": None,
        "use_cache_branch": None,
        "self_kv": [],
        "cross_kv": [],
    }
    unclassified: list[str] = []
    for name in input_names:
        lowered = name.lower()
        if lowered == "input_ids":
            roles["input_ids"] = name
        elif "encoder_hidden_states" in lowered:
            roles["encoder_hidden_states"] = name
        elif "use_cache_branch" in lowered:
            roles["use_cache_branch"] = name
        elif "past_key_values" in lowered or "past" in lowered:
            # `.decoder.`/`.self.` is self-attention; `.encoder.`/`.cross.` is cross.
            if ".decoder." in lowered or ".self." in lowered:
                roles["self_kv"].append(name)
            elif ".encoder." in lowered or ".cross." in lowered:
                roles["cross_kv"].append(name)
            else:
                unclassified.append(name)
        else:
            unclassified.append(name)

    if roles["input_ids"] is None or roles["encoder_hidden_states"] is None:
        raise TranscriptionRequestError(
            "decoder graph exposes no input_ids / encoder_hidden_states; this export's "
            f"signature is not one this runner understands. Inputs: {input_names}"
        )
    if unclassified:
        raise TranscriptionRequestError(
            "decoder graph has inputs this runner cannot classify as ids, encoder "
            f"states, cache branch, self-KV or cross-KV: {unclassified}. Refusing to "
            "guess — a misfed cache produces a worse transcript, not an error."
        )
    return roles


def kv_cache_shape(
    model_config: dict[str, Any], *, past_length: int, batch: int = 1
) -> tuple[int, int, int, int]:
    """``(batch, heads, past_length, head_dim)`` for one self-attention cache tensor.

    Read from the REVIEWED ``config.json`` rather than inferred from the graph, so a
    re-pin to a different Whisper size is a registry change and not a code change.

    ``batch`` defaults to 1, which is every caller except the sampled decode. That one
    carries ``best_of`` hypotheses through the graph at once, because the alternative —
    ``best_of`` sequential decodes — is what made the temperature ladder unaffordable.
    """
    heads = model_config.get("decoder_attention_heads")
    d_model = model_config.get("d_model")
    if not isinstance(heads, int) or not isinstance(d_model, int):
        raise TranscriptionRequestError(
            "config.json must carry integer decoder_attention_heads and d_model to size "
            "the KV cache; refusing to assume a model size."
        )
    return (batch, heads, past_length, d_model // heads)


def initial_prompt_ids(
    tokens: WhisperTokens,
    *,
    language: str | None,
    translate: bool,
    initial_prompt: str = "",
) -> list[int]:
    """The forced decoder prefix: ``<|sot|> <|lang|> <|task|>``, timestamps ON.

    .. warning::

       **OMITTING THE LANGUAGE TAG DOES NOT WORK, and the paragraph below is wrong about
       it.** Measured on the pinned export, same asset and same audio: ``language="en"``
       yields 29 cues and 569 characters; omitting it yields **ZERO cues**. Whisper does
       not auto-detect from a missing tag — it runs a separate detection pass and then
       FORCES the winning tag into the prompt. With the tag absent, the model's first
       generated token is a language token, which the decode loop treats as ordinary
       output and ``LogitsRules`` was never told to expect.

       The failure is silent end to end: the node reports ``LYRICS_EMPTY``, the metadata
       writers no-op on ``skipIfEmpty``, and the pipeline SUCCEEDS having published
       nothing — indistinguishable from an instrumental track. Callers must pass a
       language until this is fixed, either by implementing the detection pass (one extra
       decode step over the language-token distribution, then force the winner) or by
       refusing an absent language outright, which is a one-line change and strictly
       better than returning nothing.

    ``<|notimestamps|>`` is deliberately NOT appended. Timestamped output is B5's
    acceptance criterion, and suppressing timestamps is what makes Whisper return one
    undifferentiated block — which would satisfy "lyrics" and fail "timestamped lyrics".

    A language tag is REQUIRED, for the reason in the warning above: omitting it does not
    buy auto-detection, it buys an empty transcript. Refusing is the smaller of the two
    fixes and the one that turns a silent failure into a loud one — a caller that gets an
    error naming the problem is strictly better off than a pipeline that succeeds having
    published nothing. Implementing real detection (a first decode step over the
    language-token distribution, then forcing the winner into the prompt) removes this
    restriction and is the better fix when someone needs a mixed corpus.
    """
    if not language:
        raise TranscriptionRequestError(
            "language is required: this runner cannot auto-detect it. Omitting the "
            "language tag does NOT make Whisper detect the language — real Whisper runs a "
            "separate detection pass and then forces the winning tag into the prompt, and "
            "with the tag absent this decode returns ZERO cues (measured: 29 cues with "
            "language='en', 0 without, same audio). Pass an ISO 639-1 code. This is a "
            "refusal rather than a silent empty transcript because an empty result is "
            "indistinguishable from an instrumental track."
        )
    prompt: list[int] = []
    # PRIOR TEXT COMES FIRST, before the SOT sequence — that ordering is the contract, not a
    # preference. Whisper conditions on `<|startofprev|> <prior text> <|sot|> <|lang|>
    # <|task|>`; putting the prompt after SOT makes the model treat it as transcript it has
    # already emitted, and it continues from it instead of being primed by it.
    #
    # m2cv6 exposes this as `asr_cfg.initial_prompt` and defaults it to "" — so the default
    # behaviour here is byte-identical to before, and the knob exists for injecting domain
    # vocabulary (names, jargon) that the decoder would otherwise mis-spell consistently.
    stripped = initial_prompt.strip()
    if stripped:
        if tokens.sot_prev_id is None:
            raise TranscriptionRequestError(
                "an initial prompt was supplied but this vocabulary has no "
                "<|startofprev|> token, so there is nowhere to put prior text. Refused "
                "rather than prepended to the transcript prompt, which would make the "
                "model continue the prompt instead of being primed by it."
            )
        # A leading space, as Whisper's own prompt handling does: the BPE alphabet encodes
        # word boundaries into the token itself, so "Alex" and " Alex" are different tokens
        # and the unspaced form is the one that never appears mid-sentence in training.
        prompt.append(tokens.sot_prev_id)
        prompt.extend(tokens.encode(" " + stripped))
    prompt.append(tokens.sot_id)
    language_id = tokens.language_id(language)
    if language_id is None:
        raise TranscriptionRequestError(
            f"language {language!r} has no token in this vocabulary; pass an ISO "
            "639-1 code the checkpoint supports."
        )
    prompt.append(language_id)
    task_id = tokens.translate_id if translate else tokens.transcribe_id
    if task_id is not None:
        prompt.append(task_id)
    return prompt


def build_result(
    *,
    cues: list[dict[str, Any]],
    language: str | None,
    duration: float,
    quality: dict[str, Any],
    detection: LanguageDetection | None = None,
    beam_size: int = DEFAULT_BEAM_SIZE,
    initial_prompt: str = "",
) -> dict[str, Any]:
    """Assemble the ``TranscriptionResult`` the Models Service adapter expects.

    Segment times are OTIO ``{startTime, duration}`` at rate 1 — start plus DURATION,
    never an end, matching ``TimeRange`` in ``models.ts``. The text is joined from the
    cues rather than tracked separately so the two can never disagree.
    """
    return {
        "schema": RESULT_SCHEMA,
        "text": " ".join(cue["text"] for cue in cues).strip(),
        "language": language,
        # Present ONLY when this run detected the language. A caller that supplied the
        # language gets no confidence, because there is nothing to be confident about — and
        # a 1.0 there would be this service asserting the caller was right.
        **(
            {
                "languageConfidence": round(detection.confidence, 6),
                "languageDetection": {
                    "method": detection.method,
                    "probesUsed": detection.probes_used,
                },
            }
            if detection is not None
            else {}
        ),
        "durationSeconds": round(duration, 6),
        "segments": [
            {
                "timeRange": {
                    "startTime": {"value": round(cue["start"], 6), "rate": 1},
                    "duration": {"value": round(max(0.0, cue["end"] - cue["start"]), 6), "rate": 1},
                },
                "text": cue["text"],
                "speaker": None,
                "confidence": quality.get("score"),
                # Per-word probability, present only when the decoder reported per-token
                # scores. m2cv6 publishes this per word and averages it into each
                # sentence's `confidence`; without it every sentence downstream carries 0.0.
                **({"words": cue["words"]} if cue.get("words") else {}),
            }
            for cue in cues
        ],
        "quality": quality,
        "provenance": {
            "model": os.environ.get("AUDIO_MODEL_ID") or DEFAULT_MODEL_ID,
            # Reported from the width ACTUALLY used. Hardcoding "greedy" here made the
            # provenance a claim about the code rather than about the run, which is the
            # one thing provenance must never be.
            "decoding": "greedy" if beam_size <= 1 else "beam",
            "beams": beam_size,
            # WHETHER a prompt conditioned this transcript, not the prompt itself. The
            # flag is the reproducibility-relevant part; the text can be long and is the
            # caller's own input, which the request already records.
            "prompted": bool(initial_prompt.strip()),
        },
    }


# =============================================================================
# The infrastructure edge.
# =============================================================================


def _session_options(ort: Any) -> Any:
    """ORT session options, with the QDQ optimiser pass that rejects this export disabled.

    MEASURED, not precautionary. Loading the pinned int8 decoder under the image's
    onnxruntime 1.26.0 fails outright:

        [ONNXRuntimeError] : 1 : FAIL : qdq_actions.cc:136
        TransposeDQWeightsForMatMulNBits Missing required scale:
        model.decoder.embed_tokens.weight_merged_0_scale for node:
        model.decoder.embed_tokens.weight_transposed_DequantizeLinear

    That is an OPTIMISER pass, not a correctness requirement: ORT is trying to rewrite the
    quantised embedding weights into its MatMulNBits kernel and the onnx-community export
    does not carry the per-node scale that rewrite expects. The graph itself is valid — the
    transform is what is unsatisfiable — so the fix is to stop at BASIC optimisations
    rather than to change the model or the runtime pin.

    ``ORT_ENABLE_BASIC`` rather than ``ORT_DISABLE_ALL``: basic covers the cheap,
    always-safe rewrites (constant folding, redundant-node elimination) and excludes the
    extended layout/kernel fusions where this failure lives. Disabling everything would
    also give up the folding, for no benefit.

    Threads are left to the image's ``ort_init`` discipline — the OpenMP variables are set
    before onnxruntime is imported, and overriding intra-op here would silently disagree
    with them.
    """
    options = ort.SessionOptions()
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC
    return options


class WhisperRunner:
    """Loaded sessions plus the pinned configs, reused across warm invocations."""

    def __init__(self, paths: dict[str, str], *, ort: Any = None) -> None:
        if ort is None:  # pragma: no cover - absent from the test environment
            import onnxruntime  # noqa: PLC0415

            ort = onnxruntime
        options = _session_options(ort)
        self._encoder = ort.InferenceSession(paths[_ENCODER], options)
        self._decoder = ort.InferenceSession(paths[_DECODER], options)
        self.model_config = asr_assets.load_json_member(paths, "config.json")
        self.generation_config = asr_assets.load_json_member(paths, "generation_config.json")
        self.preprocessor_config = asr_assets.load_json_member(paths, "preprocessor_config.json")
        self.tokens = WhisperTokens(
            asr_assets.load_json_member(paths, "tokenizer.json"), self.generation_config
        )
        self.mel_params = mel_mod.mel_params(self.preprocessor_config)
        self._filters = mel_mod.mel_filterbank(
            n_mels=self.mel_params["n_mels"],
            n_fft=self.mel_params["n_fft"],
            sampling_rate=self.mel_params["sampling_rate"],
        )
        self._decoder_roles = classify_decoder_inputs([i.name for i in self._decoder.get_inputs()])
        self._decoder_outputs = [o.name for o in self._decoder.get_outputs()]
        self._encoder_input = self._encoder.get_inputs()[0].name
        repeat_size, repeat_max = repeat_ngram_settings()
        self._rules = LogitsRules(
            self.tokens,
            self.generation_config,
            repeat_ngram_size=repeat_size,
            repeat_ngram_max_occurrences=repeat_max,
        )

    def features(self, samples: np.ndarray) -> np.ndarray:
        """Log-mel features for one chunk, padded to the encoder's fixed length."""
        window = int(self.mel_params["chunk_length"] * self.mel_params["sampling_rate"])
        padded = mel_mod.pad_or_trim(samples, window)
        spec = mel_mod.log_mel_spectrogram(
            padded,
            n_mels=self.mel_params["n_mels"],
            n_fft=self.mel_params["n_fft"],
            hop_length=self.mel_params["hop_length"],
            sampling_rate=self.mel_params["sampling_rate"],
            filters=self._filters,
        )
        return spec[np.newaxis, :, :].astype(np.float32)

    def detect_language(self, samples: np.ndarray) -> tuple[str, float]:
        """Whisper's language detection: one decoder step, read the language distribution.

        Feeds ``<|startoftranscript|>`` alone — no language and no task tag — and takes the
        first step's logits. At that position the model's whole job is to name the language,
        so the distribution over the language tags IS the answer, and the probability of the
        argmax is the confidence.

        Deliberately does NOT go through ``LogitsRules``. Those rules exist to force
        Whisper's ``<|start|> text <|end|>`` cue grammar during transcription, and applying
        them here would mask the language tags as "not timestamps" and leave the step
        choosing between text tokens.

        Renormalised over the language tags only, not over the full vocabulary. The raw
        softmax puts mass on the task tags and on text, so the reported confidence would
        depend on how much the model wanted to start transcribing — which is not a statement
        about the language. m2cv6 reports 0.9999 on the parity clip, which is a renormalised
        figure.
        """
        language_ids = self.tokens.language_tokens
        if not language_ids:
            raise ValueError(
                "the tokenizer exposes no <|xx|> language tags, so a language cannot be "
                "detected. Refusing rather than defaulting to English: a wrong language is "
                "decoded confidently and silently."
            )

        encoder_out = self._encoder.run(None, {self._encoder_input: self.features(samples)})[0]
        roles = self._decoder_roles
        feed: dict[str, Any] = {
            roles["input_ids"]: np.array([[self.tokens.sot_id]], dtype=np.int64),
            roles["encoder_hidden_states"]: encoder_out,
        }
        feed.update(
            {
                name: np.zeros(kv_cache_shape(self.model_config, past_length=0), dtype=np.float32)
                for name in roles["self_kv"]
            }
        )
        if roles["cross_kv"]:
            shape = kv_cache_shape(self.model_config, past_length=encoder_out.shape[1])
            feed.update({name: np.zeros(shape, dtype=np.float32) for name in roles["cross_kv"]})
        if roles["use_cache_branch"] is not None:
            feed[roles["use_cache_branch"]] = np.array([False], dtype=bool)

        outputs = self._decoder.run(None, feed)
        logits = np.asarray(outputs[0])[0, -1, :]

        codes = list(language_ids)
        ids = np.array([language_ids[code] for code in codes], dtype=np.int64)
        scores = logits[ids].astype(np.float64)
        shifted = scores - scores.max()
        probabilities = np.exp(shifted)
        probabilities /= probabilities.sum()
        best = int(np.argmax(probabilities))
        return codes[best], float(probabilities[best])

    def transcribe_chunk(
        self,
        samples: np.ndarray,
        *,
        prompt_ids: list[int],
        beam_size: int = DEFAULT_BEAM_SIZE,
        temperature: float = 0.0,
        best_of: int = DEFAULT_BEST_OF,
    ) -> tuple[list[int], float, list[float]]:
        """Decode one chunk. Returns (ids, mean token logprob, per-token logprobs).

        ``beam_size=1`` takes the greedy path below UNCHANGED — not a beam search with one
        beam, the same code that produced every measured parity number. Anything above 1
        goes to :meth:`_decode_beams`. Keeping them separate is deliberate: a "beam search
        with width 1" that is merely equivalent-looking is a silent risk to a baseline, and
        this way beam 1 cannot regress at all.

        ``temperature`` above zero SAMPLES instead of searching, and ignores ``beam_size``.
        That is upstream's behaviour, not a shortcut: openai/whisper and faster-whisper both
        abandon beam search on a fallback attempt, because the point of raising temperature
        is to leave the trajectory the search keeps re-finding. It draws ``best_of``
        hypotheses and keeps the best, which is what makes a sampled attempt competitive with
        the beam result it might replace. Temperature 0.0 is the ordinary path and is
        bit-identical to before.

        THE RETURNED PER-TOKEN LOGPROBS ARE NOT THE SELECTION-TIME ONES. They come from
        :meth:`score_tokens`, a second pass over the finished sequence, for the two reasons
        recorded there. The selection-time values still produce ``mean_logprob``, because
        that is the sequence score a temperature fallback's ``log_prob_threshold`` judges.
        """
        encoder_out = self._encoder.run(None, {self._encoder_input: self.features(samples)})[0]
        if temperature > 0.0:
            generated, mean_logprob, _ = self._decode_sampled(
                samples,
                prompt_ids=prompt_ids,
                temperature=temperature,
                best_of=best_of,
                encoder_out=encoder_out,
            )
        elif beam_size > 1:
            generated, mean_logprob, _ = self._decode_beams(
                samples, prompt_ids=prompt_ids, beam_size=beam_size, encoder_out=encoder_out
            )
        else:
            generated, mean_logprob, _ = self._decode_greedy(
                samples, prompt_ids=prompt_ids, encoder_out=encoder_out
            )
        scores = self.score_tokens(generated, prompt_ids=prompt_ids, encoder_out=encoder_out)
        return generated, mean_logprob, scores

    def repeat_ban_counters(self) -> tuple[int, int, int]:
        """``(steps, tokens, bites)`` the repetition ban has masked since this runner was built.

        Monotonic and cumulative across warm invocations by design; callers take a delta. See
        :class:`LogitsRules` for why the numbers are not per hypothesis, and why ``bites`` — the
        steps where the masked token was the one about to be taken — is the one to read.
        """
        return (
            self._rules.repeat_ban_steps,
            self._rules.repeat_ban_tokens,
            self._rules.repeat_ban_bites,
        )

    def text_of(self, token_ids: Sequence[int]) -> str:
        """This chunk's decoded text — :func:`segments.text_of_tokens` with our tokenizer."""
        return seg_mod.text_of_tokens(token_ids, self.tokens)

    def score_tokens(
        self,
        generated: Sequence[int],
        *,
        prompt_ids: Sequence[int],
        encoder_out: np.ndarray,
    ) -> list[float]:
        """Per-token logprobs for REPORTING, teacher-forced over the finished sequence.

        This exists because the selection-time logprobs the decode loop collects are wrong
        for this purpose in two independent ways, both measured against m2cv6 on the same
        audio (878 matched words, GLTH_202): our median word probability was 0.1400 where
        m2cv6's was 0.9930, with 693 words at exactly 0.0 against none.

        **The normalisation set.** The loop's logprobs are normalised over the CONSTRAINED
        FULL vocabulary — text, plus 1501 timestamp tokens, plus EOS. A cue can only close
        at a word boundary, so timestamp mass peaks exactly at word-INITIAL positions, which
        is where a word's probability is decided. The fingerprint was unmistakable: the
        log-ratio against m2cv6 rose with word length (2-char words at 0.33x, 11-char at
        0.93x) because a word-initial penalty dilutes across a longer word's token count.
        Upstream normalises over the TEXT vocabulary alone — openai-whisper's
        ``find_alignment`` slices ``logits[:, : tokenizer.eot]`` before its softmax — so
        that is what this does.

        **Selection-time is the wrong moment.** At width 2 a token can be selected as the
        weaker branch with a tiny probability at the instant it was chosen, and if that beam
        goes on to win, that instant's number is published for a word the model is now
        perfectly happy with. Only a re-score conditioned on the sequence that actually won
        says what the model believes about the text it emitted. That is the effect the 0.0s
        were: a mean logprob under -14.5 is not achievable from timestamp mass.

        One decoder pass, no cache, in the same shape the loop's first pass already uses —
        so the cost is a single forward over ``len(prompt) + len(generated)`` positions,
        against the loop's one-per-token, and the encoder output is reused rather than
        recomputed.

        Timestamp and special tokens get 0.0. They are not text, they are outside the
        normalisation, and :func:`segments.words_from_tokens` skips them by asking for their
        bytes — the value is never read, and a placeholder is honest where a number would
        imply the model was scored on something it was not.
        """
        generated = list(generated)
        if not generated:
            return []

        roles = self._decoder_roles
        sequence = [*prompt_ids, *generated]
        feed: dict[str, Any] = {
            roles["input_ids"]: np.array([sequence], dtype=np.int64),
            roles["encoder_hidden_states"]: encoder_out,
        }
        feed.update(
            {
                name: np.zeros(kv_cache_shape(self.model_config, past_length=0), dtype=np.float32)
                for name in roles["self_kv"]
            }
        )
        if roles["cross_kv"]:
            shape = kv_cache_shape(self.model_config, past_length=encoder_out.shape[1])
            feed.update({name: np.zeros(shape, dtype=np.float32) for name in roles["cross_kv"]})
        if roles["use_cache_branch"] is not None:
            feed[roles["use_cache_branch"]] = np.array([False], dtype=bool)

        outputs = self._decoder.run(None, feed)
        logits = dict(zip(self._decoder_outputs, outputs, strict=True))[self._decoder_outputs[0]]

        # Row i predicts sequence[i + 1], so generated[i] is predicted by row
        # len(prompt) - 1 + i. A short row count means the graph did not return a
        # position-wise distribution, which would silently misalign every score.
        first = len(prompt_ids) - 1
        available = logits.shape[1]
        if available < first + len(generated):
            raise TranscriptionRequestError(
                f"decoder returned {available} logit positions for a {len(sequence)}-token "
                f"sequence; scoring {len(generated)} generated tokens needs at least "
                f"{first + len(generated)}. Reading them anyway would attach each word's "
                "probability to a different word."
            )

        cut = self._tokens_text_cut()
        scores: list[float] = []
        for index, token in enumerate(generated):
            if token >= cut:
                scores.append(0.0)
                continue
            row = logits[0, first + index, :cut].astype(np.float64)
            shifted = row - row.max()
            scores.append(float(shifted[token] - np.log(np.exp(shifted).sum())))
        return scores

    def _tokens_text_cut(self) -> int:
        """The first non-text token id — upstream's ``tokenizer.eot``.

        Text ids run below it; EOS, the task and language tags and every timestamp sit at or
        above it. Taken from the tokenizer rather than hardcoded to 50257 because that value
        differs between the multilingual and English-only vocabularies.
        """
        return int(self.tokens.eos_id)

    def _decode_greedy(
        self,
        samples: np.ndarray,
        *,
        prompt_ids: list[int],
        encoder_out: np.ndarray | None = None,
        temperature: float = 0.0,
        rng: np.random.Generator | None = None,
    ) -> tuple[list[int], float, list[float]]:
        """Greedy-decode one chunk. Returns (ids, mean token logprob, per-token logprobs).

        The mean logprob is accumulated over GENERATED tokens only — including the
        forced prompt would dilute it with tokens that had no alternative, making a
        confident chunk and a hesitant one look alike.

        ``encoder_out`` is passed in by :meth:`transcribe_chunk` so one chunk costs one
        encoder pass even though it is now decoded and then re-scored. It stays optional so
        this method can still be called on its own.

        ``temperature`` above zero replaces the argmax with a SAMPLE from the (already
        constrained and normalised) distribution divided by that temperature. The recorded
        logprob is still the sampled token's own, so the mean stays comparable across
        attempts — a fallback attempt that sampled badly must be allowed to score badly,
        which is how the ladder chooses between its attempts at all.
        """
        if encoder_out is None:
            encoder_out = self._encoder.run(None, {self._encoder_input: self.features(samples)})[0]
        roles = self._decoder_roles

        self_kv = {
            name: np.zeros(kv_cache_shape(self.model_config, past_length=0), dtype=np.float32)
            for name in roles["self_kv"]
        }
        cross_kv: dict[str, np.ndarray] = {}

        generated: list[int] = []
        # Positional against `generated`. Kept because m2cv6 publishes a per-WORD
        # probability and averages it into every sentence's confidence; the chunk mean
        # below cannot be decomposed back into words.
        token_logprobs: list[float] = []
        logprob_total = 0.0
        tokens_scored = 0
        feed_ids = list(prompt_ids)
        first_pass = True

        # The cap includes the prompt, because the model's positional embedding does.
        # Overrunning it is a hard failure, not a truncation.
        budget = int(self.generation_config.get("max_length") or MAX_DECODE_STEPS)
        for _ in range(max(1, budget - len(prompt_ids))):
            feed: dict[str, Any] = {
                roles["input_ids"]: np.array([feed_ids], dtype=np.int64),
                roles["encoder_hidden_states"]: encoder_out,
            }
            feed.update(self_kv)
            if roles["cross_kv"]:
                if cross_kv:
                    feed.update(cross_kv)
                else:
                    # First pass has no cross cache yet. Zeros with the encoder's frame
                    # count, which the graph recomputes and returns as `present`.
                    frames = encoder_out.shape[1]
                    shape = kv_cache_shape(self.model_config, past_length=frames)
                    feed.update(
                        {name: np.zeros(shape, dtype=np.float32) for name in roles["cross_kv"]}
                    )
            if roles["use_cache_branch"] is not None:
                feed[roles["use_cache_branch"]] = np.array([not first_pass], dtype=bool)

            outputs = self._decoder.run(None, feed)
            named = dict(zip(self._decoder_outputs, outputs, strict=True))
            logits = named[self._decoder_outputs[0]]

            # Constrained, then normalised. Whisper does not emit cue boundaries without
            # these rules — see LogitsRules.
            step = self._rules.apply(logits[0, -1, :], generated)
            # log_softmax by hand: subtracting the max first is what keeps exp() from
            # overflowing on a large-magnitude logit row.
            shifted = step - step.max()
            logprobs = shifted - np.log(np.exp(shifted).sum())
            next_id = _choose_token(logprobs, temperature=temperature, rng=rng)

            if next_id == self.tokens.eos_id:
                break
            generated.append(next_id)
            token_logprobs.append(float(logprobs[next_id]))
            logprob_total += float(logprobs[next_id])
            tokens_scored += 1

            self_kv = self._collect_present(named, roles["self_kv"], marker=("decoder", "self"))
            # CAPTURED ONCE, FROM THE FIRST PASS ONLY, and that is not an optimisation.
            #
            # The cross-attention cache is computed from `encoder_hidden_states` on the
            # no-past branch and returned as `present.*.encoder.*`. On the WITH-PAST branch
            # the graph does not recompute it — it uses whatever was fed in — and returns
            # EMPTY PLACEHOLDERS in those outputs. Measured shapes on consecutive steps:
            #
            #     iter 2: cross=(1, 12, 1500, 64)   <- the real cache, from the first pass
            #     iter 3: cross=(0, 12,    1, 64)   <- the placeholder, if fed back
            #
            # Feeding the placeholder back destroys the cache, and the next step fails with
            # a Reshape error deep inside `optimum::if` that names a self-attention node
            # rather than the cross cache that actually broke. So refreshing this every
            # step — which looks tidier — is the bug.
            if roles["cross_kv"] and not cross_kv:
                cross_kv = self._collect_present(
                    named, roles["cross_kv"], marker=("encoder", "cross")
                )
            feed_ids = [next_id]
            first_pass = False

        mean_logprob = logprob_total / tokens_scored if tokens_scored else 0.0
        return generated, mean_logprob, token_logprobs

    def _decode_sampled(
        self,
        samples: np.ndarray,
        *,
        prompt_ids: list[int],
        temperature: float,
        best_of: int,
        encoder_out: np.ndarray | None = None,
        rng: np.random.Generator | None = None,
    ) -> tuple[list[int], float, list[float]]:
        """Draw ``best_of`` sampled hypotheses AT ONCE and return the best-scoring one.

        THIS IS THE PIECE THAT MAKES THE TEMPERATURE LADDER USABLE, and its absence is why the
        ladder had to be switched off. openai/whisper draws ``best_of`` (default 5) hypotheses
        per temperature and keeps the best; drawing ONE and comparing it against a beam search
        loses, because a single sample from a flattened distribution is usually worse than the
        search it is replacing. Measured on GLTH_202: with one sample, ranking by score cost
        0.2221 WER and keeping the beam result cost 0.2570, against a 0.1863-0.2362 baseline.

        WHY BATCHED AND NOT A LOOP. Five sequential decodes would multiply an already marginal
        cost by five — a rung already costs 41-74 s and a window has a 900 s ceiling it shares
        with every other chunk. All ``best_of`` rows are therefore carried through the graph
        together on the batch axis, so a rung costs ONE forward pass per step rather than five.
        The encoder output is tiled rather than recomputed: it is a function of the audio, which
        every row shares.

        THREE THINGS THAT ARE EASY TO GET WRONG HERE:

        * **The rules are per row.** ``LogitsRules`` decides what may follow given what THAT
          hypothesis has generated — timestamp ordering above all — so they are applied to each
          row's own logits. One row's rules applied to another's would put cue boundaries in
          the wrong places, and it would look like ordinary decoding.
        * **A finished row must stop contributing.** Rows hit EOS at different steps. A
          finished row is frozen and fed EOS as padding so the batch keeps its shape, and its
          score stops accumulating — otherwise the padding tokens dilute the mean and the
          longest hypothesis wins by default.
        * **The mean is per row over ITS OWN generated tokens.** Comparing a 12-token
          hypothesis against a 200-token one on a summed score always prefers the short one.
        """
        if encoder_out is None:
            encoder_out = self._encoder.run(None, {self._encoder_input: self.features(samples)})[0]
        if rng is None:
            rng = _seeded_rng(samples, temperature)

        rows = max(1, int(best_of))
        roles = self._decoder_roles
        budget = int(self.generation_config.get("max_length") or MAX_DECODE_STEPS)

        # One encoder result, `rows` copies of it. np.repeat rather than np.tile so the row
        # order is the obvious one; the graph reads them independently either way.
        encoder_batch = np.repeat(encoder_out, rows, axis=0) if rows > 1 else encoder_out

        self_kv = {
            name: np.zeros(
                kv_cache_shape(self.model_config, past_length=0, batch=rows), dtype=np.float32
            )
            for name in roles["self_kv"]
        }
        cross_kv: dict[str, np.ndarray] = {}

        generated: list[list[int]] = [[] for _ in range(rows)]
        token_logprobs: list[list[float]] = [[] for _ in range(rows)]
        finished = [False] * rows
        feed_ids = [list(prompt_ids) for _ in range(rows)]
        first_pass = True

        for _ in range(max(1, budget - len(prompt_ids))):
            feed: dict[str, Any] = {
                roles["input_ids"]: np.array(feed_ids, dtype=np.int64),
                roles["encoder_hidden_states"]: encoder_batch,
            }
            feed.update(self_kv)
            if roles["cross_kv"]:
                if cross_kv:
                    feed.update(cross_kv)
                else:
                    shape = kv_cache_shape(
                        self.model_config, past_length=encoder_batch.shape[1], batch=rows
                    )
                    feed.update(
                        {name: np.zeros(shape, dtype=np.float32) for name in roles["cross_kv"]}
                    )
            if roles["use_cache_branch"] is not None:
                feed[roles["use_cache_branch"]] = np.array([not first_pass], dtype=bool)

            outputs = self._decoder.run(None, feed)
            named = dict(zip(self._decoder_outputs, outputs, strict=True))
            logits = named[self._decoder_outputs[0]]

            next_ids: list[list[int]] = []
            for row in range(rows):
                if finished[row]:
                    # Frozen: fed EOS so the batch keeps its width, scored not at all.
                    next_ids.append([self.tokens.eos_id])
                    continue
                step = self._rules.apply(logits[row, -1, :], generated[row])
                shifted = step - step.max()
                row_logprobs = shifted - np.log(np.exp(shifted).sum())
                token = _choose_token(row_logprobs, temperature=temperature, rng=rng)
                if token == self.tokens.eos_id:
                    finished[row] = True
                    next_ids.append([self.tokens.eos_id])
                    continue
                generated[row].append(token)
                token_logprobs[row].append(float(row_logprobs[token]))
                next_ids.append([token])

            if all(finished):
                break

            self_kv = self._collect_present(named, roles["self_kv"], marker=("decoder", "self"))
            if roles["cross_kv"] and not cross_kv:
                cross_kv = self._collect_present(
                    named, roles["cross_kv"], marker=("encoder", "cross")
                )
            feed_ids = next_ids
            first_pass = False

        # Best by MEAN logprob over its own tokens. A row that generated nothing scores -inf
        # rather than 0.0: an empty hypothesis is not a confident one, and 0.0 would win.
        def score(row: int) -> float:
            scores = token_logprobs[row]
            return sum(scores) / len(scores) if scores else float("-inf")

        best = max(range(rows), key=score)
        chosen = generated[best]
        return chosen, (score(best) if chosen else 0.0), list(token_logprobs[best])

    def _decode_beams(
        self,
        samples: np.ndarray,
        *,
        prompt_ids: list[int],
        beam_size: int,
        encoder_out: np.ndarray | None = None,
    ) -> tuple[list[int], float, list[float]]:
        """Beam-search one chunk, m2cv6's ``asr_cfg.beam_size`` behaviour.

        Keeps ``beam_size`` live hypotheses, expands each by its own top-``beam_size``
        continuations, and keeps the best ``beam_size`` of the pooled candidates. A
        hypothesis that emits EOS is retired to ``finished`` with a LENGTH-NORMALISED score
        and stops consuming a slot.

        FOUR THINGS THAT ARE EASY TO GET WRONG HERE, all of them silent:

        * **Every beam needs its OWN self-attention cache.** The cache is the hypothesis;
          sharing one across beams decodes a token in the context of a different beam's
          history and the output is fluent nonsense rather than an error.
        * **The cross-attention cache is shared, and captured once.** It is a function of
          the ENCODER output only, which is identical for every beam, so it is computed on
          the first pass and reused. See ``_decode_greedy`` for what happens if it is
          refreshed instead: the graph returns empty placeholders on the with-past branch
          and feeding them back fails deep inside ``optimum::if``, naming a self-attention
          node rather than the cross cache that actually broke.
        * **``LogitsRules`` is per hypothesis.** The rules decide what may follow given what
          this beam has generated — timestamp ordering above all — so they are applied to
          each beam's own row. Applying one beam's rules to another's logits is how cue
          boundaries end up in the wrong places.
        * **Length normalisation is mandatory, not a refinement.** Each extra token adds a
          negative logprob, so an unnormalised beam search always prefers the shortest
          hypothesis and would truncate cues. Scored as ``sum_logprob / len**penalty`` with
          ``BEAM_LENGTH_PENALTY``, which is faster-whisper's default and therefore what
          m2cv6 gets by not overriding it.

        Returns:
            ``(ids, mean token logprob, per-token logprobs)`` for the winning hypothesis —
            the same contract as the greedy path, so callers and the quality score are
            unchanged. The mean is over GENERATED tokens only; including the forced prompt
            would dilute it with tokens that had no alternative.

            The per-token list is the WINNING beam's own, carried on each hypothesis rather
            than reconstructed at the end: a beam's token scores are not recoverable from
            its running total once it has been pruned and re-expanded, and taking the last
            beam's scores would attribute one hypothesis's confidence to another's text.
        """
        if encoder_out is None:
            encoder_out = self._encoder.run(None, {self._encoder_input: self.features(samples)})[0]
        roles = self._decoder_roles
        budget = int(self.generation_config.get("max_length") or MAX_DECODE_STEPS)
        empty_self_kv = {
            name: np.zeros(kv_cache_shape(self.model_config, past_length=0), dtype=np.float32)
            for name in roles["self_kv"]
        }

        # One live hypothesis to start. Seeding `beam_size` identical beams would have them
        # all expand to the same candidates on the first step and collapse back to one.
        beams: list[dict[str, Any]] = [
            {
                "generated": [],
                "token_logprobs": [],
                "logprob": 0.0,
                "self_kv": empty_self_kv,
                "feed_ids": list(prompt_ids),
                "first_pass": True,
            }
        ]
        finished: list[tuple[float, list[int], float, list[float]]] = []
        cross_kv: dict[str, np.ndarray] = {}

        for _ in range(max(1, budget - len(prompt_ids))):
            if not beams:
                break

            candidates: list[dict[str, Any]] = []
            for beam in beams:
                feed: dict[str, Any] = {
                    roles["input_ids"]: np.array([beam["feed_ids"]], dtype=np.int64),
                    roles["encoder_hidden_states"]: encoder_out,
                }
                feed.update(beam["self_kv"])
                if roles["cross_kv"]:
                    if cross_kv:
                        feed.update(cross_kv)
                    else:
                        frames = encoder_out.shape[1]
                        shape = kv_cache_shape(self.model_config, past_length=frames)
                        feed.update(
                            {name: np.zeros(shape, dtype=np.float32) for name in roles["cross_kv"]}
                        )
                if roles["use_cache_branch"] is not None:
                    feed[roles["use_cache_branch"]] = np.array([not beam["first_pass"]], dtype=bool)

                outputs = self._decoder.run(None, feed)
                named = dict(zip(self._decoder_outputs, outputs, strict=True))
                logits = named[self._decoder_outputs[0]]

                step = self._rules.apply(logits[0, -1, :], beam["generated"])
                shifted = step - step.max()
                logprobs = shifted - np.log(np.exp(shifted).sum())

                next_self_kv = self._collect_present(
                    named, roles["self_kv"], marker=("decoder", "self")
                )
                if roles["cross_kv"] and not cross_kv:
                    cross_kv = self._collect_present(
                        named, roles["cross_kv"], marker=("encoder", "cross")
                    )

                # Top-k per beam: k candidates can at most fill the k slots, so scoring
                # more of them cannot change the result.
                top = np.argpartition(-logprobs, beam_size - 1)[:beam_size]
                for token_id in top:
                    token = int(token_id)
                    candidates.append(
                        {
                            "token": token,
                            "token_logprob": float(logprobs[token]),
                            "logprob": beam["logprob"] + float(logprobs[token]),
                            "generated": beam["generated"],
                            "token_logprobs": beam["token_logprobs"],
                            "self_kv": next_self_kv,
                        }
                    )

            # Rank by the RUNNING total, ties by token id so two runs of one asset on one
            # host agree. Length normalisation applies only to finished hypotheses: live
            # beams all have the same length here, so normalising would be a no-op that
            # merely costs a division.
            candidates.sort(key=lambda c: (-c["logprob"], c["token"]))

            next_beams: list[dict[str, Any]] = []
            for candidate in candidates:
                if len(next_beams) >= beam_size:
                    break
                if candidate["token"] == self.tokens.eos_id:
                    generated = candidate["generated"]
                    if not generated:
                        # EOS with nothing generated is an empty hypothesis; retiring it
                        # would let a chunk "win" by saying nothing at all.
                        continue
                    finished.append(
                        (
                            candidate["logprob"] / (len(generated) ** BEAM_LENGTH_PENALTY),
                            list(generated),
                            candidate["logprob"] / len(generated),
                            list(candidate["token_logprobs"]),
                        )
                    )
                    continue
                next_beams.append(
                    {
                        "generated": [*candidate["generated"], candidate["token"]],
                        "token_logprobs": [
                            *candidate["token_logprobs"],
                            candidate["token_logprob"],
                        ],
                        "logprob": candidate["logprob"],
                        "self_kv": candidate["self_kv"],
                        "feed_ids": [candidate["token"]],
                        "first_pass": False,
                    }
                )

            beams = next_beams
            # Stop once no live beam can beat the best finished one. Comparing a live
            # beam's normalised score against the best finished score is the standard
            # bound: a live beam's total can only decrease from here.
            if finished and beams:
                best_finished = max(score for score, *_ in finished)
                best_live = max(
                    b["logprob"] / (max(1, len(b["generated"])) ** BEAM_LENGTH_PENALTY)
                    for b in beams
                )
                if best_live < best_finished:
                    break

        if finished:
            _, generated, mean_logprob, scores = max(finished, key=lambda item: item[0])
            return generated, mean_logprob, scores

        # Nothing hit EOS inside the budget — take the best live beam rather than returning
        # nothing. A truncated cue is recoverable downstream; an empty one is not, and the
        # loop guard already reports over-long output through `probableLoop`.
        if not beams:
            return [], 0.0, []
        best = max(
            beams,
            key=lambda b: b["logprob"] / (max(1, len(b["generated"])) ** BEAM_LENGTH_PENALTY),
        )
        generated = best["generated"]
        mean = best["logprob"] / len(generated) if generated else 0.0
        return generated, mean, list(best["token_logprobs"])

    def _collect_present(
        self, named: dict[str, np.ndarray], input_names: list[str], *, marker: tuple[str, str]
    ) -> dict[str, np.ndarray]:
        """Map each ``present.*`` output back onto the ``past_key_values.*`` input it feeds.

        By ORDER within the matching family, not by string surgery on the names: the
        two families are emitted in the same order they are consumed, while the prefix
        (``present`` vs ``past_key_values``) and the infix vary by exporter.
        """
        present = [
            name
            for name in self._decoder_outputs
            if "present" in name.lower() and any(f".{token}." in name.lower() for token in marker)
        ]
        if len(present) != len(input_names):
            raise TranscriptionRequestError(
                f"decoder returned {len(present)} present tensors for {len(input_names)} "
                f"cache inputs in the {marker[0]} family — cannot pair them, and pairing "
                "them wrongly degrades the transcript silently."
            )
        return {
            input_name: named[output_name]
            for input_name, output_name in zip(input_names, present, strict=True)
        }


_RUNNER: WhisperRunner | None = None


def _runner() -> WhisperRunner:
    global _RUNNER  # noqa: PLW0603 — one cache per execution environment, by design
    if _RUNNER is None:
        paths = asr_assets.ensure_bundle(asr_assets.bundle_from_env())
        _RUNNER = WhisperRunner(paths)
    return _RUNNER


#: m2cv6's ``asr_cfg.language_detection_num_probes``. At most this many batches are probed.
DEFAULT_LANGUAGE_PROBES: Final = 5

#: m2cv6's ``asr_cfg.language_detection_min_sec``. A batch with less speech is not probed.
#:
#: Its own log line is ``1 probe chunk(s) selected from 1 iterators (min_speech=10.0s)``, so
#: the filter is on a chunk's SPEECH seconds and not its wall extent. The reason is that a
#: language judgement from two seconds of "okay, yeah" is not worth having, and Whisper will
#: return one with high confidence regardless.
DEFAULT_LANGUAGE_MIN_SECONDS: Final = 10.0


@dataclass(frozen=True)
class LanguageDetection:
    """What the probes concluded."""

    language: str
    confidence: float
    probes_used: int
    method: str = "whisper_majority_vote"


def detect_language_by_probes(
    runner: Any,
    audio_for: Callable[[Any], np.ndarray],
    batches: Sequence[Any],
    *,
    num_probes: int = DEFAULT_LANGUAGE_PROBES,
    min_seconds: float = DEFAULT_LANGUAGE_MIN_SECONDS,
) -> LanguageDetection | None:
    """m2cv6's ``StateDetectLanguageDownloadModels``, over this port's batches.

    Its algorithm, taken from its own logs rather than inferred::

        1 probe chunk(s) selected from 1 iterators  (min_speech=10.0s)
        detect: running Whisper probes  1 probes
        detected language='en'  confidence=1.000  method=whisper_majority_vote  probes_used=1

    So: take the chunks of packed speech, keep those carrying at least ``min_seconds`` of it,
    probe up to ``num_probes`` of them, and majority-vote the answers.

    THE UNIT OF A PROBE IS A BATCH, this port's analogue of an m2cv6 ITERATOR — both are one
    unit of packed speech handed to the decoder. The counts therefore differ: m2cv6's
    iterators are dynamic chunks of up to 360 s, so a 65 s clip gives it one where our 28 s
    batches give two. The RULE is the same; the chunking it runs over is ours. That is also
    why a ``num_probes`` of 5 is not academic here as it is there.

    Returns ``None`` when nothing qualifies — a clip with only short bursts of speech. The
    caller must then leave the language UNSET rather than substitute one, because the whole
    point of the minimum is that a judgement from too little audio is not worth having.

    The multi-probe aggregation is INFERRED, and this is the one place that cannot be avoided:
    m2cv6's logs on this corpus only ever show ``probes_used=1``, so its tie-break and its
    choice of confidence across disagreeing probes are unobserved. The reading here is the one
    the method name supports — the mode wins, and the confidence is the MEAN over the probes
    that voted for the winner, so two agreeing probes at 0.99 report 0.99 rather than 1.98 or
    0.495.
    """
    if num_probes < 1:
        raise ValueError(f"num_probes must be at least 1, got {num_probes}")

    candidates = [batch for batch in batches if _batch_speech_seconds(batch) >= min_seconds]
    if not candidates:
        return None

    votes: dict[str, list[float]] = {}
    used = 0
    for batch in candidates[:num_probes]:
        language, confidence = runner.detect_language(audio_for(batch))
        votes.setdefault(language, []).append(confidence)
        used += 1

    # Most votes wins; a tie goes to the higher mean confidence. Sorting on
    # ``(-count, -mean)`` makes the tie-break a stated rule rather than an accident of dict
    # insertion order, which is what decides it otherwise.
    language = min(votes, key=lambda code: (-len(votes[code]), -_mean(votes[code])))
    return LanguageDetection(
        language=language,
        confidence=_mean(votes[language]),
        probes_used=used,
    )


def _batch_speech_seconds(batch: Sequence[Any]) -> float:
    return sum(span.duration_seconds for span in batch)


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def transcribe_file(
    wav_path: str,
    *,
    runner: WhisperRunner,
    language: str | None = None,
    translate: bool = False,
    regions: list[dict[str, Any]] | None = None,
    batch_budget_seconds: float = seg_mod.DEFAULT_BATCH_BUDGET_SECONDS,
    seam_seconds: float = seg_mod.DEFAULT_SEAM_SECONDS,
    language_probes: int = DEFAULT_LANGUAGE_PROBES,
    language_min_seconds: float = DEFAULT_LANGUAGE_MIN_SECONDS,
    beam_size: int = DEFAULT_BEAM_SIZE,
    initial_prompt: str = "",
    max_input_seconds: float | None = None,
    time_left: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Transcribe a 16 kHz mono WAV, optionally only within the given regions.

    ``regions`` are ``{startMs, endMs}`` spans in ASSET time — the music the detector
    found. Each is transcribed independently and its cues are rebased back to asset
    time, so the merged output is one continuous transcript with gaps where there was
    no music.

    THE CROP HAPPENS HERE, ON THE SAMPLE ARRAY, and that is deliberate. The audio is
    already decoded and in memory, so a region is a numpy slice — asking the calling
    node to crop instead would mean ffmpeg in the node, a temporary object per region,
    and the region arithmetic living in two places. B4 settled the same question the
    same way: the component that knows how a span was cropped is the one that must
    rebase it, because a double-applied offset is invisible in the output.

    ``endMs == 0`` (or absent) means "to the end of the file", the same open-ended
    encoding the separation and structure paths use.
    """
    samples = audio_io.read_wav_mono16k(wav_path)
    total = audio_io.duration_seconds(samples)
    rate = runner.mel_params["sampling_rate"]
    chunk_seconds = float(runner.mel_params["chunk_length"])

    spans = _resolve_spans(regions, total_seconds=total)
    # The per-model ceiling, against the audio that will actually be decoded. Refusing here
    # rather than at the Lambda timeout is the whole point of the variable; see
    # `refuse_over_long_input` for why it is not checked against the file's length.
    refuse_over_long_input(
        sum(end - start for start, end in spans),
        resolve_max_input_seconds() if max_input_seconds is None else max_input_seconds or None,
    )
    all_cues: list[dict[str, Any]] = []
    logprobs: list[float] = []
    # Chunks that needed a temperature above 0.0 to produce something acceptable. Counted
    # and published: a rising count is the signal that material is drifting away from what
    # the model handles, and it is invisible in the transcript itself.
    fallbacks = 0
    # The ladder's slice of this invocation, fixed once at the start. Unbounded when there is no
    # clock — a test or a local run has no deadline to miss, which is the same rule the per-rung
    # reserve follows.
    fallback_budget = (time_left() * FALLBACK_TIME_SHARE) if time_left is not None else float("inf")
    fallback_spent = 0.0
    # Snapshot, because the rules object is reused across warm invocations. The DELTA over this
    # call is how often the repetition ban actually fired, which is the only way to tell a ban
    # that is doing nothing from one that is doing damage.
    ban_steps_before, ban_tokens_before, ban_bites_before = runner.repeat_ban_counters()

    batches = seg_mod.plan_batches(
        spans, budget_seconds=batch_budget_seconds, seam_seconds=seam_seconds
    )

    def batch_audio(batch: Sequence[Any]) -> np.ndarray:
        """Concatenated speech with the silence between spans removed and a short seam put
        back, so the model still hears a boundary. The density is what stops the decode loop;
        the seam is what stops it reading words across the join.

        The buffer is sized from the pieces that will actually be written, NOT from
        ``offset + duration`` in seconds. Those two disagree by a sample: a piece is
        ``samples[int(start*rate):int(end*rate)]``, whose length is the difference of two
        independent truncations, while ``int(round(duration*rate))`` rounds the difference.
        On a 608 s asset that produced ``could not broadcast input array from shape (80001,)
        into shape (80000,)`` and failed the whole transcription — invisible on the 65 s clip,
        where the spans happened to land either side of the rounding.

        Rebuilt per call rather than cached: a batch is under 2 MB but an hour of media is
        hundreds of them, and holding them all to save a few slice-copies would trade a
        bounded cost for an unbounded one.
        """
        pieces: list[tuple[int, np.ndarray]] = []
        for span in batch:
            piece = samples[int(span.start_seconds * rate) : int(span.end_seconds * rate)]
            pieces.append((int(round(span.offset_seconds * rate)), piece))
        length = max(offset + len(piece) for offset, piece in pieces)
        buffer = np.zeros(length, dtype=samples.dtype)
        for offset, piece in pieces:
            buffer[offset : offset + len(piece)] = piece
        return buffer

    # DETECTION FIRST, and over the same batches the decode will use. m2cv6 gives this its own
    # state, `StateDetectLanguageDownloadModels`, which downloads the model, probes, and hands
    # the answer to its transcribe Map. Here the model is already loaded, so the detection is
    # one extra decoder step per probe against an encoder pass — and doing it in the same
    # invocation is what lets the transcription actually USE the answer, which is the whole
    # point of detecting.
    detection: LanguageDetection | None = None
    if language is None:
        detection = detect_language_by_probes(
            runner,
            batch_audio,
            batches,
            num_probes=language_probes,
            min_seconds=language_min_seconds,
        )
        if detection is not None:
            language = detection.language
            logger.info(
                "detected language=%r confidence=%.3f method=%s probes_used=%d",
                detection.language,
                detection.confidence,
                detection.method,
                detection.probes_used,
            )
        else:
            logger.info(
                "language not detected: no batch carries the %.1fs of speech a probe needs; "
                "transcribing without a language tag rather than assuming one",
                language_min_seconds,
            )

    # Built AFTER detection, because the detected language belongs in the prompt.
    prompt_ids = initial_prompt_ids(
        runner.tokens,
        language=language,
        translate=translate,
        initial_prompt=initial_prompt,
    )

    for batch in batches:
        audio = batch_audio(batch)
        batch_seconds = audio_io.duration_seconds(audio)
        # DYNAMIC seek, not a fixed stride. Each chunk starts where the previous one's last
        # finished cue ended, which is an utterance boundary rather than an arbitrary
        # instant — see `advance_after_chunk` for the two utterances a fixed stride deleted
        # on the reference asset, and for why the decoder's casing and punctuation depend on
        # a window opening at the start of speech.
        chunks: list[Any] = []
        merged: list[dict[str, Any]] = []
        seek = 0.0
        index = 0
        truncated_total = 0
        reseeks = 0
        while seek < batch_seconds:
            chunk = seg_mod.open_chunk(
                seek, index=index, total_seconds=batch_seconds, chunk_seconds=chunk_seconds
            )
            if chunk.end_seconds <= chunk.start_seconds:
                break
            chunks.append(chunk)
            window = audio[int(chunk.start_seconds * rate) : int(chunk.end_seconds * rate)]
            attempt = decode_chunk_with_fallback(
                runner,
                window,
                prompt_ids=prompt_ids,
                beam_size=beam_size,
                # The ladder runs only while the invocation's fallback slice is unspent. Past
                # that a chunk gets the plain temperature-0 decode — exactly what it would have
                # had if this guard did not exist.
                temperatures=(
                    seg_mod.DEFAULT_TEMPERATURES if fallback_spent < fallback_budget else (0.0,)
                ),
                time_left=time_left,
            )
            ids, mean_logprob, token_scores = (
                attempt.ids,
                attempt.mean_logprob,
                attempt.token_scores,
            )
            if attempt.temperature > 0.0:
                fallbacks += 1
            # Only the EXTRA passes count against the slice. The first attempt is what the chunk
            # costs anyway, so charging it would make the budget a function of the asset's length
            # rather than of the guard.
            fallback_spent += max(0.0, attempt.total_seconds - attempt.seconds)
            logprobs.append(mean_logprob)
            advance = seg_mod.advance_after_chunk(
                seg_mod.cues_from_tokens(
                    ids, runner.tokens, chunk=chunk, token_logprobs=token_scores
                ),
                chunk,
                total_seconds=batch_seconds,
            )
            merged.extend(advance.keep)
            truncated_total += advance.dropped_truncated
            reseeks += 1 if advance.reseeked else 0
            seek = advance.seek_seconds
            index += 1
        merged.sort(key=lambda cue: (cue["start"], cue["end"]))
        # Merged WITHIN the batch while everything is still in batch time, then mapped back
        # to asset time: the cue bounds were built against chunk bounds in the batch timebase.
        rebased = seg_mod.rebase_batch_cues(merged, batch)
        _log_batch_decode(batch, chunks, rebased)
        if truncated_total or reseeks:
            logger.info(
                "batch reseeked %d/%d chunk(s) to an utterance boundary, re-decoding %d "
                "cue(s) the window cut off",
                reseeks,
                len(chunks),
                truncated_total,
            )
        all_cues.extend(rebased)

    all_cues.sort(key=lambda cue: (cue["start"], cue["end"]))
    text = " ".join(cue["text"] for cue in all_cues).strip()
    quality = seg_mod.quality_signals(
        text=text,
        avg_logprob=(sum(logprobs) / len(logprobs)) if logprobs else None,
        no_speech_prob=None,
    )
    # Added to the quality block rather than logged only: a consumer deciding whether to
    # trust this transcript wants to know it took a fallback to get, and the log line is not
    # available to one.
    quality["temperatureFallbacks"] = fallbacks
    # How much of the ladder's slice went, so a run that stopped guarding is visible without
    # reading the logs. `fallbackSecondsBudget` is the slice itself, for the comparison.
    quality["fallbackSeconds"] = round(fallback_spent, 2)
    quality["fallbackSecondsBudget"] = (
        None if fallback_budget == float("inf") else round(fallback_budget, 2)
    )
    # How often the repetition ban fired, on how many tokens, and — the number that matters —
    # how often it masked the token the decoder was about to take.
    #
    # ``repeatBanBites`` is the honest measure of reach. Measured on a window of ordinary
    # dialogue: 116 firings, 351 tokens masked, and a transcript byte-identical to the same
    # window with the ban disabled. Firings overstate the mechanism enormously; a bite is a
    # decision it actually changed.
    #
    # Counted across BEAMS as well as steps — one instance serves every hypothesis — so on a
    # width-2 search these are exposure, not counts of masked output tokens.
    ban_steps_after, ban_tokens_after, ban_bites_after = runner.repeat_ban_counters()
    quality["repeatBanSteps"] = ban_steps_after - ban_steps_before
    quality["repeatBanTokens"] = ban_tokens_after - ban_tokens_before
    quality["repeatBanBites"] = ban_bites_after - ban_bites_before
    logger.info(
        "transcribed %.1fs across %d region(s): %d cue(s), score=%s, loop=%s, fallbacks=%d, "
        "repeatBans=%d",
        total,
        len(spans),
        len(all_cues),
        quality["score"],
        quality["probableLoop"],
        fallbacks,
        quality["repeatBanSteps"],
    )
    return build_result(
        cues=all_cues,
        language=language,
        duration=total,
        quality=quality,
        detection=detection,
        beam_size=beam_size,
        initial_prompt=initial_prompt,
    )


def _log_batch_decode(
    batch: list[Any],
    chunks: list[Any],
    rebased: list[dict[str, Any]],
) -> None:
    """One line per decoded batch, naming the spans it packed and where its first cue landed.

    Added because this container logged nothing about its own decoding, and the absence cost
    several deploy cycles of guessing. ``lead_silence`` is the gap between the batch's first
    span and its first cue: it is what showed that every window was skipping 3.5–6.1 s of
    real speech, and that the skipped stretch was not text being dropped but the model
    declining to transcribe. ``speech`` versus the span extent is what shows how much silence
    the concatenation removed.
    """
    speech = sum(s.duration_seconds for s in batch)
    extent = (batch[-1].end_seconds - batch[0].start_seconds) if batch else 0.0
    head = f"batch {batch[0].start_seconds:.3f}-{batch[-1].end_seconds:.3f}" if batch else "batch -"
    if not rebased:
        logger.info(
            "%s: %d span(s), %.1fs speech of %.1fs extent, %d chunk(s), NO CUES",
            head,
            len(batch),
            speech,
            extent,
            len(chunks),
        )
        return
    first = rebased[0]
    logger.info(
        "%s: %d span(s), %.1fs speech of %.1fs extent, %d chunk(s), %d cue(s),"
        " first cue at %.3f (lead_silence %.3fs), %r",
        head,
        len(batch),
        speech,
        extent,
        len(chunks),
        len(rebased),
        first["start"],
        first["start"] - batch[0].start_seconds,
        first["text"][:60],
    )


def _resolve_spans(
    regions: list[dict[str, Any]] | None, *, total_seconds: float
) -> list[tuple[float, float]]:
    """Region dicts to ``(start_s, end_s)`` pairs, clamped to the real audio.

    No regions means the whole file — which is every asset in the pipeline today, since
    there is no music detector yet, so this path must be the cheap one rather than a
    special case bolted onto a region loop.

    A region beyond the audio is DROPPED rather than clamped to a zero-length span: a
    detector that reported music past the end of the file is wrong about something, and
    transcribing silence to honour it would publish cues for audio that does not exist.
    """
    if not regions:
        return [(0.0, total_seconds)]
    spans: list[tuple[float, float]] = []
    for region in regions:
        start = max(0.0, float(region.get("startMs") or 0) / 1000.0)
        raw_end = float(region.get("endMs") or 0) / 1000.0
        end = total_seconds if raw_end <= 0 else min(raw_end, total_seconds)
        if start >= total_seconds or end <= start:
            logger.warning(
                "region %.3f-%.3f s lies outside the %.3f s of audio — skipped",
                start,
                raw_end,
                total_seconds,
            )
            continue
        spans.append((start, end))
    return spans


def resolve_beam_size(raw: Any) -> int:
    """Validate ``beamSize``, with m2cv6's own 1..5 bounds.

    Bounded rather than trusted: the decoder runs one forward pass per beam per token, so
    an unbounded width turns a 900-second wall into a timeout — a failure that costs a
    whole run to discover and reports only "Task timed out".
    """
    if raw is None:
        return DEFAULT_BEAM_SIZE
    try:
        width = int(raw)
    except (TypeError, ValueError) as exc:
        raise TranscriptionRequestError(f"beamSize must be an integer: {exc}") from exc
    if not 1 <= width <= MAX_BEAM_SIZE:
        raise TranscriptionRequestError(
            f"beamSize must be between 1 and {MAX_BEAM_SIZE} (got {width}); m2cv6 "
            f"validates the same range and runs {M2CV6_BEAM_SIZE}. Note this image decodes "
            "the WHOLE asset where m2cv6 decodes a 6-minute chunk, so a width above 1 on a "
            "long asset can exceed the Lambda wall."
        )
    return width


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """Lambda entry point. ``{audioUri, language?, translate?, beamSize?}`` in, result out."""
    audio_uri = (event or {}).get("audioUri")
    if not isinstance(audio_uri, str) or not audio_uri.startswith("s3://"):
        raise TranscriptionRequestError(
            f"audioUri must be an s3:// URI to a 16 kHz mono WAV, got {audio_uri!r}"
        )

    import boto3  # noqa: PLC0415 — absent from the test environment by design

    # The runtime's own remaining-time clock, so the fallback ladder declines a rung it cannot
    # finish. Taken from the context rather than a configured number because the number that
    # matters is how long is left NOW, which nothing else knows: a chunk late in a long asset
    # has a different answer from the first one. Absent outside Lambda, where the ladder then
    # runs unbounded — correct for a test or a local run, which has no deadline to miss.
    remaining: Callable[[], float] | None = None
    if _context is not None and hasattr(_context, "get_remaining_time_in_millis"):
        remaining = lambda: _context.get_remaining_time_in_millis() / 1000.0  # noqa: E731

    bucket, key = asr_assets.parse_s3_uri(audio_uri)
    runner = _runner()
    with tempfile.TemporaryDirectory() as workdir:
        local = os.path.join(workdir, "audio.wav")
        boto3.client("s3").download_file(bucket, key, local)
        return transcribe_file(
            local,
            runner=runner,
            language=event.get("language"),
            translate=bool(event.get("translate", False)),
            regions=event.get("regions") if isinstance(event.get("regions"), list) else None,
            beam_size=resolve_beam_size(event.get("beamSize")),
            initial_prompt=str(event.get("initialPrompt") or ""),
            time_left=remaining,
        )

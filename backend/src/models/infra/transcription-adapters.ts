/**
 * Speech-to-text provider adapters, normalized to OpenTimelineIO time ranges.
 *
 * Why this file exists separately from `provider-adapters.ts`: that module maps
 * a resolved model onto a Vercel AI SDK `LanguageModelV1`, and transcription has
 * no place in that interface (`ai@4` has no transcription verb at all). fal is
 * also **not** OpenAI-compatible — it authenticates with `Authorization: Key
 * <id>:<secret>` rather than `Bearer`, and each endpoint takes its own JSON body
 * at `https://fal.run/{endpoint_id}` rather than `/chat/completions`. So the
 * generic OpenAI-compatible adapter cannot serve it.
 *
 * Normalization is the point. Every provider is folded into
 * {@link TranscriptionResult}: full text, language, and segments carrying an
 * OTIO `TimeRange` (start + duration, never an end). That is byte-compatible
 * with the Asset Service's `SegmentRange`, so a node can hand segments straight
 * to the segment plane, and adding a provider changes nothing downstream.
 *
 * Verified against the live fal API: `fal-ai/wizper` returns
 * `{text, chunks: [{timestamp: [start, end], text}], languages: [code]}`;
 * the ElevenLabs endpoints return
 * `{text, words: [{text, start, end, type, speaker_id}], language_code}`.
 * Both are handled so the capability-filtered model picker cannot hand the
 * caller a model this service silently fails to read.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type {
    ProviderCredentials,
    ResolvedModel,
    TimeRange,
    TranscriptSegment,
    TranscriptWord,
    TranscriptionQuality,
    TranscriptionResult,
} from '../domain/models.js';
import { invokeInternalFunctionMeasured, transportKey } from './internal-lambda.js';
import { transcribeWithElevenLabs } from './elevenlabs-adapter.js';
import { SafeFetchError, injectedTransport, safeDownload } from './safe-fetch.js';

const logger = new Logger({ serviceName: 'models-transcription' });

/** fal's synchronous invocation host. */
const FAL_SYNC_BASE = 'https://fal.run';

/**
 * OTIO timebase for provider timings.
 *
 * fal reports seconds as floats, and every existing segment producer in this
 * repo writes `rate: 1`, so seconds is the timebase that keeps a transcript
 * comparable with shot/marker layers without conversion.
 */
const SECONDS_RATE = 1;

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mock fetch. */
export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset to the real fetch. */
export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

// ─── Errors ───────────────────────────────────────────────────────────

/** A transcription call failed. `retryable` drives the caller's retry policy. */
export class TranscriptionError extends Error {
    readonly statusCode: number | undefined;
    readonly retryable: boolean;

    constructor(message: string, opts: { statusCode?: number; retryable?: boolean } = {}) {
        super(message);
        this.name = 'TranscriptionError';
        this.statusCode = opts.statusCode;
        this.retryable = opts.retryable ?? false;
    }
}

/**
 * Decide whether a fal failure is worth retrying.
 *
 * 5xx and 429 are the usual transient cases. The account-lock 403 is included
 * deliberately: observed live returning "User is locked. Reason: Exhausted
 * balance." from `queue.fal.run` while `fal.run` was concurrently succeeding on
 * the same key, i.e. the lock state propagates unevenly and a hard failure here
 * would abort a pipeline over a condition that cleared seconds later.
 */
function isRetryableFalFailure(status: number, body: string): boolean {
    if (status >= 500 || status === 429) return true;
    return status === 403 && /user is locked/i.test(body);
}

// ─── OTIO helpers ─────────────────────────────────────────────────────

/**
 * Build an OTIO `TimeRange` from start/end seconds.
 *
 * Returns null when the pair cannot describe a positive-duration range, so a
 * malformed provider cue is dropped rather than poisoning a whole batch — the
 * Asset Service validates segment batches all-or-nothing, so one bad range
 * would otherwise discard an entire transcript.
 */
export function toTimeRange(startSeconds: number, endSeconds: number): TimeRange | null {
    if (!Number.isFinite(startSeconds) || !Number.isFinite(endSeconds)) return null;
    if (startSeconds < 0) return null;
    const duration = endSeconds - startSeconds;
    if (!(duration > 0)) return null;
    return {
        startTime: { value: startSeconds, rate: SECONDS_RATE },
        duration: { value: duration, rate: SECONDS_RATE },
    };
}

/** End time of an OTIO range in seconds. */
function rangeEndSeconds(range: TimeRange): number {
    return (
        range.startTime.value / range.startTime.rate +
        range.duration.value / range.duration.rate
    );
}

/** Assemble the result, deriving text/duration from the segments when needed. */
function buildResult(
    segments: TranscriptSegment[],
    opts: {
        text?: string | null;
        language?: string | null;
        quality?: TranscriptionQuality | null;
        languageConfidence?: number | null;
        languageDetection?: { method: string; probesUsed: number } | null;
    },
): TranscriptionResult {
    const text =
        (opts.text ?? '').trim() ||
        segments
            .map((s) => s.text.trim())
            .filter(Boolean)
            .join(' ');
    const durationSeconds = segments.length
        ? Math.max(...segments.map((s) => rangeEndSeconds(s.timeRange)))
        : null;
    return {
        text,
        language: opts.language ?? null,
        segments,
        durationSeconds,
        // Spread, so a provider that reports no quality has NO `quality` key rather
        // than an explicit null. Absent means "not measured by this provider"; null
        // would claim it measured and found nothing.
        ...(opts.quality ? { quality: opts.quality } : {}),
        // Same reasoning, and the same bug this file already records for the quality
        // signals: a field the normalizer does not copy is a field no node can ever read,
        // however faithfully the runner reported it. The runner detects the language and
        // reports its confidence; dropping it here is what left `language_confidence`
        // answerable only as a fabricated 0.0.
        ...(typeof opts.languageConfidence === 'number'
            ? { languageConfidence: opts.languageConfidence }
            : {}),
        ...(opts.languageDetection ? { languageDetection: opts.languageDetection } : {}),
    };
}

/**
 * Read the runner's language-detection block, or null when absent or unusable.
 *
 * Validated field by field for the same reason as `readQuality`: this crosses a Lambda
 * boundary as untyped JSON, and a malformed block must cost the provenance only, never the
 * transcript.
 */
function readLanguageDetection(value: unknown): { method: string; probesUsed: number } | null {
    if (typeof value !== 'object' || value === null) return null;
    const record = value as Record<string, unknown>;
    const method = record.method;
    const probesUsed = record.probesUsed;
    if (typeof method !== 'string' || !method) return null;
    if (typeof probesUsed !== 'number' || !Number.isFinite(probesUsed) || probesUsed < 1) {
        return null;
    }
    return { method, probesUsed };
}

/**
 * Read the runner's quality block, or null when it is absent or unusable.
 *
 * Validated field by field rather than cast: this crosses a Lambda boundary as
 * untyped JSON, and a malformed block must cost the quality signals only — never
 * the transcript, which is the payload that matters.
 */
function readQuality(value: unknown): TranscriptionQuality | null {
    if (typeof value !== 'object' || value === null) return null;
    const q = value as Record<string, unknown>;
    const ratio = q.compressionRatio;
    // compressionRatio is the one REQUIRED field: it is always computable from the
    // text, it is what `probableLoop` derives from, and it is the regression signal
    // a caller actually thresholds on. Without it there is no quality block worth
    // publishing.
    if (typeof ratio !== 'number' || !Number.isFinite(ratio)) return null;
    const num = (v: unknown): number | null =>
        typeof v === 'number' && Number.isFinite(v) ? v : null;
    return {
        score: num(q.score),
        avgLogprob: num(q.avgLogprob),
        noSpeechProb: num(q.noSpeechProb),
        compressionRatio: ratio,
        probableLoop: q.probableLoop === true,
        ...count('wordTimingsEstimatedSegments', q.wordTimingsEstimatedSegments),
        ...count('wordProbabilitiesUnavailableSegments', q.wordProbabilitiesUnavailableSegments),
    };
}

/** A non-negative integer count as a spreadable field, absent when not reported. */
function count<K extends string>(key: K, value: unknown): Partial<Record<K, number>> {
    return typeof value === 'number' && Number.isInteger(value) && value >= 0
        ? ({ [key]: value } as Record<K, number>)
        : {};
}

// ─── fal response normalizers ─────────────────────────────────────────

/** wizper / Whisper-family: `chunks: [{timestamp: [start, end], text}]`. */
interface FalChunk {
    timestamp?: unknown;
    text?: unknown;
}

/** ElevenLabs family: `words: [{text, start, end, type, speaker_id}]`. */
interface FalWord {
    text?: unknown;
    start?: unknown;
    end?: unknown;
    type?: unknown;
    speaker_id?: unknown;
}

/**
 * Normalize the chunk-shaped response (wizper and Whisper-family endpoints).
 *
 * Each chunk becomes one segment. Granularity is the provider's: wizper emits
 * roughly one chunk per Whisper decode window, so a continuous 21-second
 * utterance arrives as a single cue. We do not subdivide it — splitting text on
 * punctuation would require inventing timings the model never reported.
 */
export function normalizeFalChunks(payload: Record<string, unknown>): TranscriptionResult {
    const chunks = Array.isArray(payload.chunks) ? (payload.chunks as FalChunk[]) : [];
    const segments: TranscriptSegment[] = [];

    for (const chunk of chunks) {
        const text = typeof chunk.text === 'string' ? chunk.text.trim() : '';
        const stamp = chunk.timestamp;
        if (!text || !Array.isArray(stamp) || stamp.length < 2) continue;
        const range = toTimeRange(Number(stamp[0]), Number(stamp[1]));
        if (!range) continue;
        segments.push({ timeRange: range, text, speaker: null, confidence: null });
    }

    const languages = payload.languages;
    const language =
        Array.isArray(languages) && typeof languages[0] === 'string' ? languages[0] : null;

    return buildResult(segments, {
        text: typeof payload.text === 'string' ? payload.text : null,
        language,
    });
}

/**
 * Normalize the word-shaped response (ElevenLabs endpoints).
 *
 * Word-level cues are too fine to be useful as timeline segments — 31 entries
 * for six seconds of speech — so words are grouped into phrase cues, breaking on
 * a speaker change or sentence-ending punctuation. `type: "spacing"` entries
 * carry no text and only pad timings, so they are skipped. The grouped range
 * spans the first word's start to the last word's end, which are both real
 * measured values, so no timing is fabricated.
 */
export function normalizeFalWords(payload: Record<string, unknown>): TranscriptionResult {
    const words = Array.isArray(payload.words) ? (payload.words as FalWord[]) : [];
    const segments: TranscriptSegment[] = [];

    let bucket: { start: number; end: number; parts: string[]; speaker: string | null } | null = null;

    const flush = () => {
        if (!bucket) return;
        const range = toTimeRange(bucket.start, bucket.end);
        const text = bucket.parts.join(' ').replace(/\s+([,.!?;:])/g, '$1').trim();
        if (range && text) {
            segments.push({
                timeRange: range,
                text,
                speaker: bucket.speaker,
                confidence: null,
            });
        }
        bucket = null;
    };

    for (const word of words) {
        if (word.type === 'spacing') continue;
        const text = typeof word.text === 'string' ? word.text.trim() : '';
        const start = Number(word.start);
        const end = Number(word.end);
        if (!text || !Number.isFinite(start) || !Number.isFinite(end)) continue;
        const speaker = typeof word.speaker_id === 'string' ? word.speaker_id : null;

        if (bucket && bucket.speaker !== speaker) flush();
        if (!bucket) bucket = { start, end, parts: [], speaker };
        bucket.parts.push(text);
        bucket.end = Math.max(bucket.end, end);
        // Sentence boundary closes the cue so segments read as phrases.
        if (/[.!?]$/.test(text)) flush();
    }
    flush();

    const language = typeof payload.language_code === 'string' ? payload.language_code : null;
    return buildResult(segments, {
        text: typeof payload.text === 'string' ? payload.text : null,
        language,
    });
}

/**
 * Normalize any fal STT payload by detecting which shape it is.
 *
 * @throws {TranscriptionError} when the payload carries no readable transcript,
 *   which is how an endpoint outside the supported shapes surfaces (e.g.
 *   `fal-ai/speech-to-text` returns `{output, partial}` with no timings).
 */
export function normalizeFalTranscription(payload: Record<string, unknown>): TranscriptionResult {
    if (Array.isArray(payload.chunks)) return normalizeFalChunks(payload);
    if (Array.isArray(payload.words)) return normalizeFalWords(payload);

    // Text-only fallback: some endpoints return a bare string and no timings.
    // Surface the text with no segments rather than failing, but never invent a
    // time range for it.
    const bare =
        (typeof payload.text === 'string' && payload.text) ||
        (typeof payload.output === 'string' && payload.output) ||
        '';
    if (bare) {
        return buildResult([], {
            text: bare,
            language: typeof payload.language_code === 'string' ? payload.language_code : null,
        });
    }
    throw new TranscriptionError(
        'Provider returned no readable transcript (expected `chunks`, `words`, or `text`)',
    );
}

// ─── fal transcription call ───────────────────────────────────────────

export interface TranscribeInput {
    /** Publicly fetchable URL of the audio (or audio-bearing video) to read. */
    audioUrl: string;
    /**
     * `s3://` location of the audio, for transports that read it directly.
     *
     * Separate from `audioUrl` rather than overloading it, because the two are not
     * interchangeable and the difference is not cosmetic. An external provider needs a
     * URL it can fetch from the internet, so the caller presigns. An INTERNAL transport
     * runs in this account with its own execution role and should read the object
     * itself: presigning for it would mint a credential nobody needs, put an expiry on
     * a job that may sit in a queue, and hide the read behind a URL that no longer says
     * which bucket it came from. `transcribe-submit` already passes `s3://` for
     * `aws-transcribe` for the same reason, so the precedent is set.
     *
     * Optional because most providers do not want it. The internal adapter REQUIRES it
     * and says so rather than silently falling back to `audioUrl`.
     */
    audioS3Uri?: string;
    /**
     * Spans of the audio to transcribe, in ASSET-relative milliseconds.
     *
     * `{startMs, endMs}` per span, with `endMs: 0` (or absent) meaning "to the end of
     * the file" — the same open-ended encoding the separation and structure paths use,
     * and getting it wrong there cost a full HTDemucs re-run.
     *
     * Honoured only by transports that can crop, which today means the internal one.
     * An external provider is handed a URL and transcribes all of it, so passing spans
     * to one would be a request it silently ignores; the caller learns which it got from
     * the segments it gets back, not from a flag here.
     */
    regions?: { startMs: number; endMs?: number }[];
    /** Optional ISO language hint; omitted lets the provider auto-detect. */
    language?: string;
    /** Ask the provider to translate to English instead of transcribing. */
    translate?: boolean;
    /**
     * Ask the provider to label who is speaking.
     *
     * Support is per-endpoint, not per-provider: the word-shaped ElevenLabs family
     * returns `speaker_id`, while wizper and the Whisper family return no speaker
     * whatever is requested. Sending it to an endpoint that ignores it is harmless
     * — fal rejects nothing here — but the result is a transcript with every
     * speaker null, so `transcribeWithFal` reports back whether it actually
     * happened rather than leaving the caller to infer it from empty labels.
     */
    diarize?: boolean;
    /**
     * Hint for how many distinct speakers to expect.
     *
     * A hint, never a constraint: the design's voice binding resolves recurring
     * speakers within one asset and must not be told there are exactly two people
     * in a programme it has not heard yet.
     */
    maxSpeakers?: number;
    /**
     * Decoder beam width, for a transport that decodes locally (m2cv6's
     * `asr_cfg.beam_size`, which it runs at 2).
     *
     * Honoured only by the internal ONNX ASR, whose own default is 1 — greedy. Omitted
     * means "the model's own default": sending 1 explicitly would override a provider
     * whose default is wider and silently make its transcript worse.
     *
     * COSTS LATENCY LINEARLY. One forward pass per beam per token, so 2 roughly doubles
     * decode time — which is why the internal default is 1 and not m2cv6's 2: m2cv6 fans
     * out over 6-minute chunks where this decodes whole assets.
     */
    beamSize?: number;
    /**
     * Prior text to condition the decoder on (m2cv6's `asr_cfg.initial_prompt`, default
     * `""`). Honoured only by the internal ONNX ASR; an external provider has its own
     * prompting contract, or none.
     */
    initialPrompt?: string;
}

/**
 * Transcribe via fal's synchronous endpoint.
 *
 * The model's `providerModelId` IS the fal endpoint id (e.g. `fal-ai/wizper`),
 * which is what the catalog sync stores, so no id mapping is needed.
 *
 * `chunk_level` is pinned to `'segment'`: it is the only value wizper accepts
 * (`'word'` is rejected with a 422 literal_error), and sending it explicitly
 * keeps the request valid if fal ever changes the default.
 */
export async function transcribeWithFal(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: TranscribeInput,
): Promise<TranscriptionResult> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new TranscriptionError(
            'fal provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }

    const endpointId = resolvedModel.providerModelId;
    const base = (credentials.endpoint || FAL_SYNC_BASE).replace(/\/+$/, '');
    const url = `${base}/${endpointId}`;

    const body: Record<string, unknown> = {
        audio_url: input.audioUrl,
        task: input.translate ? 'translate' : 'transcribe',
        chunk_level: 'segment',
    };
    if (input.language) body.language = input.language;
    // Sent only when asked. fal's diarizing endpoints take `diarize` plus an
    // optional `num_speakers`; endpoints that do not diarize ignore both, which is
    // why the check that it WORKED is after the call rather than before it.
    if (input.diarize) {
        body.diarize = true;
        if (typeof input.maxSpeakers === 'number' && input.maxSpeakers > 0) {
            body.num_speakers = input.maxSpeakers;
        }
    }

    logger.info('Transcribing via fal', {
        endpointId,
        hasLanguageHint: Boolean(input.language),
        diarizeRequested: Boolean(input.diarize),
    });

    let response: Response;
    try {
        response = await fetchFn(url, {
            method: 'POST',
            // fal authenticates with `Key`, not `Bearer`.
            headers: {
                Authorization: `Key ${apiKey}`,
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(body),
        });
    } catch (err) {
        // Network/DNS/timeout — always worth another attempt.
        throw new TranscriptionError(`fal request failed: ${String(err)}`, { retryable: true });
    }

    const raw = await response.text();
    if (!response.ok) {
        throw new TranscriptionError(
            `fal endpoint '${endpointId}' returned ${response.status}: ${raw.slice(0, 300)}`,
            { statusCode: response.status, retryable: isRetryableFalFailure(response.status, raw) },
        );
    }

    let payload: Record<string, unknown>;
    try {
        payload = JSON.parse(raw) as Record<string, unknown>;
    } catch {
        throw new TranscriptionError(`fal returned non-JSON: ${raw.slice(0, 200)}`);
    }

    const result = normalizeFalTranscription(payload);
    // Whether diarization actually happened is only knowable from the RESULT: the
    // normalizers discriminate on response shape, and a non-diarizing endpoint
    // returns a valid transcript with every speaker null rather than an error.
    // Surfacing it here means a voice pipeline that finds no speakers can tell
    // "this endpoint does not diarize" from "nobody spoke".
    const diarized = result.segments.some((segment) => Boolean(segment.speaker));
    if (input.diarize && !diarized) {
        logger.warn('Diarization was requested but the endpoint returned no speaker labels', {
            endpointId,
            segments: result.segments.length,
            hint: 'chunk-shaped endpoints (wizper, Whisper family) do not diarize; use a word-shaped endpoint that reports speaker_id',
        });
    }
    logger.info('Transcription normalized', {
        endpointId,
        segments: result.segments.length,
        durationSeconds: result.durationSeconds,
        language: result.language,
        diarized,
    });
    return { ...result, diarizationRequested: Boolean(input.diarize), diarized };
}

/**
 * Dispatch a transcription to the right provider adapter.
 *
 * @throws {TranscriptionError} for providers with no speech-to-text support.
 */
// ─── internal transcription (audio-intelligence B5) ───────────────────

/**
 * Turn the internal runner's payload into a `TranscriptionResult`.
 *
 * The runner already emits this shape — its `build_result` mirrors `TranscriptionResult`
 * deliberately, so the two do not need a translation layer that could drift. That does
 * NOT make validation optional. It is the same reasoning `assertEmbedResponse` gives:
 * the payload crosses a process boundary, and a runner returning a truncated or
 * differently-shaped document must fail here rather than have its gaps read as data.
 * A missing `segments` array would otherwise become an empty transcript, published over
 * a good one, indistinguishable from "this audio had no words in it".
 *
 * Ranges go through `toTimeRange` rather than being copied, so an internal cue is held
 * to exactly the same rules as a provider's: a non-finite, negative-start or
 * zero-duration range is dropped instead of reaching a segment batch that the Asset
 * Service validates all-or-nothing.
 */
/**
 * The per-word probabilities a cue reports, or nothing at all.
 *
 * Returns a spreadable object so the field is ABSENT for a decoder that reports no word
 * scores, rather than present and empty — `TranscriptSegment.words` documents why that
 * distinction has to survive to the consumer.
 *
 * A word with a non-finite or out-of-range probability is dropped rather than clamped: the
 * value feeds m2cv6's sentence-confidence mean, and one clamped 0 or 1 moves that mean
 * without leaving any trace that a number was invented.
 */
function readWords(raw: unknown): { words?: TranscriptWord[] } {
    if (!Array.isArray(raw)) return {};
    const words: TranscriptWord[] = [];
    for (const entry of raw) {
        if (typeof entry !== 'object' || entry === null) continue;
        const row = entry as Record<string, unknown>;
        const word = typeof row.word === 'string' ? row.word : '';
        const probability = row.probability;
        if (!word) continue;
        if (typeof probability !== 'number' || !Number.isFinite(probability)) continue;
        if (probability < 0 || probability > 1) continue;
        words.push({ word, probability });
    }
    return words.length > 0 ? { words } : {};
}

export function normalizeInternalTranscription(
    modelId: string,
    payload: unknown,
): TranscriptionResult {
    if (typeof payload !== 'object' || payload === null) {
        throw new TranscriptionError(
            `Internal transcription for '${modelId}' returned ${typeof payload}, expected an object.`,
        );
    }
    const record = payload as Record<string, unknown>;
    const rawSegments = record.segments;
    if (!Array.isArray(rawSegments)) {
        throw new TranscriptionError(
            `Internal transcription for '${modelId}' has no 'segments' array. Refusing to ` +
                'read that as an empty transcript — an empty lane published over a good one ' +
                'is indistinguishable from silence.',
        );
    }

    const segments: TranscriptSegment[] = [];
    for (const entry of rawSegments) {
        if (typeof entry !== 'object' || entry === null) continue;
        const cue = entry as Record<string, unknown>;
        const text = typeof cue.text === 'string' ? cue.text.trim() : '';
        if (!text) continue;
        const range = cue.timeRange as Record<string, Record<string, number>> | undefined;
        const start = range?.startTime;
        const duration = range?.duration;
        if (!start || !duration) continue;
        const startSeconds = start.value / (start.rate || 1);
        const built = toTimeRange(startSeconds, startSeconds + duration.value / (duration.rate || 1));
        if (!built) continue;
        segments.push({
            timeRange: built,
            text,
            // The Whisper path does not diarize. Reported as null rather than omitted,
            // so a consumer reads "nobody was labelled" instead of "the field is missing".
            speaker: null,
            confidence: typeof cue.confidence === 'number' ? cue.confidence : null,
            ...readWords(cue.words),
            // The words of such a segment carry no probability and `readWords` drops them;
            // the flag is what tells a consumer the scores are missing, not zero.
            ...(cue.wordProbabilities === 'unavailable'
                ? { wordProbabilities: 'unavailable' as const }
                : {}),
        });
    }

    return buildResult(segments, {
        text: typeof record.text === 'string' ? record.text : null,
        language: typeof record.language === 'string' ? record.language : null,
        // The runner measures score / compressionRatio / probableLoop and this is the
        // only normalizer whose provider reports them. Dropping them here is what made
        // `transcriptProbableLoop` absent from every asset's metadata, so the one
        // signal that flags a collapsed decode could not be filtered on — the
        // music transcript that looped eight times said nothing about it.
        quality: readQuality(record.quality),
        languageConfidence:
            typeof record.languageConfidence === 'number' ? record.languageConfidence : null,
        languageDetection: readLanguageDetection(record.languageDetection),
    });
}

/**
 * Transcribe through an internal Lambda-hosted model.
 *
 * No credentials: `needsNoStoredCredential()` already exempts the internal transports,
 * because the function is invoked with this service's own role. A stored API key for an
 * in-account Lambda would be a secret protecting nothing.
 */
export async function transcribeWithInternalLambda(
    resolvedModel: ResolvedModel,
    input: TranscribeInput,
): Promise<TranscriptionResult> {
    if (!input.audioS3Uri) {
        throw new TranscriptionError(
            'The internal transcription transport needs `audioS3Uri`: it reads the object ' +
                'under its own role rather than fetching a presigned URL. Pass the s3:// ' +
                'location, not just `audioUrl`.',
            { statusCode: 422 },
        );
    }

    // Keyed on the PROVIDER PAIR, never on `resolvedModel.modelId` — that is the alias
    // id for an alias-routed call, and every internal audio model is behind an alias, so
    // keying on it fails exactly the calls this feature makes.
    const key = transportKey(resolvedModel.providerId, resolvedModel.providerModelId);
    const measured = await invokeInternalFunctionMeasured(key, {
        audioUri: input.audioS3Uri,
        language: input.language,
        translate: input.translate ?? false,
        // Passed through UNCROPPED, with the spans alongside. The runner holds the
        // decoded samples already, so a region is a slice there; cropping upstream would
        // mean an ffmpeg and a temporary object per region, and would split the region
        // arithmetic across two components. B4 settled the same question the same way —
        // whoever crops must rebase, because a double-applied offset is invisible.
        ...(input.regions?.length ? { regions: input.regions } : {}),
        // Only when asked. The image validates the range and defaults to greedy, so an
        // absent field must stay absent rather than becoming an explicit 1.
        ...(input.beamSize !== undefined ? { beamSize: input.beamSize } : {}),
        ...(input.initialPrompt ? { initialPrompt: input.initialPrompt } : {}),
    });
    const result = normalizeInternalTranscription(key, measured.payload);
    // What the in-account Lambda billed, so the call is priced on GB-seconds rather
    // than reported as an unknown (or a token-priced $0).
    return measured.billedSeconds !== undefined
        ? { ...result, computeSeconds: measured.billedSeconds }
        : result;
}

// ─── Meta Muse Voice Transcribe ───────────────────────────────────────

/** Meta's file transcription endpoint. */
const META_ASR_URL = 'https://api.meta.ai/v1/asr/transcribe';

/**
 * How much audio this adapter will buffer, in bytes.
 *
 * A bound is required because Meta takes the audio BYTES, not a URL, so the
 * adapter has to hold the file in memory to upload it. Mono 16-bit PCM at 24 kHz
 * is 48 KB per second, so 150 MB is a little over 50 minutes — past what a
 * request-shaped invocation should be doing, and far enough from the worker's
 * memory ceiling to leave room for the multipart copy. Exceeding it fails with the
 * measured size rather than an out-of-memory kill, which names nothing.
 */
const META_ASR_MAX_AUDIO_BYTES = 150 * 1024 * 1024;

/** Whole-download deadline for the caller's audio before it is uploaded to Meta. */
const META_ASR_AUDIO_FETCH_TIMEOUT_MS = 2 * 60 * 1000;

/**
 * Meta's own per-request caps on `POST /v1/asr/transcribe` (docs: speech-to-text,
 * "Stay under the size caps"): a body over 32 MB is a 413 and audio over 10 minutes
 * is a 400. The buffering bound above is deliberately larger, so a longer recording
 * is SPLIT into clips that fit rather than sent whole and refused with an error that
 * names neither limit.
 *
 * Margins: clips are cut at 590 s (not 600) and 30 MiB of PCM (not 32 MB), leaving
 * room for the WAV header and the multipart envelope.
 */
export const META_ASR_MAX_CLIP_SECONDS = 590;
export const META_ASR_MAX_CLIP_BYTES = 30 * 1024 * 1024;

/** The parts of a RIFF/WAVE file needed to cut it into valid clips. */
export interface WavLayout {
    channels: number;
    sampleRate: number;
    bitsPerSample: number;
    blockAlign: number;
    byteRate: number;
    /** The `fmt ` chunk's body, copied verbatim into every clip header. */
    fmt: Uint8Array;
    dataOffset: number;
    dataSize: number;
}

/** Read the `fmt ` and `data` chunks. `null` for anything that is not plain PCM WAV. */
export function parseWav(bytes: Uint8Array): WavLayout | null {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const tag = (at: number) => String.fromCharCode(...bytes.subarray(at, at + 4));
    if (bytes.byteLength < 12 || tag(0) !== 'RIFF' || tag(8) !== 'WAVE') return null;
    let fmt: Uint8Array | null = null;
    let offset = 12;
    while (offset + 8 <= bytes.byteLength) {
        const id = tag(offset);
        const size = view.getUint32(offset + 4, true);
        const body = offset + 8;
        if (id === 'fmt ') fmt = bytes.slice(body, body + size);
        if (id === 'data') {
            if (!fmt || fmt.byteLength < 16) return null;
            const fv = new DataView(fmt.buffer, fmt.byteOffset, fmt.byteLength);
            const layout: WavLayout = {
                channels: fv.getUint16(2, true),
                sampleRate: fv.getUint32(4, true),
                byteRate: fv.getUint32(8, true),
                blockAlign: fv.getUint16(12, true),
                bitsPerSample: fv.getUint16(14, true),
                fmt,
                dataOffset: body,
                // A streamed WAV may declare 0 or 0xFFFFFFFF; trust the bytes we have.
                dataSize: Math.min(size || bytes.byteLength - body, bytes.byteLength - body),
            };
            return layout.byteRate > 0 && layout.blockAlign > 0 ? layout : null;
        }
        offset = body + size + (size % 2);
    }
    return null;
}

/** Duration of the PCM payload in seconds. */
export function wavDurationSeconds(layout: WavLayout): number {
    return layout.dataSize / layout.byteRate;
}

function wavClip(bytes: Uint8Array, layout: WavLayout, start: number, length: number): Uint8Array {
    const header = 12 + 8 + layout.fmt.byteLength + 8;
    const out = new Uint8Array(header + length);
    const view = new DataView(out.buffer);
    const put = (at: number, text: string) => {
        for (let i = 0; i < 4; i++) out[at + i] = text.charCodeAt(i);
    };
    put(0, 'RIFF');
    view.setUint32(4, out.byteLength - 8, true);
    put(8, 'WAVE');
    put(12, 'fmt ');
    view.setUint32(16, layout.fmt.byteLength, true);
    out.set(layout.fmt, 20);
    const dataHeader = 20 + layout.fmt.byteLength;
    put(dataHeader, 'data');
    view.setUint32(dataHeader + 4, length, true);
    out.set(bytes.subarray(layout.dataOffset + start, layout.dataOffset + start + length), header);
    return out;
}

/**
 * Cut a WAV into clips Meta accepts, on sample-frame boundaries.
 *
 * Returns the original bytes as a single clip when they already fit. Each clip
 * carries its offset so turn timings can be shifted back onto the whole recording.
 */
export function splitWavForMeta(
    bytes: Uint8Array,
): { clips: { audio: Uint8Array; offsetMs: number }[]; layout: WavLayout | null } {
    const layout = parseWav(bytes);
    if (!layout) return { clips: [{ audio: bytes, offsetMs: 0 }], layout: null };
    const fits =
        wavDurationSeconds(layout) <= META_ASR_MAX_CLIP_SECONDS &&
        bytes.byteLength <= META_ASR_MAX_CLIP_BYTES;
    if (fits) return { clips: [{ audio: bytes, offsetMs: 0 }], layout };
    const byDuration = Math.floor(layout.byteRate * META_ASR_MAX_CLIP_SECONDS);
    const perClip =
        Math.floor(Math.min(byDuration, META_ASR_MAX_CLIP_BYTES - 1024) / layout.blockAlign) *
        layout.blockAlign;
    const clips: { audio: Uint8Array; offsetMs: number }[] = [];
    for (let start = 0; start < layout.dataSize; start += perClip) {
        const length = Math.min(perClip, layout.dataSize - start);
        clips.push({
            audio: wavClip(bytes, layout, start, length),
            offsetMs: Math.round((start / layout.byteRate) * 1000),
        });
    }
    return { clips, layout };
}

/**
 * Merge per-clip Meta payloads into one, as if Meta had transcribed the whole file.
 *
 * Turn times are shifted by each clip's offset. Speaker labels are made per-clip
 * (`A@part2`) when there is more than one clip: Meta assigns labels within a single
 * request, so "A" in clip 1 and "A" in clip 2 are not known to be the same person,
 * and merging them would invent an attribution.
 */
export function mergeMetaClipPayloads(
    parts: { payload: Record<string, unknown>; offsetMs: number }[],
): Record<string, unknown> {
    if (parts.length === 1) return parts[0].payload;
    const turns: MetaTurn[] = [];
    const texts: string[] = [];
    let duration = 0;
    parts.forEach(({ payload, offsetMs }, index) => {
        if (typeof payload.transcript === 'string' && payload.transcript.trim()) {
            texts.push(payload.transcript.trim());
        }
        const ms = Number(payload.audioDurationMs);
        if (Number.isFinite(ms) && ms > 0) duration += ms;
        for (const turn of (Array.isArray(payload.turns) ? payload.turns : []) as MetaTurn[]) {
            turns.push({
                ...turn,
                startMs: Number(turn.startMs) + offsetMs,
                endMs: Number(turn.endMs) + offsetMs,
                speaker:
                    typeof turn.speaker === 'string' && turn.speaker.trim() !== ''
                        ? `${turn.speaker}@part${index + 1}`
                        : turn.speaker,
            });
        }
    });
    return {
        transcript: texts.join(' '),
        turns,
        ...(duration > 0 ? { audioDurationMs: duration } : {}),
    };
}

/** One detected speech turn, as Meta reports it. */
interface MetaTurn {
    turnId?: number;
    startMs?: number;
    endMs?: number;
    transcript?: string;
    speaker?: string | null;
}

/**
 * Normalize a Muse Voice Transcribe response into the shared result shape.
 *
 * Meta reports TURN-level boundaries (`startMs`/`endMs`) and states plainly that
 * word-level timestamps are not available, so a turn maps to exactly one segment.
 * That is coarser than the fal chunk shape but needs no grouping pass, and the
 * timings are measured values rather than anything derived here.
 *
 * `transcript` at the top level is authoritative for the full text — it is present
 * in every mode, including `PUSH_TO_TALK`, where `turns` is empty — so it is passed
 * to `buildResult` rather than reconstructed by joining turns.
 */
export function normalizeMetaTranscription(
    payload: Record<string, unknown>,
): TranscriptionResult {
    const turns = Array.isArray(payload.turns) ? (payload.turns as MetaTurn[]) : [];
    const segments: TranscriptSegment[] = [];

    for (const turn of turns) {
        const text = typeof turn.transcript === 'string' ? turn.transcript.trim() : '';
        if (!text) continue;
        const startMs = Number(turn.startMs);
        const endMs = Number(turn.endMs);
        if (!Number.isFinite(startMs) || !Number.isFinite(endMs)) continue;
        const range = toTimeRange(startMs / 1000, endMs / 1000);
        if (!range) continue;
        segments.push({
            timeRange: range,
            text,
            // Present only in DIARIZATION; a label of '' or absent means unattributed
            // rather than a speaker literally named nothing.
            speaker:
                typeof turn.speaker === 'string' && turn.speaker.trim() !== ''
                    ? turn.speaker
                    : null,
            // Meta reports no per-turn confidence, so this is null rather than
            // invented — the field means "the provider did not say".
            confidence: null,
        });
    }

    const result = buildResult(segments, {
        text: typeof payload.transcript === 'string' ? payload.transcript : null,
        // Meta echoes no detected language on this response. `languageBias` is a
        // steer, not a verdict, so reporting it back would present a request
        // parameter as a measurement.
        language: null,
    });

    // Prefer the duration Meta MEASURED over the one derived from the last turn's
    // end. It is also the billed quantity ("the audio the transcription engine
    // actually processed, rounded down to whole seconds"), so a cost calculated
    // from the final turn would under-report trailing silence.
    const audioDurationMs = Number(payload.audioDurationMs);
    if (Number.isFinite(audioDurationMs) && audioDurationMs > 0) {
        return { ...result, durationSeconds: audioDurationMs / 1000 };
    }
    return result;
}

/**
 * Transcribe with Meta Muse Voice Transcribe (`POST /v1/asr/transcribe`).
 *
 * Two properties of this API shape the implementation, and neither is a choice
 * made here:
 *
 * 1. **It takes the audio bytes, not a URL.** The request is `multipart/form-data`
 *    with a JSON `request` part and an `audio` part, so this adapter fetches the
 *    presigned URL and forwards the body. Every other external transcription
 *    provider in this service is handed a URL and reads it itself, so this is the
 *    one that needs `audioUrl` to be fetchable FROM HERE rather than merely
 *    fetchable by the provider.
 * 2. **It accepts only RIFF/WAVE, mono, 16-bit PCM at 16 or 24 kHz.** There is no
 *    transcoder in this Lambda, so a non-conforming asset cannot be fixed on the
 *    way through: Meta rejects it and the refusal is surfaced with the conversion
 *    that is needed. Producing a conforming proxy is a pipeline step
 *    (`transcode`/ffmpeg), not something an invocation can do inline.
 *
 * `mode` is never `PUSH_TO_TALK`, which is Meta's default: that mode returns an
 * EMPTY `turns` array, so the transcript would arrive with no timings at all and
 * every segment-consuming node downstream would receive nothing. `ENDPOINTING`
 * finds utterance edges; `DIARIZATION` additionally attributes speakers and is
 * selected when the caller asked to diarize.
 */
export async function transcribeWithMeta(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: TranscribeInput,
): Promise<TranscriptionResult> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new TranscriptionError(
            'Meta provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }
    if (!input.audioUrl) {
        throw new TranscriptionError(
            'Meta Muse Voice Transcribe uploads the audio bytes, so it needs a fetchable ' +
                'https URL (input.audioUrl). An s3:// URI alone cannot be read here — ' +
                'presign it first, which the presign-url node does.',
            { statusCode: 422 },
        );
    }
    // Refuse a model that is not the ASR family, by name.
    //
    // Muse Spark accepts audio input and answers with text, so `deriveCapabilities`
    // marks it `transcribe` as well — correctly, since it does audio understanding —
    // and a capability-filtered picker will therefore offer it here. But
    // `/v1/asr/transcribe` serves only the voice model, so sending Muse Spark to it
    // earns a 400 that reads like a malformed request. Say which model to use instead.
    if (!resolvedModel.providerModelId.toLowerCase().startsWith('muse-voice-transcribe')) {
        throw new TranscriptionError(
            `Meta model '${resolvedModel.providerModelId}' is not served by ` +
                '/v1/asr/transcribe. Use a muse-voice-transcribe model for speech-to-text; ' +
                'Muse Spark accepts audio only as input to a chat completion.',
            { statusCode: 422 },
        );
    }

    const audio = await fetchAudioForUpload(input.audioUrl);

    // DIARIZATION when asked, ENDPOINTING otherwise. Never PUSH_TO_TALK — see the
    // docblock: it returns no turns, and turns are the timings.
    const mode = input.diarize ? 'DIARIZATION' : 'ENDPOINTING';
    const settings: Record<string, unknown> = {
        mode,
        model: resolvedModel.providerModelId,
        // The file endpoint takes a WAV container; the PCM_* encodings are the
        // realtime socket's raw-frame formats.
        audioEncoding: 'WAV',
    };
    const languageBias = metaLanguageBias(input.language);
    if (languageBias) settings.languageBias = [languageBias];

    // Meta caps a request at 32 MB and 10 minutes of audio; a longer recording is
    // transcribed clip by clip and stitched back together (see splitWavForMeta).
    const { clips, layout } = splitWavForMeta(new Uint8Array(audio));
    if (!layout && audio.byteLength > META_ASR_MAX_CLIP_BYTES) {
        throw new TranscriptionError(
            `Audio is ${audio.byteLength} bytes, past Meta's 32 MB request limit, and is ` +
                'not a PCM WAV this adapter can split. Convert it to mono 16-bit PCM WAV ' +
                'at 16 or 24 kHz, or transcribe a shorter span.',
            { statusCode: 422 },
        );
    }
    if (layout && wavDurationSeconds(layout) > 600 && clips.length > 1) {
        logger.info('Splitting audio for Meta transcription', {
            seconds: Math.round(wavDurationSeconds(layout)),
            clips: clips.length,
        });
    }

    const parts: { payload: Record<string, unknown>; offsetMs: number }[] = [];
    for (const clip of clips) {
        parts.push({
            payload: await metaTranscribeClip(apiKey, resolvedModel, settings, clip.audio, mode),
            offsetMs: clip.offsetMs,
        });
    }
    const payload = mergeMetaClipPayloads(parts);

    const result = normalizeMetaTranscription(payload);

    // Reported, not enforced: DIARIZATION is requestable and Meta labels speakers
    // within one transcription, but a single-speaker recording legitimately comes
    // back with one label. The caller reads `diarized` rather than inferring it.
    return {
        ...result,
        diarizationRequested: input.diarize ?? false,
        diarized: result.segments.some((s) => s.speaker !== null),
    };
}

/** One `POST /v1/asr/transcribe` call for audio that fits Meta's per-request caps. */
async function metaTranscribeClip(
    apiKey: string,
    resolvedModel: ResolvedModel,
    settings: Record<string, unknown>,
    audio: Uint8Array,
    mode: string,
): Promise<Record<string, unknown>> {
    const form = new FormData();
    // `type: 'application/json'` matters: the curl form in Meta's docs sets it
    // explicitly, and the part is parsed as JSON rather than as a string field.
    form.append('request', new Blob([JSON.stringify(settings)], { type: 'application/json' }));
    form.append('audio', new Blob([audio as Uint8Array<ArrayBuffer>], { type: 'audio/wav' }), 'audio.wav');

    logger.info('Transcribing via Meta', {
        providerModelId: resolvedModel.providerModelId,
        mode,
        audioBytes: audio.byteLength,
        languageBias: settings.languageBias,
    });

    let response: Response;
    try {
        response = await fetchFn(META_ASR_URL, {
            method: 'POST',
            headers: { Authorization: `Bearer ${apiKey}` },
            body: form,
        });
    } catch (err) {
        throw new TranscriptionError(`Meta request failed: ${String(err)}`, { retryable: true });
    }

    if (!response.ok) {
        const raw = await response.text().catch(() => '');
        // 400 on this endpoint is very often the WAV constraint, and the generic
        // message sends an operator to CloudWatch for something the API already
        // said. Name the conversion instead. 413 is the body cap: split audio
        // never hits it, so reaching it means a non-WAV body slipped through.
        const hint =
            response.status === 400
                ? ' Meta accepts only RIFF/WAVE mono 16-bit PCM at 16 kHz or 24 kHz, up ' +
                  'to 10 minutes per request; convert the audio before transcribing it.'
                : response.status === 413
                  ? ' Meta caps a transcription request at 32 MB.'
                  : '';
        throw new TranscriptionError(
            `Meta returned ${response.status}: ${raw.slice(0, 300)}${hint}`,
            // 429 and 5xx are worth another attempt; a rejected format never is.
            { retryable: response.status === 429 || response.status >= 500 },
        );
    }

    const raw = await response.text();
    try {
        return JSON.parse(raw) as Record<string, unknown>;
    } catch {
        throw new TranscriptionError(`Meta returned non-JSON: ${raw.slice(0, 200)}`);
    }
}

/**
 * Fetch the audio to upload, refusing anything past the buffering bound.
 *
 * `audioUrl` is caller-supplied and this worker runs inside the VPC, so the fetch
 * goes through the shared safe fetch (`safe-fetch.ts`): https only, every resolved
 * address public with the connection pinned to it, redirects re-validated, one
 * deadline. `Content-Length` is checked before the body is read where the server
 * reports it, so an oversized object is refused without downloading it; the
 * streamed count covers a chunked response that declared no length.
 */
async function fetchAudioForUpload(audioUrl: string): Promise<ArrayBuffer> {
    let downloaded;
    try {
        downloaded = await safeDownload(audioUrl, {
            maxBytes: META_ASR_MAX_AUDIO_BYTES,
            timeoutMs: META_ASR_AUDIO_FETCH_TIMEOUT_MS,
            transport: injectedTransport(fetchFn),
        });
    } catch (err) {
        if (!(err instanceof SafeFetchError)) throw err;
        if (err.code === 'TOO_LARGE') {
            throw new TranscriptionError(
                `Audio is past the ${META_ASR_MAX_AUDIO_BYTES}-byte upload bound for Meta ` +
                    'transcription. Transcribe a shorter span, or use a provider that reads the ' +
                    'object itself.',
                { statusCode: 422 },
            );
        }
        if (err.code === 'HTTP_STATUS') {
            throw new TranscriptionError(
                `Could not fetch the audio to upload: ${err.upstreamStatus}. A presigned URL may ` +
                    'have expired before the job ran.',
                { retryable: (err.upstreamStatus ?? 0) >= 500 },
            );
        }
        throw new TranscriptionError(`Could not fetch the audio to upload: ${err.message}`, {
            // A refused URL (scheme, address) is a caller error that will not change.
            ...(err.retryable ? { retryable: true } : { statusCode: 422 }),
        });
    }
    const { bytes } = downloaded;
    return bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer;
}

/**
 * Map a language code to the language NAME Meta's `languageBias` expects.
 *
 * Meta takes names (`["English", "French"]`), not codes, and the field is an
 * explicit hint rather than a constraint. An unmapped code is therefore OMITTED
 * rather than passed through: sending `"en-US"` where a name is expected would at
 * best be ignored and at worst bias toward nothing, and omitting it lets the model
 * detect the language on its own — which is the documented behaviour with no bias.
 *
 * Deliberately small. It covers the codes this platform actually sets and grows on
 * evidence; a hand-built table of all 25 supported languages would be inventing
 * mappings nobody has exercised.
 */
export function metaLanguageBias(language: string | undefined): string | null {
    if (!language) return null;
    const primary = language.trim().toLowerCase().split(/[-_]/)[0];
    const names: Record<string, string> = {
        en: 'English',
        fr: 'French',
        de: 'German',
        es: 'Spanish',
        it: 'Italian',
        pt: 'Portuguese',
        nl: 'Dutch',
        hi: 'Hindi',
        ja: 'Japanese',
        ko: 'Korean',
        zh: 'Chinese',
        ar: 'Arabic',
    };
    return names[primary] ?? null;
}

export async function transcribe(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: TranscribeInput,
): Promise<TranscriptionResult> {
    switch (resolvedModel.providerId) {
        case 'fal':
            return transcribeWithFal(resolvedModel, credentials, input);
        case 'meta':
            return transcribeWithMeta(resolvedModel, credentials, input);
        case 'elevenlabs':
            // Scribe uploads the audio bytes (multipart), so it needs a fetchable
            // URL FROM HERE, like Meta — hence `audioUrl` rather than `audioS3Uri`.
            //
            // Re-thrown as `TranscriptionError` so the transcription contract in
            // `error-outcome.ts` (503 PROVIDER_UNAVAILABLE / 422 TRANSCRIPTION_FAILED,
            // with `retryable`) applies. The adapter's own `ElevenLabsError` is not a
            // name that classifier knows, so it fell through to 500 INTERNAL_ERROR
            // and was retried even for a 401 or a 422.
            try {
                return await transcribeWithElevenLabs(resolvedModel, credentials, {
                    audioUrl: input.audioUrl,
                    ...(input.language ? { language: input.language } : {}),
                    ...(input.diarize ? { diarize: input.diarize } : {}),
                    ...(typeof input.maxSpeakers === 'number'
                        ? { maxSpeakers: input.maxSpeakers }
                        : {}),
                });
            } catch (err) {
                if (err instanceof Error && err.name === 'ElevenLabsError') {
                    const e = err as Error & { statusCode?: number; retryable?: boolean };
                    // 401/402/403 describe THIS deployment's ElevenLabs credential or
                    // plan, not the platform caller. Forwarding them would tell a
                    // caller with a valid session that they are unauthenticated, so
                    // they answer as a bad gateway instead.
                    const statusCode =
                        e.statusCode === 401 || e.statusCode === 402 || e.statusCode === 403
                            ? 502
                            : e.statusCode;
                    throw new TranscriptionError(e.message, {
                        ...(statusCode !== undefined ? { statusCode } : {}),
                        retryable: e.retryable === true,
                    });
                }
                throw err;
            }
        case 'internal':
            // Dispatched on providerId here and on TRANSPORT below, because every
            // internal model shares `providerId: 'internal'` while the thing that
            // decides how to reach it is `transport`. The workplan calls this
            // "transport-dispatched", which it is — one level down.
            switch (resolvedModel.transport) {
                case 'internal-lambda':
                    return transcribeWithInternalLambda(resolvedModel, input);
                case 'internal-sagemaker':
                    // A self-hosted transcription model (MOSS) runs on a SageMaker
                    // async endpoint: minutes of GPU wall clock for a long window, which
                    // no synchronous invoke survives. Refused here with its own message
                    // — the default ("provider does not support transcription") would be
                    // actively misleading, since the provider does and only this
                    // transport is async-only — pointing the caller at the transport
                    // that works.
                    throw new TranscriptionError(
                        "The 'internal-sagemaker' transcription transport is " +
                            'asynchronous — resubmit the same /invoke request with ' +
                            '?async=true (or "async": true) and collect the result from ' +
                            'GET /v1/models/jobs/{jobId}, which a wait-for-async-job node ' +
                            'does for you.',
                        { statusCode: 422 },
                    );
                default:
                    // `transport` is optional on the catalog entry and defaults to
                    // `http-openai` when absent, which for an internal model means the
                    // entry was never rendered by the audio registry. A wiring fault, so
                    // it says so instead of blaming the request.
                    throw new TranscriptionError(
                        `Internal model '${resolvedModel.providerModelId}' declares transport ` +
                            `'${resolvedModel.transport ?? 'none'}', which is not an internal ` +
                            'transport. The catalog entry is mis-rendered.',
                        { statusCode: 500 },
                    );
            }
        case 'huggingface':
            // Hugging Face speech-to-text runs on the transcription processor, queued
            // under the router with a durable handle.
            throw new TranscriptionError(
                "Provider 'huggingface' transcribes asynchronously — resubmit the same /invoke " +
                    'request with ?async=true (or "async": true) and collect the result from ' +
                    'GET /v1/models/jobs/{jobId}, which a wait-for-async-job node does for you.',
                { statusCode: 422 },
            );
        case 'aws-transcribe':
            // Not a shortcoming of this adapter: batch Transcribe takes 15–40 s on
            // even a short clip, past the API Gateway integration ceiling, so it
            // cannot answer inside a synchronous invoke. Named explicitly so the
            // caller is pointed at the transport that works instead of reading this
            // as "no transcription support".
            throw new TranscriptionError(
                "Provider 'aws-transcribe' is asynchronous — resubmit the same " +
                    '/invoke request with ?async=true (or "async": true) and collect the ' +
                    'result from GET /v1/models/jobs/{jobId}, which a wait-for-async-job ' +
                    'node does for you.',
                { statusCode: 422 },
            );
        default:
            throw new TranscriptionError(
                `Provider '${resolvedModel.providerId}' does not support audio transcription`,
                { statusCode: 422 },
            );
    }
}

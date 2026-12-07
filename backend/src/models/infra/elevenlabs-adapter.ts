/**
 * ElevenLabs media adapter — text-to-speech, sound effects, music, and
 * speech-to-text, against ElevenLabs' own API.
 *
 * Why this calls ElevenLabs' REST API directly rather than going through the
 * Vercel AI SDK: `provider-adapters.ts` maps models onto the SDK's language and
 * embedding interfaces, and ElevenLabs has neither. The SDK does have speech and
 * transcription interfaces (`experimental_generateSpeech`, `experimental_transcribe`)
 * and an `@ai-sdk/elevenlabs` provider, but it is not used here, because:
 *   - This service is on `ai` 4.x. The only `@ai-sdk/elevenlabs` release for that
 *     line (0.0.3) supports transcription only; text-to-speech and realtime Scribe
 *     need an SDK major upgrade for the whole service.
 *   - Even the current provider covers only text-to-speech and Scribe. Sound
 *     effects (`/v1/sound-generation`) and music (`/v1/music`) have no SDK surface.
 *   - Its transcription uploads the audio as a multipart file. This adapter sends
 *     Scribe a `source_url` so the Lambda never buffers the media.
 *   - Catalog discovery, the non-billable key check, and mapping billing and auth
 *     failures onto this service's error codes are not SDK concerns anyway.
 * Revisit when the service moves to a current AI SDK major. Text-to-speech, and
 * realtime Scribe via `experimental_streamTranscribe`, could then move to the
 * native provider, with the rest staying here.
 *
 * The API shape it handles: authentication is a bare `xi-api-key` header, not
 * `Authorization: Bearer`. Each capability is its own endpoint
 * (`/v1/text-to-speech/{voice_id}`, `/v1/sound-generation`, `/v1/music`,
 * `/v1/speech-to-text`), and the generation endpoints return raw audio BYTES
 * rather than a JSON envelope with a hosted URL. It follows the same pattern as
 * `fal-media-adapter.ts` and the fal/Meta arms of `transcription-adapters.ts`.
 *
 * ElevenLabs is a first-class `ProviderType` (`elevenlabs`) rather than a `custom`
 * endpoint because the destination profile, the invocation path, the catalog sync
 * and the transcription dispatcher all have to know its protocol shape to gate,
 * discover and translate correctly — a `custom` endpoint supplies none of that.
 *
 * Two distinct surfaces live here because they answer different callers:
 *   - {@link generateElevenLabsAudio} serves the async audio-generation job worker
 *     (TTS, sound effects, music) and returns raw bytes the worker stores.
 *   - {@link transcribeWithElevenLabs} serves the transcription dispatcher and
 *     folds the word-shaped response into the shared {@link TranscriptionResult}.
 *
 * AWS SDK imports are allowed in the infra/ layer.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { ELEVENLABS_QUOTA_CODES } from '../domain/elevenlabs-errors.js';
import type {
    ProviderCredentials,
    ResolvedModel,
    TimeRange,
    TranscriptSegment,
    TranscriptWord,
    TranscriptionResult,
} from '../domain/models.js';

const logger = new Logger({ serviceName: 'models-elevenlabs' });

/**
 * ElevenLabs' production host.
 *
 * The API also publishes region-resident hosts (`api.us.elevenlabs.io`,
 * `api.eu.residency.elevenlabs.io`, and others) for data-residency customers. A
 * tenant that needs one sets it as the credential's `endpoint`, which every call
 * below reads through `credentials?.endpoint ?? ELEVENLABS_BASE_URL` — the same
 * override the fal and Meta paths honour.
 */
export const ELEVENLABS_BASE_URL = 'https://api.elevenlabs.io';

/**
 * The default voice used when a text-to-speech request names none.
 *
 * TTS requires a voice id in the URL path, but the platform's generation modes
 * (and the model picker) address a MODEL, not a voice — a caller asks for
 * `eleven_multilingual_v2`, not for "George". A default keeps a bare prompt
 * invocable; a caller who wants a specific voice passes `input.voiceId`. This
 * is ElevenLabs' own documented sample voice ("George"), so it is present on
 * every account rather than a value that 404s.
 */
export const ELEVENLABS_DEFAULT_VOICE_ID = 'JBFqnCBsd6RMkjVDRZzb';

/**
 * The shape a voice id must have before it becomes a URL path segment.
 *
 * Kept identical to the `input.voiceId` rule in `api/models.ts`; it is restated
 * rather than imported because the API layer does not depend on infra.
 */
export const ELEVENLABS_VOICE_ID_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/** OTIO timebase for provider timings — seconds, matching every other segment producer. */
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

/** An ElevenLabs call failed. `retryable` drives the caller's retry policy. */
export class ElevenLabsError extends Error {
    readonly statusCode: number | undefined;
    readonly retryable: boolean;
    /**
     * The provider's identifier-shaped error code (`detail.status` etc., see
     * `providerErrorCode`), or null. Carried because the HTTP status alone is
     * ambiguous: ElevenLabs answers an exhausted character quota with 401
     * `quota_exceeded`, the same status as a revoked key.
     */
    readonly providerCode: string | null;

    constructor(
        message: string,
        opts: { statusCode?: number; retryable?: boolean; providerCode?: string | null } = {},
    ) {
        super(message);
        this.name = 'ElevenLabsError';
        this.statusCode = opts.statusCode;
        this.retryable = opts.retryable ?? false;
        this.providerCode = opts.providerCode ?? null;
    }
}

/**
 * Decide whether an ElevenLabs failure is worth retrying.
 *
 * 5xx and 429 are the transient cases. 429 in particular is expected under load:
 * the API meters CONCURRENCY per plan tier (see the models doc), so a burst past
 * the tier's limit is queued or refused rather than being a permanent fault. A
 * 422 is a rejected request (bad model id, over the character limit) and never
 * retried; a 401 is a credential problem and likewise terminal.
 */
function isRetryableFailure(status: number, providerCode: string | null = null): boolean {
    if (providerCode !== null && ELEVENLABS_QUOTA_CODES.has(providerCode)) return false;
    return status >= 500 || status === 429;
}

/** The classified error for a non-2xx response: status, provider code and retry verdict. */
function failureError(what: string, status: number, raw: string): ElevenLabsError {
    const providerCode = providerErrorCode(raw);
    return new ElevenLabsError(`${what} ${describeFailure(status, raw)}`, {
        statusCode: status,
        retryable: isRetryableFailure(status, providerCode),
        providerCode,
    });
}

/**
 * Per-call time bounds. Every call here runs inside the async job worker (900s
 * Lambda ceiling) and, for transcription, also the synchronous API function; a
 * provider that accepts the connection and then stalls must end as a classified,
 * retryable `ElevenLabsError` before the Lambda is killed, not as a timeout that
 * records nothing. Generation and Scribe get 10 minutes (music can run for
 * minutes; Scribe on long audio likewise). The signal also covers reading the
 * response body.
 */
export const ELEVENLABS_REQUEST_TIMEOUT_MS = 10 * 60 * 1000;

/** Read a body, turning an abort or network failure mid-stream into a retryable error. */
async function readBody<T>(read: () => Promise<T>, what: string): Promise<T> {
    try {
        return await read();
    } catch (err) {
        throw new ElevenLabsError(`${what} failed while reading the response: ${String(err)}`, {
            retryable: true,
        });
    }
}

/**
 * The provider's machine-readable error code from a failure body, and nothing else.
 *
 * ElevenLabs errors look like `{detail: {type, code, status, message}}`. The body is
 * deliberately NOT copied into the error message: a 422 can echo the request (the
 * text being spoken, a transcript edit instruction), and that message travels to
 * logs, job records and events. Only `code` (falling back to `status`, then `type`)
 * is kept, and only if it looks like an identifier, so free text cannot slip through
 * a field that happens to be a sentence.
 */
export function providerErrorCode(raw: string): string | null {
    let parsed: unknown;
    try {
        parsed = JSON.parse(raw);
    } catch {
        return null;
    }
    const detail =
        parsed && typeof parsed === 'object'
            ? (parsed as Record<string, unknown>).detail
            : undefined;
    if (!detail || typeof detail !== 'object' || Array.isArray(detail)) return null;
    const d = detail as Record<string, unknown>;
    for (const candidate of [d.code, d.status, d.type]) {
        if (typeof candidate === 'string' && /^[a-z0-9_]{1,64}$/i.test(candidate)) {
            return candidate;
        }
    }
    return null;
}

/** `returned 422 (invalid_voice_id)` — the status plus the code, when one is available. */
function describeFailure(status: number, raw: string): string {
    const code = providerErrorCode(raw);
    return code ? `returned ${status} (${code})` : `returned ${status}`;
}

// ─── Audio generation (TTS / sound effects / music) ───────────────────

/** Which ElevenLabs generation surface a model addresses. */
export type ElevenLabsAudioKind = 'tts' | 'sound-effects' | 'music';

/**
 * Classify a model id to its generation surface.
 *
 * The endpoint is not derivable from the modality — every one of these is
 * audio-out — so it is read from the model id family instead: `scribe_*` is
 * transcription (handled elsewhere), `music_*` composes, `eleven_text_to_sound_*`
 * makes sound effects, and everything else in the `eleven_*` family is
 * text-to-speech. Returns null for an id that matches no family, so the caller
 * fails with the id named rather than sending it to the wrong endpoint.
 */
export function classifyElevenLabsAudioModel(providerModelId: string): ElevenLabsAudioKind | null {
    const id = providerModelId.trim().toLowerCase();
    if (id.startsWith('music_')) return 'music';
    if (id.startsWith('eleven_text_to_sound')) return 'sound-effects';
    // Voice changer (`*_sts_*`, speech-to-speech) and voice design (`*_ttv_*`,
    // text-to-voice) share the `eleven_` prefix but are different endpoints with
    // different inputs; neither is a text-to-speech engine. Live catalog discovery
    // registers them, so they must be refused by name rather than sent to
    // `/v1/text-to-speech`, where they fail with an unhelpful 400.
    if (/(^|_)(sts|ttv)(_|$)/.test(id)) return null;
    if (id.startsWith('eleven_')) return 'tts';
    return null;
}

/** Input to an ElevenLabs audio-generation call. */
export interface ElevenLabsAudioInput {
    /** The prompt: the text to speak, the sound to describe, or the song to compose. */
    prompt: string;
    /**
     * Voice id for text-to-speech. Ignored by sound effects and music, which take
     * no voice. Defaults to {@link ELEVENLABS_DEFAULT_VOICE_ID} when absent.
     */
    voiceId?: string;
    /**
     * Requested duration in seconds. Honoured by sound effects (0.5–30s) and music
     * (converted to `music_length_ms`); text-to-speech length follows the text and
     * ignores this.
     */
    durationSeconds?: number;
    /**
     * Extra endpoint-specific fields, merged last over the derived body.
     *
     * ElevenLabs' three generation endpoints have divergent bodies (voice settings,
     * `prompt_influence`, `composition_plan`, `force_instrumental`), and an
     * allowlist here would make every new field a code change. A caller that knows
     * its endpoint can pass its own fields; the shared fields above stay defaults.
     */
    extra?: Record<string, unknown>;
}

/** One generated audio artifact, as raw bytes. */
export interface ElevenLabsAudioResult {
    kind: ElevenLabsAudioKind;
    bytes: Buffer;
    /** Content-Type the API reported (`audio/mpeg`, `audio/wav`, …). */
    contentType: string | null;
    /**
     * Characters of input text, for text-to-speech and sound effects — the unit
     * ElevenLabs bills on. Absent for music, which is not character-priced.
     */
    characters: number | null;
    /** Duration the request asked the provider for, when one was actually sent. */
    durationSeconds: number | null;
}

/**
 * Build the request URL, body and headers for one audio-generation call.
 *
 * Separated from the fetch so a test can assert the request shape without a mock
 * server, and so the three endpoints' divergent shapes are decided in one place.
 */
export function buildElevenLabsAudioRequest(
    resolvedModel: ResolvedModel,
    input: ElevenLabsAudioInput,
    base: string,
): { url: string; body: Record<string, unknown> } {
    const kind = classifyElevenLabsAudioModel(resolvedModel.providerModelId);
    const modelId = resolvedModel.providerModelId;

    if (kind === 'sound-effects') {
        const body: Record<string, unknown> = { text: input.prompt, model_id: modelId };
        // 0.5–30s per the API; out-of-range is dropped rather than clamped so the
        // API decides, and an absent duration lets it pick the optimal length.
        if (
            typeof input.durationSeconds === 'number' &&
            input.durationSeconds >= 0.5 &&
            input.durationSeconds <= 30
        ) {
            body.duration_seconds = input.durationSeconds;
        }
        return { url: `${base}/v1/sound-generation`, body: { ...body, ...(input.extra ?? {}) } };
    }

    if (kind === 'music') {
        const body: Record<string, unknown> = { prompt: input.prompt, model_id: modelId };
        // Music takes the length in MILLISECONDS, bounded 3s–600s. Converted here so
        // the platform's second-based contract holds across providers.
        if (typeof input.durationSeconds === 'number' && input.durationSeconds > 0) {
            const ms = Math.round(input.durationSeconds * 1000);
            if (ms >= 3000 && ms <= 600000) body.music_length_ms = ms;
        }
        return { url: `${base}/v1/music`, body: { ...body, ...(input.extra ?? {}) } };
    }

    // Text-to-speech. The voice id is a PATH parameter, not a body field, and is
    // required — hence the default. `model_id` in the body selects the engine.
    //
    // Validated HERE as well as at the API schema, because this adapter is the last
    // point before the id becomes a path segment: `encodeURIComponent('..')` is still
    // `..`, which the URL parser resolves — `voiceId: '..'` would POST to `/v1/`.
    const voiceId = input.voiceId ?? ELEVENLABS_DEFAULT_VOICE_ID;
    if (!ELEVENLABS_VOICE_ID_PATTERN.test(voiceId)) {
        throw new ElevenLabsError(
            'ElevenLabs voiceId must be 1-64 letters, digits, underscores or hyphens',
            { statusCode: 422 },
        );
    }
    const body: Record<string, unknown> = { text: input.prompt, model_id: modelId };
    return {
        url: `${base}/v1/text-to-speech/${encodeURIComponent(voiceId)}`,
        body: { ...body, ...(input.extra ?? {}) },
    };
}

/**
 * Generate audio on ElevenLabs (text-to-speech, sound effects, or music).
 *
 * Synchronous against the API, which holds the connection until generation
 * finishes — fine for the async job worker that calls this, and the reason audio
 * generation is on the job path rather than behind an API Gateway integration
 * timeout, exactly as the fal media path is.
 *
 * Returns raw bytes rather than a URL because ElevenLabs streams the audio body
 * directly; there is no hosted artifact to fetch afterwards the way fal publishes
 * one.
 */
export async function generateElevenLabsAudio(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: ElevenLabsAudioInput,
): Promise<ElevenLabsAudioResult> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new ElevenLabsError(
            'ElevenLabs provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }

    const kind = classifyElevenLabsAudioModel(resolvedModel.providerModelId);
    if (kind === null) {
        throw new ElevenLabsError(
            `ElevenLabs model '${resolvedModel.providerModelId}' is not an audio-generation ` +
                'model (expected an eleven_* text-to-speech, eleven_text_to_sound_* or music_* id). ' +
                'Voice changer (*_sts_*) and voice design (*_ttv_*) models are not supported for ' +
                'generation, and a scribe_* model is reached through the transcribe path.',
            { statusCode: 422 },
        );
    }

    const base = (credentials.endpoint || ELEVENLABS_BASE_URL).replace(/\/+$/, '');
    const { url, body } = buildElevenLabsAudioRequest(resolvedModel, input, base);

    logger.info('Generating audio via ElevenLabs', {
        providerModelId: resolvedModel.providerModelId,
        kind,
        hasVoice: kind === 'tts' && Boolean(input.voiceId),
        durationSeconds: input.durationSeconds,
        // Length, never the text: a prompt can carry customer content.
        promptChars: input.prompt.length,
    });

    let response: Response;
    try {
        response = await fetchFn(url, {
            method: 'POST',
            // ElevenLabs authenticates with a bare `xi-api-key`, not a bearer token.
            headers: {
                'xi-api-key': apiKey,
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(body),
            signal: AbortSignal.timeout(ELEVENLABS_REQUEST_TIMEOUT_MS),
        });
    } catch (err) {
        // Network/DNS/timeout — always worth another attempt.
        throw new ElevenLabsError(`ElevenLabs request failed: ${String(err)}`, { retryable: true });
    }

    if (!response.ok) {
        const raw = await response.text().catch(() => '');
        throw failureError(`ElevenLabs ${kind} endpoint`, response.status, raw);
    }

    const bytes = Buffer.from(
        await readBody(() => response.arrayBuffer(), `ElevenLabs ${kind} generation`),
    );
    if (bytes.length === 0) {
        // A 200 with no body is a success the platform cannot store — the tenant
        // was billed for output that arrived empty. Surface it rather than persist
        // a zero-byte artifact that reads as a valid clip.
        throw new ElevenLabsError(
            `ElevenLabs ${kind} returned an empty audio body`,
            { statusCode: 502, retryable: true },
        );
    }

    logger.info('ElevenLabs audio generation completed', {
        providerModelId: resolvedModel.providerModelId,
        kind,
        contentType: response.headers.get('content-type'),
        sizeBytes: bytes.length,
    });

    return {
        kind,
        bytes,
        contentType: response.headers.get('content-type'),
        // TTS and sound effects bill per character of the prompt; music does not.
        // Counted by Unicode code point, not `String.length`: the latter counts
        // UTF-16 units, so every astral character (emoji, many CJK extensions) would
        // be billed twice.
        characters: kind === 'music' ? null : Array.from(input.prompt).length,
        // Only a duration the request actually CARRIED. Text-to-speech ignores it and
        // out-of-range values are dropped before sending, so echoing the caller's
        // number would record a clip length nobody asked the provider for.
        durationSeconds:
            typeof body.duration_seconds === 'number'
                ? body.duration_seconds
                : typeof body.music_length_ms === 'number'
                  ? body.music_length_ms / 1000
                  : null,
    };
}

// ─── Speech-to-text (Scribe) ──────────────────────────────────────────

/**
 * Build an OTIO `TimeRange` from start/end seconds.
 *
 * Returns null when the pair cannot describe a positive-duration range, so a
 * malformed cue is dropped rather than poisoning a whole batch — the Asset Service
 * validates segment batches all-or-nothing. Same rule the transcription adapters
 * apply.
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
        range.startTime.value / range.startTime.rate + range.duration.value / range.duration.rate
    );
}

/** One word as Scribe reports it. */
interface ScribeWord {
    text?: unknown;
    start?: unknown;
    end?: unknown;
    type?: unknown;
    speaker_id?: unknown;
    /** Natural-log probability of the word; `exp()` gives a [0,1] probability. */
    logprob?: unknown;
}

/**
 * Normalize a Scribe speech-to-text response into the shared result shape.
 *
 * Scribe returns
 * `{language_code, language_probability, text, words: [{text, start, end, type,
 * speaker_id, logprob}], audio_duration_secs}` — the same word-shaped family the
 * fal ElevenLabs endpoints return, plus three fields the fal proxy strips and this
 * direct integration keeps:
 *
 *   - `language_probability` → `languageConfidence`. A measured detection
 *     confidence, so it is reported rather than fabricated as 1.0.
 *   - per-word `logprob` → `TranscriptWord.probability` as `exp(logprob)`. This is
 *     what lets a downstream sentence confidence be derived from the mean, which
 *     the `words` field documents as the reason it must survive normalization.
 *   - `audio_duration_secs` → the authoritative billed duration, preferred over
 *     one derived from the last segment's end (which under-reports trailing
 *     silence the tenant was charged for).
 *
 * Word-level cues are too fine to be timeline segments, so words are grouped into
 * phrase cues, breaking on a speaker change or sentence-ending punctuation.
 * `type: "spacing"` entries carry no text and only pad timings, so they are
 * skipped. Each grouped range spans the first word's start to the last word's end
 * — both real measured values — so no timing is fabricated.
 */
export function normalizeScribeTranscription(
    payload: Record<string, unknown>,
): TranscriptionResult {
    const words = Array.isArray(payload.words) ? (payload.words as ScribeWord[]) : [];
    const segments: TranscriptSegment[] = [];

    let bucket:
        | { start: number; end: number; parts: string[]; speaker: string | null; words: TranscriptWord[] }
        | null = null;

    const flush = () => {
        if (!bucket) return;
        const range = toTimeRange(bucket.start, bucket.end);
        const text = bucket.parts.join(' ').replace(/\s+([,.!?;:])/g, '$1').trim();
        if (range && text) {
            segments.push({
                timeRange: range,
                text,
                speaker: bucket.speaker,
                // Cue-level confidence is the mean of its words' probabilities when
                // Scribe reported logprobs, matching how Media2Cloud derives sentence
                // confidence. Null when no word carried one, so a consumer reads "not
                // reported" rather than a fabricated score.
                confidence: bucket.words.length
                    ? bucket.words.reduce((sum, w) => sum + w.probability, 0) / bucket.words.length
                    : null,
                ...(bucket.words.length ? { words: bucket.words } : {}),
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
        if (!bucket) bucket = { start, end, parts: [], speaker, words: [] };
        bucket.parts.push(text);
        bucket.end = Math.max(bucket.end, end);

        // Per-word probability, when Scribe reported a logprob. exp(logprob) maps a
        // natural-log probability back to [0,1]; a non-finite result is dropped
        // rather than clamped, so an unreadable value cannot skew the cue mean.
        if (typeof word.logprob === 'number' && Number.isFinite(word.logprob)) {
            const probability = Math.exp(word.logprob);
            if (probability >= 0 && probability <= 1) {
                bucket.words.push({ word: text, probability, start, end });
            }
        }

        if (/[.!?]$/.test(text)) flush();
    }
    flush();

    const language = typeof payload.language_code === 'string' ? payload.language_code : null;
    const text =
        (typeof payload.text === 'string' && payload.text.trim()) ||
        segments
            .map((s) => s.text.trim())
            .filter(Boolean)
            .join(' ');

    const languageConfidence =
        typeof payload.language_probability === 'number' &&
        Number.isFinite(payload.language_probability)
            ? payload.language_probability
            : undefined;

    // Prefer the duration Scribe MEASURED over one derived from the last segment.
    // It is the billed quantity, so a cost from the final cue would under-report
    // trailing silence.
    const measuredDuration =
        typeof payload.audio_duration_secs === 'number' &&
        Number.isFinite(payload.audio_duration_secs) &&
        payload.audio_duration_secs > 0
            ? payload.audio_duration_secs
            : null;
    const durationSeconds =
        measuredDuration ??
        (segments.length ? Math.max(...segments.map((s) => rangeEndSeconds(s.timeRange))) : null);

    return {
        text,
        language,
        segments,
        durationSeconds,
        // Spread so an absent field is ABSENT, not an explicit null — the contract
        // in domain/models.ts requires that distinction.
        ...(languageConfidence !== undefined ? { languageConfidence } : {}),
    };
}

/** Input to an ElevenLabs transcription call. Mirrors the transcription adapters' shape. */
export interface ElevenLabsTranscribeInput {
    /** Publicly fetchable URL of the audio to read. */
    audioUrl: string;
    /** Optional ISO language hint; omitted lets Scribe auto-detect. */
    language?: string;
    /** Ask Scribe to label who is speaking (returns `speaker_id` per word). */
    diarize?: boolean;
    /** Hint for how many distinct speakers to expect (Scribe caps at 32). */
    maxSpeakers?: number;
}

/**
 * Transcribe with ElevenLabs Scribe (`POST /v1/speech-to-text`).
 *
 * The audio is handed over by URL (`source_url`), exactly as the fal path hands
 * over `audio_url`: ElevenLabs fetches the short-lived presigned HTTPS URL itself.
 * The audio reaches the provider either way, so this changes nothing about where
 * the data goes, and it removes what uploading the bytes cost — holding the whole
 * file in this Lambda's memory (a hard size cap well below Scribe's own) and a
 * download this service made on a caller-supplied URL. `source_url` rather than
 * `cloud_storage_url`, which ElevenLabs documents as deprecated.
 *
 * The presigned URL must outlive the request. This call is synchronous — Scribe
 * answers when the transcript is ready — so a URL valid when the call starts only
 * has to survive ElevenLabs' fetch, which happens first.
 *
 * `model_id` is a required form field. The default `scribe_v2` is not assumed here;
 * the resolved model's `providerModelId` is the Scribe model to use, which the
 * catalog stores, so no id mapping is needed.
 */
export async function transcribeWithElevenLabs(
    resolvedModel: ResolvedModel,
    credentials: ProviderCredentials | undefined,
    input: ElevenLabsTranscribeInput,
): Promise<TranscriptionResult> {
    const apiKey = credentials?.apiKey;
    if (!apiKey) {
        throw new ElevenLabsError(
            'ElevenLabs provider requires an API key from the Integration Service',
            { statusCode: 422 },
        );
    }
    if (!input.audioUrl) {
        throw new ElevenLabsError(
            'ElevenLabs Scribe fetches the audio itself, so it needs an https URL it can ' +
                'reach (input.audioUrl). Presign an s3:// object first, which the presign-url node does.',
            { statusCode: 422 },
        );
    }
    // Refuse a non-Scribe model by name. TTS/music models accept no audio input and
    // would earn a 422 that reads like a malformed request.
    if (!resolvedModel.providerModelId.toLowerCase().startsWith('scribe')) {
        throw new ElevenLabsError(
            `ElevenLabs model '${resolvedModel.providerModelId}' is not a speech-to-text model; ` +
                'use a scribe_* model for transcription.',
            { statusCode: 422 },
        );
    }

    // Validated before the request: an unusable URL is the caller's error, not a
    // provider outage, and there is no reason to hand ElevenLabs an internal address.
    const sourceUrl = assertFetchableAudioUrl(input.audioUrl);

    const base = (credentials.endpoint || ELEVENLABS_BASE_URL).replace(/\/+$/, '');

    const form = new FormData();
    form.append('model_id', resolvedModel.providerModelId);
    form.append('source_url', sourceUrl.toString());
    // Word granularity is what produces the `speaker_id`-bearing word list this
    // adapter normalizes; the phrase grouping happens here, not at the API.
    form.append('timestamps_granularity', 'word');
    if (input.language) form.append('language_code', input.language);
    if (input.diarize) {
        form.append('diarize', 'true');
        if (typeof input.maxSpeakers === 'number' && input.maxSpeakers > 0) {
            // Scribe caps at 32 speakers; a larger hint is clamped rather than
            // rejected so a caller's over-estimate does not fail the request.
            form.append('num_speakers', String(Math.min(input.maxSpeakers, 32)));
        }
    }

    logger.info('Transcribing via ElevenLabs Scribe', {
        providerModelId: resolvedModel.providerModelId,
        // The host only: the path and query of a presigned URL carry its signature.
        sourceHost: sourceUrl.hostname,
        hasLanguageHint: Boolean(input.language),
        diarizeRequested: Boolean(input.diarize),
    });

    let response: Response;
    try {
        response = await fetchFn(`${base}/v1/speech-to-text`, {
            method: 'POST',
            headers: { 'xi-api-key': apiKey },
            body: form,
            signal: AbortSignal.timeout(ELEVENLABS_REQUEST_TIMEOUT_MS),
        });
    } catch (err) {
        throw new ElevenLabsError(`ElevenLabs request failed: ${String(err)}`, { retryable: true });
    }

    const raw = await readBody(() => response.text(), 'ElevenLabs Scribe');
    if (!response.ok) {
        throw failureError('ElevenLabs Scribe', response.status, raw);
    }

    let payload: Record<string, unknown>;
    try {
        payload = JSON.parse(raw) as Record<string, unknown>;
    } catch {
        throw new ElevenLabsError(`ElevenLabs Scribe returned a non-JSON body (${raw.length} bytes)`);
    }

    const result = normalizeScribeTranscription(payload);
    const diarized = result.segments.some((segment) => Boolean(segment.speaker));
    if (input.diarize && !diarized) {
        logger.warn('Diarization was requested but Scribe returned no speaker labels', {
            providerModelId: resolvedModel.providerModelId,
            segments: result.segments.length,
        });
    }
    logger.info('ElevenLabs transcription normalized', {
        providerModelId: resolvedModel.providerModelId,
        segments: result.segments.length,
        durationSeconds: result.durationSeconds,
        language: result.language,
        diarized,
    });
    return { ...result, diarizationRequested: Boolean(input.diarize), diarized };
}

/**
 * Refuse an audio URL this service must not fetch on a caller's behalf.
 *
 * Scribe is handed `audioUrl` and fetches it from ElevenLabs' network, so this
 * service no longer makes that request itself. The check stays as input validation:
 * every legitimate caller passes a presigned S3 or CloudFront URL, which is always
 * `https` on a public DNS name, and anything else is a caller mistake worth a 422
 * rather than an opaque provider refusal — or an internal hostname disclosed to a
 * third party. The rule is narrow:
 *
 *   - `https:` only;
 *   - no credentials in the URL;
 *   - no `localhost` / `*.localhost` / `*.internal` / `*.local` names;
 *   - no IP-literal hosts at all (IPv4 or IPv6) — a presigned URL never uses one,
 *     and refusing all literals avoids enumerating every private, loopback,
 *     link-local and mapped range (and their alternative encodings).
 *
 * A public name that resolves to a private address is not caught here; it would be
 * resolved on ElevenLabs' network, not this one.
 */
export function assertFetchableAudioUrl(audioUrl: string): URL {
    let url: URL;
    try {
        url = new URL(audioUrl);
    } catch {
        throw new ElevenLabsError('input.audioUrl is not a valid URL', { statusCode: 422 });
    }
    const refuse = (why: string): never => {
        throw new ElevenLabsError(`input.audioUrl is not fetchable: ${why}`, { statusCode: 422 });
    };
    if (url.protocol !== 'https:') refuse('only https URLs are accepted');
    if (url.username || url.password) refuse('URLs with embedded credentials are not accepted');
    const host = url.hostname.toLowerCase().replace(/\.$/, '');
    if (
        host === 'localhost' ||
        host.endsWith('.localhost') ||
        host.endsWith('.internal') ||
        host.endsWith('.local')
    ) {
        refuse('local and internal hostnames are not accepted');
    }
    // IPv6 literals arrive bracketed; IPv4 (including the dotted forms WHATWG
    // normalises decimal/hex/octal into) ends in a numeric label.
    if (host.startsWith('[') || /^\d+(\.\d+){3}$/.test(host) || /^\d+$/.test(host)) {
        refuse('IP-address hosts are not accepted; use a presigned https URL');
    }
    return url;
}


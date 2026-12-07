/**
 * Amazon Transcribe (batch) adapter — submit and read, never poll.
 *
 * Why this is a separate module from `transcription-adapters.ts`: that file is
 * fetch-only and synchronous. Batch Transcribe is neither. It takes 15–40 s on
 * even a short clip, which is past the API Gateway integration ceiling, so this
 * provider is submit-then-read: `POST /transcribe` starts a job and returns a
 * `jobId`, and the caller comes back later for the result. Nothing in this
 * service or in a pipeline node waits in a loop — the pipeline is resumed by the
 * `Transcribe Job State Change` EventBridge event, which the async-job router
 * already listens for.
 *
 * Why Amazon Transcribe at all: it is the only speech-to-text this account can
 * run with no third-party API key, the only one that returns real per-cue
 * timings (Bedrock's speech models return text with no timestamps, and inventing
 * timings from text length is exactly the fabricated correctness this codebase
 * refuses), and the only one that accepts the mp3 proxies and AAC stems the
 * platform actually produces (Transcribe *streaming* accepts only pcm/flac/
 * ogg-opus, so it would work on almost no real asset).
 *
 * ## The job name carries the tenant, by necessity
 *
 * A `Transcribe Job State Change` event's `detail` is only
 * `{TranscriptionJobName, TranscriptionJobStatus}` (plus `FailureReason` on
 * failure). There is no `userMetadata`, and `StartTranscriptionJob` has no
 * UserMetadata parameter — resource tags are not echoed on the event either. So
 * unlike MediaConvert, which correlates through `UserMetadata`, the job NAME is
 * the only correlation channel Transcribe gives us. {@link buildTranscriptionJobName}
 * therefore encodes the tenant into the name, and
 * {@link parseTenantFromTranscriptionJobName} recovers it. The completion router
 * uses the same parse (see `async_job_router/correlation.py`), and reads here
 * verify the parsed tenant equals the caller's, answering 404 — not 403 — on a
 * mismatch, so one tenant cannot even confirm another's job exists.
 *
 * The name is base64url so it stays inside Transcribe's `[0-9a-zA-Z._-]`
 * character class, and `.` is the separator precisely because `.` is not in the
 * base64url alphabet, so the split is unambiguous.
 *
 * ## No output bucket
 *
 * `OutputBucketName` is deliberately omitted. Transcribe then writes to a
 * service-managed bucket and `GetTranscriptionJob` hands back a presigned
 * `TranscriptFileUri` this Lambda can `fetch()`. That is one less bucket, one
 * less write grant, and no lifecycle policy to own.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { createHash } from 'node:crypto';
import {
    TranscribeClient,
    StartTranscriptionJobCommand,
    GetTranscriptionJobCommand,
    type TranscriptionJob,
} from '@aws-sdk/client-transcribe';
import type {
    TranscriptSegment,
    TranscriptWord,
    TranscriptionResult,
} from '../domain/models.js';
import { TranscriptionError, toTimeRange } from './transcription-adapters.js';

const logger = new Logger({ serviceName: 'models-transcribe-jobs' });

/** The provider id this adapter serves. */
export const AWS_TRANSCRIBE_PROVIDER_ID = 'aws-transcribe';

/** Marks a job name as one this platform created, and pins the name grammar. */
const JOB_NAME_PREFIX = 'mltx';

/** Separator — chosen because `.` cannot appear in base64url. */
const JOB_NAME_SEP = '.';

/**
 * Media formats batch Transcribe accepts.
 *
 * Checked up front so an unsupported derivative fails immediately with a message
 * naming the extension, rather than as an opaque job failure minutes later.
 */
const SUPPORTED_MEDIA_EXTENSIONS: ReadonlySet<string> = new Set([
    'amr',
    'flac',
    'm4a',
    'mp3',
    'mp4',
    'ogg',
    'webm',
    'wav',
]);

// ─── Injectable seams for tests ───────────────────────────────────────

let clientOverride: TranscribeClient | null = null;
/**
 * One client PER REGION, not one client.
 *
 * A single cached instance returned whatever region it was first built with, and
 * Lambda reuses the module across invocations — so in a warm container the first
 * region seen won and every later call silently used it. Keyed by the resolved
 * region, a caller asking for another one gets a client that actually talks to it.
 */
const clientsByRegion = new Map<string, TranscribeClient>();
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

/** Visible for testing — inject a mocked TranscribeClient. */
export function _setTranscribeClient(client: TranscribeClient | null): void {
    clientOverride = client;
    clientsByRegion.clear();
}

/** Visible for testing — inject a mock fetch for the transcript download. */
export function _setTranscriptFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

/** Reset both seams to their real implementations. */
export function _resetTranscribeSeams(): void {
    clientOverride = null;
    clientsByRegion.clear();
    fetchFn = globalThis.fetch;
}

function client(region?: string): TranscribeClient {
    if (clientOverride) return clientOverride;
    const resolvedRegion = region || process.env.AWS_REGION || 'us-east-1';
    let existing = clientsByRegion.get(resolvedRegion);
    if (!existing) {
        existing = new TranscribeClient({ region: resolvedRegion });
        clientsByRegion.set(resolvedRegion, existing);
    }
    return existing;
}

/**
 * Visible for testing — resolve a REAL client through the cache.
 *
 * The other seams replace the factory, so they cannot observe the caching itself.
 * Reaching the factory is the only way to assert that two regions do not share one
 * client, which is the defect this exists to pin.
 */
export function _clientForTest(region?: string): TranscribeClient {
    return client(region);
}

// ─── Job naming (the tenant correlation channel) ───────────────────────

function base64UrlEncode(value: string): string {
    return Buffer.from(value, 'utf8')
        .toString('base64')
        .replace(/\+/g, '-')
        .replace(/\//g, '_')
        .replace(/=+$/, '');
}

function base64UrlDecode(value: string): string | null {
    if (!/^[A-Za-z0-9_-]+$/.test(value)) return null;
    try {
        const padded = value.replace(/-/g, '+').replace(/_/g, '/');
        const decoded = Buffer.from(padded, 'base64').toString('utf8');
        // Reject a payload that does not round-trip: base64 decoding is lenient
        // and would otherwise accept names this platform never produced.
        return base64UrlEncode(decoded) === value ? decoded : null;
    } catch {
        return null;
    }
}

/**
 * Build a Transcribe job name that carries its tenant.
 *
 * Shape: `mltx.{base64url(tenantId)}.{32 hex}`. The tenant segment is what the
 * completion router and the read path use to scope the job; the third segment is
 * the job's identity.
 *
 * With no `seed` the third segment is random, so the name is unguessable and
 * unique per submission — right for an ad-hoc API call, where each request IS a
 * new unit of work.
 *
 * With a `seed` it is a truncated SHA-256 of that seed, so the same unit of work
 * always produces the same name. StartTranscriptionJob has no client token, so
 * the job name is Transcribe's ONLY idempotency control: a retry that rebuilds
 * the same name is rejected as a duplicate instead of starting a second billable
 * job (see the ConflictException arm in {@link startTranscriptionJob}).
 *
 * The grammar is deliberately unchanged. Both parsers of this name — the
 * `/^[0-9a-f]{32}$/` test below and `_TRANSCRIBE_JOB_UUID_RE` in the pipelines
 * `async_job_router` — require exactly 32 lowercase hex characters, and a
 * truncated hex digest satisfies both. Anything wider, or base64, and every
 * completion event for our own jobs would be silently dropped as "not ours".
 *
 * @throws {TranscriptionError} when the name would exceed Transcribe's 200-char
 *   limit, which can only happen for an implausibly long tenant id — better a
 *   named 422 than an SDK validation error.
 */
export function buildTranscriptionJobName(tenantId: string, seed?: string): string {
    if (!tenantId) {
        throw new TranscriptionError('tenantId is required to name a transcription job', {
            statusCode: 422,
        });
    }
    const identity = seed
        ? createHash('sha256').update(seed).digest('hex').slice(0, 32)
        : globalThis.crypto.randomUUID().replace(/-/g, '');
    const name = [JOB_NAME_PREFIX, base64UrlEncode(tenantId), identity].join(JOB_NAME_SEP);
    if (name.length > 200) {
        throw new TranscriptionError(
            `tenant id is too long to encode in a transcription job name (${name.length} > 200)`,
            { statusCode: 422 },
        );
    }
    return name;
}

/**
 * Recover the tenant id from a job name this platform created.
 *
 * Returns null for any name that is not ours. That matters: the EventBridge rule
 * matches every `aws.transcribe` event in the account, including jobs started by
 * something else entirely, and those must be ignored rather than misattributed.
 */
export function parseTenantFromTranscriptionJobName(jobName: string): string | null {
    if (!jobName) return null;
    const parts = jobName.split(JOB_NAME_SEP);
    if (parts.length !== 3) return null;
    if (parts[0] !== JOB_NAME_PREFIX) return null;
    if (!/^[0-9a-f]{32}$/.test(parts[2] ?? '')) return null;
    const tenantId = base64UrlDecode(parts[1] ?? '');
    return tenantId || null;
}

// ─── Transcript normalization ─────────────────────────────────────────

/** One phrase-level cue in a Transcribe output document. */
interface TranscribeAudioSegment {
    transcript?: unknown;
    start_time?: unknown;
    end_time?: unknown;
    speaker_label?: unknown;
    items?: unknown;
}

/** One token in a Transcribe output document. */
interface TranscribeItem {
    type?: unknown;
    start_time?: unknown;
    end_time?: unknown;
    speaker_label?: unknown;
    alternatives?: unknown;
}

function firstAlternative(item: TranscribeItem): { content: string; confidence: number | null } {
    const alts = Array.isArray(item.alternatives) ? item.alternatives : [];
    const alt = (alts[0] ?? {}) as Record<string, unknown>;
    const content = typeof alt.content === 'string' ? alt.content : '';
    const rawConfidence = Number(alt.confidence);
    return {
        content,
        confidence: Number.isFinite(rawConfidence) ? rawConfidence : null,
    };
}

/**
 * Average the confidences of the tokens a cue is built from.
 *
 * Transcribe reports confidence per token, not per cue, and `audio_segments`
 * references its tokens by index into `results.items`. Punctuation is excluded
 * because it is always reported at confidence 0 and would drag every cue down.
 * Returns null when nothing usable is referenced — an honest unknown, not a 0.
 */
function averageConfidence(indices: unknown, items: TranscribeItem[]): number | null {
    if (!Array.isArray(indices)) return null;
    const values: number[] = [];
    for (const raw of indices) {
        const idx = Number(raw);
        if (!Number.isInteger(idx) || idx < 0 || idx >= items.length) continue;
        const item = items[idx] as TranscribeItem;
        if (item.type !== 'pronunciation') continue;
        const { confidence } = firstAlternative(item);
        if (confidence !== null) values.push(confidence);
    }
    if (!values.length) return null;
    const mean = values.reduce((a, b) => a + b, 0) / values.length;
    return Math.round(mean * 10000) / 10000;
}

/**
 * The words a cue is built from, timed, with punctuation joined to the word before it.
 *
 * `audio_segments` references its tokens by index into `results.items`. All or
 * nothing: a cue gets words only when every pronunciation it references carries a
 * time and a confidence, so a consumer can rebuild the cue's text from its words and
 * cut it at a word without losing any. A cue that cannot is returned without words
 * (`undefined`) rather than with some of them.
 */
function segmentWords(indices: unknown, items: TranscribeItem[]): TranscriptWord[] | undefined {
    if (!Array.isArray(indices) || indices.length === 0) return undefined;
    const words: TranscriptWord[] = [];
    for (const raw of indices) {
        const idx = Number(raw);
        if (!Number.isInteger(idx) || idx < 0 || idx >= items.length) return undefined;
        const item = items[idx] as TranscribeItem;
        const { content, confidence } = firstAlternative(item);
        if (!content) return undefined;
        if (item.type === 'punctuation') {
            const previous = words[words.length - 1];
            // Leading punctuation has no word to join; it is dropped from the words,
            // which then no longer rebuild the cue's text — so the cue gets none.
            if (!previous) return undefined;
            previous.word += content;
            continue;
        }
        const start = Number(item.start_time);
        const end = Number(item.end_time);
        if (
            item.type !== 'pronunciation' ||
            confidence === null ||
            !Number.isFinite(start) ||
            !Number.isFinite(end)
        ) {
            return undefined;
        }
        words.push({ word: content, probability: confidence, start, end });
    }
    return words.length ? words : undefined;
}

/**
 * Group `results.items` into phrase cues.
 *
 * The fallback path, used when the Transcribe document omits `audio_segments`.
 * Breaks on a speaker change or sentence-ending punctuation, exactly as the
 * ElevenLabs word-level path already does, and spans real measured
 * start/end values so no timing is invented.
 */
function normalizeFromItems(items: TranscribeItem[]): TranscriptSegment[] {
    const segments: TranscriptSegment[] = [];
    let bucket:
        | {
              start: number;
              end: number;
              parts: string[];
              speaker: string | null;
              conf: number[];
              words: TranscriptWord[];
              timed: boolean;
          }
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
                confidence: bucket.conf.length
                    ? Math.round((bucket.conf.reduce((a, b) => a + b, 0) / bucket.conf.length) * 10000) /
                      10000
                    : null,
                ...(bucket.timed && bucket.words.length ? { words: bucket.words } : {}),
            });
        }
        bucket = null;
    };

    for (const item of items) {
        const { content, confidence } = firstAlternative(item);
        if (!content) continue;
        const speaker = typeof item.speaker_label === 'string' ? item.speaker_label : null;

        if (item.type === 'punctuation') {
            if (bucket) {
                bucket.parts.push(content);
                const previous = bucket.words[bucket.words.length - 1];
                if (previous) previous.word += content;
                if (/[.!?]$/.test(content)) flush();
            }
            continue;
        }

        const start = Number(item.start_time);
        const end = Number(item.end_time);
        if (!Number.isFinite(start) || !Number.isFinite(end)) continue;

        if (bucket && bucket.speaker !== speaker) flush();
        if (!bucket) bucket = { start, end, parts: [], speaker, conf: [], words: [], timed: true };
        bucket.parts.push(content);
        bucket.end = Math.max(bucket.end, end);
        if (confidence !== null) {
            bucket.conf.push(confidence);
            bucket.words.push({ word: content, probability: confidence, start, end });
        } else {
            // A word with no confidence cannot be a TranscriptWord, and words that
            // skip it would no longer rebuild the cue — so the cue gets none.
            bucket.timed = false;
        }
    }
    flush();
    return segments;
}

/**
 * Normalize a Transcribe output document into the provider-agnostic result.
 *
 * Prefers `results.audio_segments` — phrase-level cues carrying real
 * `start_time` / `end_time` — and falls back to grouping `results.items`.
 * A cue whose range cannot be built is dropped, never repaired: the Asset
 * Service validates a segment batch all-or-nothing, so one invented range would
 * discard the whole transcript.
 *
 * @param language the job's `LanguageCode`, which the output document does not
 *   always carry, so it is supplied by the caller that read the job.
 */
export function normalizeTranscribeOutput(
    payload: Record<string, unknown>,
    opts: { language?: string | null } = {},
): TranscriptionResult {
    const results = (payload.results ?? {}) as Record<string, unknown>;
    const items = (Array.isArray(results.items) ? results.items : []) as TranscribeItem[];
    const audioSegments = (
        Array.isArray(results.audio_segments) ? results.audio_segments : []
    ) as TranscribeAudioSegment[];

    let segments: TranscriptSegment[] = [];
    let dropped = 0;

    if (audioSegments.length) {
        for (const seg of audioSegments) {
            const text = typeof seg.transcript === 'string' ? seg.transcript.trim() : '';
            const range = toTimeRange(Number(seg.start_time), Number(seg.end_time));
            if (!text || !range) {
                dropped += 1;
                continue;
            }
            const words = segmentWords(seg.items, items);
            segments.push({
                timeRange: range,
                text,
                speaker: typeof seg.speaker_label === 'string' ? seg.speaker_label : null,
                confidence: averageConfidence(seg.items, items),
                ...(words ? { words } : {}),
            });
        }
    } else {
        segments = normalizeFromItems(items);
    }

    const transcripts = Array.isArray(results.transcripts) ? results.transcripts : [];
    const firstTranscript = (transcripts[0] ?? {}) as Record<string, unknown>;
    const fullText =
        typeof firstTranscript.transcript === 'string' ? firstTranscript.transcript.trim() : '';

    const durationSeconds = segments.length
        ? Math.max(
              ...segments.map(
                  (s) =>
                      s.timeRange.startTime.value / s.timeRange.startTime.rate +
                      s.timeRange.duration.value / s.timeRange.duration.rate,
              ),
          )
        : null;

    if (dropped) {
        logger.warn('Dropped malformed transcript cues', { dropped, kept: segments.length });
    }

    const documentLanguage =
        typeof results.language_code === 'string' ? results.language_code : null;

    return {
        text: fullText || segments.map((s) => s.text).filter(Boolean).join(' '),
        language: documentLanguage ?? opts.language ?? null,
        segments,
        durationSeconds,
    };
}

// ─── Submit ───────────────────────────────────────────────────────────

export interface StartTranscriptionInput {
    /** `s3://bucket/key` of the audio (or audio-bearing video) to read. */
    audioS3Uri: string;
    /**
     * Explicit language code, e.g. `en-US`. Required, never inferred.
     *
     * Automatic identification changes the emitted event to `Language
     * Identification State Change`, which the pipeline's completion rule does not
     * match, so an auto-detect job transcribes successfully and still leaves the
     * execution parked until its deadline.
     */
    language: string;
    /** Rejected — Amazon Transcribe does not translate. */
    translate?: boolean;
    /**
     * Label speakers (`ShowSpeakerLabels`). Each cue then carries Transcribe's
     * `spk_N` label, which is what a transcript-based analysis needs to tell who
     * speaks when; without it every cue is one anonymous voice.
     */
    diarize?: boolean;
    /** Upper bound on distinct speakers (Transcribe accepts 2–30; default 10). */
    maxSpeakers?: number;
}

/** Transcribe's accepted `MaxSpeakerLabels` range. */
const MIN_SPEAKER_LABELS = 2;
const MAX_SPEAKER_LABELS = 30;
const DEFAULT_SPEAKER_LABELS = 10;

/**
 * The `Settings` for a diarized job, or undefined when diarization was not asked for.
 * The bound is clamped rather than refused: it is an upper limit, and a caller asking
 * for 1 or 32 wants "few" or "many", not a failed job.
 */
export function speakerLabelSettings(
    input: Pick<StartTranscriptionInput, 'diarize' | 'maxSpeakers'>,
): { ShowSpeakerLabels: true; MaxSpeakerLabels: number } | undefined {
    if (!input.diarize) return undefined;
    const requested = Number.isInteger(input.maxSpeakers)
        ? (input.maxSpeakers as number)
        : DEFAULT_SPEAKER_LABELS;
    return {
        ShowSpeakerLabels: true,
        MaxSpeakerLabels: Math.min(MAX_SPEAKER_LABELS, Math.max(MIN_SPEAKER_LABELS, requested)),
    };
}

/**
 * The caller's stable identity for one unit of transcription work.
 *
 * Present for a pipeline node (which sends all four fields), absent for an
 * ad-hoc API call. Only `executionId` and `instanceId` participate in the
 * idempotency key — see {@link transcriptionIdempotencySeed}.
 */
export interface StartTranscriptionCaller {
    pipelineId?: string;
    executionId?: string;
    nodeId?: string;
    instanceId?: string;
}

/**
 * Derive the idempotency seed for a submission, or null when there is none.
 *
 * `{executionId}:{instanceId}:{audioS3Uri}` identifies the unit of work: one
 * node instance, in one execution, against one media object. A retry of that
 * node — a Step Functions retry, a Lambda retry, an SQS redelivery — rebuilds
 * the same seed and therefore the same job name, which Transcribe rejects as a
 * duplicate instead of starting a second billable job.
 *
 * `nodeId` and `pipelineId` are deliberately NOT in the seed: `instanceId`
 * already identifies the node instance within the execution, and folding in the
 * pipeline's identity would make a re-deployed pipeline look like new work for an
 * execution that is still the same one.
 *
 * Returns null unless BOTH ids are present. A partial seed would be stable
 * across submissions that are genuinely different work — two node instances in
 * one execution, say — and collapsing those into one job is worse than the
 * duplicate this guards against, because the second unit of work would silently
 * adopt the first one's transcript.
 */
export function transcriptionIdempotencySeed(
    caller: StartTranscriptionCaller | undefined,
    audioS3Uri: string,
): string | null {
    const executionId = caller?.executionId?.trim();
    const instanceId = caller?.instanceId?.trim();
    if (!executionId || !instanceId) return null;
    return `${executionId}:${instanceId}:${audioS3Uri}`;
}

export interface StartedTranscriptionJob {
    jobId: string;
    status: 'processing';
    region: string;
}

function assertSupportedMedia(audioS3Uri: string): void {
    const match = /\.([a-z0-9]+)(?:\?|$)/i.exec(audioS3Uri);
    const ext = match?.[1]?.toLowerCase();
    if (!ext || !SUPPORTED_MEDIA_EXTENSIONS.has(ext)) {
        throw new TranscriptionError(
            `Amazon Transcribe cannot read '${ext ?? audioS3Uri}' — batch transcription supports ` +
                `${[...SUPPORTED_MEDIA_EXTENSIONS].sort().join(', ')}`,
            { statusCode: 422 },
        );
    }
}

/**
 * Start a batch transcription job.
 *
 * Returns as soon as AWS accepts the job. The caller does not wait: completion
 * arrives as an EventBridge event, and the transcript is read afterwards with
 * {@link getTranscriptionJobResult}.
 *
 * `LanguageCode` is always passed explicitly, and a missing one is a 422 rather
 * than a fallback to identification. Automatic identification changes the emitted
 * event to `Language Identification State Change`, which the pipeline's completion
 * rule does not match — an auto-detect job would transcribe successfully and still
 * leave the execution parked until its deadline. That trap used to be reachable by
 * simply omitting the field.
 */
export async function startTranscriptionJob(
    input: StartTranscriptionInput,
    opts: { tenantId: string; region?: string; caller?: StartTranscriptionCaller },
): Promise<StartedTranscriptionJob> {
    if (input.translate) {
        throw new TranscriptionError(
            'Amazon Transcribe cannot translate — set translate:false, or choose a provider ' +
                'that supports translation',
            { statusCode: 422 },
        );
    }
    if (!input.audioS3Uri) {
        throw new TranscriptionError(
            "provider 'aws-transcribe' requires input.audioS3Uri (an s3:// URI); a presigned " +
                'audioUrl cannot be read by batch transcription',
            { statusCode: 422 },
        );
    }
    if (!/^s3:\/\/[^/]+\/.+/.test(input.audioS3Uri)) {
        throw new TranscriptionError(
            `input.audioS3Uri must look like s3://bucket/key, got '${input.audioS3Uri}'`,
            { statusCode: 422 },
        );
    }
    assertSupportedMedia(input.audioS3Uri);
    if (!input.language) {
        // A named 422 rather than falling back to `IdentifyLanguage: true`. The type
        // requires this field, but a request body deserialised from JSON is not
        // type-checked, and the failure this prevents is silent: the job would
        // transcribe fine and emit `Language Identification State Change`, which the
        // completion rule does not match, parking the execution until its deadline.
        throw new TranscriptionError(
            "provider 'aws-transcribe' requires input.language (e.g. 'en-US') — batch " +
                'transcription never auto-identifies, because identification emits an event ' +
                "the pipeline's completion rule does not match and the execution would park",
            { statusCode: 422 },
        );
    }

    const region = opts.region || process.env.AWS_REGION || 'us-east-1';
    const seed = transcriptionIdempotencySeed(opts.caller, input.audioS3Uri);
    const jobName = buildTranscriptionJobName(opts.tenantId, seed ?? undefined);

    logger.info('Starting Transcribe batch job', {
        jobName,
        region,
        language: input.language,
        idempotent: seed !== null,
        diarize: Boolean(input.diarize),
    });
    const settings = speakerLabelSettings(input);

    try {
        await client(region).send(
            new StartTranscriptionJobCommand({
                TranscriptionJobName: jobName,
                Media: { MediaFileUri: input.audioS3Uri },
                LanguageCode: input.language as never,
                ...(settings ? { Settings: settings } : {}),
            }),
        );
    } catch (err) {
        if (seed !== null && errorName(err) === 'ConflictException') {
            // The name is taken, and with a derived name that means WE already
            // submitted this exact unit of work — a retry, not a collision. This
            // is the desired retry semantics rather than an error: the caller gets
            // back the SAME jobId, the wait node parks on the job that is already
            // running, and no second billable job is created.
            //
            // Only for a seeded name. A random name that collides is either an
            // astronomically unlikely accident or a genuine duplicate submission,
            // and adopting a job we cannot prove is ours would hand the caller
            // someone else's transcript.
            logger.info('Transcribe job already exists; adopting the running job', {
                jobName,
                region,
            });
            return { jobId: jobName, status: 'processing', region };
        }
        throw asTranscriptionError(err, 'StartTranscriptionJob');
    }

    return { jobId: jobName, status: 'processing', region };
}

// ─── Read ─────────────────────────────────────────────────────────────

export interface TranscriptionJobResult {
    jobId: string;
    status: 'processing' | 'completed' | 'failed';
    output?: TranscriptionResult;
    failureReason?: string;
    /** Seconds of audio AWS billed, when the job reported it. */
    audioSeconds?: number;
}

/**
 * Read a job and, when it is complete, its normalized transcript.
 *
 * Tenant scoping is enforced here by parsing the tenant out of the job name and
 * requiring it to equal the caller's. A mismatch answers **not found** rather
 * than forbidden, so the response cannot be used to probe for another tenant's
 * jobs.
 */
export async function getTranscriptionJobResult(
    jobId: string,
    opts: { tenantId: string; region?: string },
): Promise<TranscriptionJobResult | null> {
    const owner = parseTenantFromTranscriptionJobName(jobId);
    if (!owner || owner !== opts.tenantId) {
        logger.warn('Rejecting transcription job read', {
            jobId,
            reason: owner ? 'tenant-mismatch' : 'unrecognized-job-name',
        });
        return null;
    }

    const region = opts.region || process.env.AWS_REGION || 'us-east-1';

    let job: TranscriptionJob | undefined;
    try {
        const response = await client(region).send(
            new GetTranscriptionJobCommand({ TranscriptionJobName: jobId }),
        );
        job = response.TranscriptionJob;
    } catch (err) {
        if (isNotFound(err)) return null;
        throw asTranscriptionError(err, 'GetTranscriptionJob');
    }
    if (!job) return null;

    const status = job.TranscriptionJobStatus;

    if (status === 'FAILED') {
        return {
            jobId,
            status: 'failed',
            failureReason: job.FailureReason || 'Amazon Transcribe reported FAILED with no reason',
        };
    }
    if (status !== 'COMPLETED') {
        return { jobId, status: 'processing' };
    }

    const uri = job.Transcript?.TranscriptFileUri;
    if (!uri) {
        throw new TranscriptionError(
            `job '${jobId}' is COMPLETED but reported no TranscriptFileUri`,
            { statusCode: 502 },
        );
    }

    const payload = await fetchTranscriptDocument(uri, jobId);
    const output = normalizeTranscribeOutput(payload, { language: job.LanguageCode ?? null });

    logger.info('Transcription job read', {
        jobId,
        segments: output.segments.length,
        durationSeconds: output.durationSeconds,
        language: output.language,
    });

    return {
        jobId,
        status: 'completed',
        output,
        // Transcribe does not report billed audio seconds, so the duration
        // derived from the cues is the only honest figure available.
        ...(output.durationSeconds !== null ? { audioSeconds: output.durationSeconds } : {}),
    };
}

async function fetchTranscriptDocument(
    uri: string,
    jobId: string,
): Promise<Record<string, unknown>> {
    let response: Response;
    try {
        response = await fetchFn(uri);
    } catch (err) {
        // The presigned URI is short-lived; a transport failure is worth a retry.
        throw new TranscriptionError(`fetching the transcript for '${jobId}' failed: ${String(err)}`, {
            retryable: true,
        });
    }
    if (!response.ok) {
        throw new TranscriptionError(
            `fetching the transcript for '${jobId}' returned ${response.status}`,
            { statusCode: 502, retryable: response.status >= 500 },
        );
    }
    const raw = await response.text();
    try {
        return JSON.parse(raw) as Record<string, unknown>;
    } catch {
        throw new TranscriptionError(
            `the transcript document for '${jobId}' is not JSON: ${raw.slice(0, 200)}`,
            { statusCode: 502 },
        );
    }
}

// ─── Error mapping ────────────────────────────────────────────────────

function errorName(err: unknown): string {
    if (err && typeof err === 'object' && 'name' in err) return String((err as { name: unknown }).name);
    return '';
}

function isNotFound(err: unknown): boolean {
    return errorName(err) === 'NotFoundException' || errorName(err) === 'BadRequestException';
}

/**
 * Map an SDK error onto a `TranscriptionError`, preserving retryability.
 *
 * Throttling and internal failures are transient. A `ConflictException` reaching
 * here means the job name already exists for an UNSEEDED (random) name, which is
 * either a genuine duplicate submission or an astronomical accident — not worth
 * retrying, and not safe to adopt. A seeded name's conflict never reaches this
 * function: `startTranscriptionJob` answers it with the existing job, which is
 * the point of deriving the name.
 */
function asTranscriptionError(err: unknown, operation: string): TranscriptionError {
    const name = errorName(err);
    const message = err instanceof Error ? err.message : String(err);
    const retryable =
        name === 'ThrottlingException' ||
        name === 'LimitExceededException' ||
        name === 'InternalFailureException';
    const statusCode = retryable ? 503 : name === 'ConflictException' ? 409 : 422;
    return new TranscriptionError(`Amazon Transcribe ${operation} failed: ${message}`, {
        statusCode,
        retryable,
    });
}

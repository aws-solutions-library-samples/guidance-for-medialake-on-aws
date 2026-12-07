/**
 * AudioShake tasks as resumable jobs: source separation (crop, submit, poll, copy,
 * assemble) and the analysis modes (submit, poll, copy, normalise).
 *
 * Why this is a module of its own rather than a branch of the SageMaker processor:
 * the job type is the same (`audio_separation`) and so is the contract with the
 * runner — `pending` with a re-drive delay, or `done` with an S3 manifest — but
 * none of the transport is. The model runs on AudioShake's platform, it fetches
 * its input by URL, it bills credits per target per minute of source audio, it
 * has no idempotency key and no cancel, and its results are hour-long bearer links
 * to multi-gigabyte WAVs that have to be streamed into our own bucket before
 * anything downstream can read them.
 *
 * One pickup does as much of the following as its time budget allows, and every
 * step is safe to repeat on the next pickup:
 *
 * 1. **Submit** one task per music region (`input.regions`), or one for the whole
 *    file. Regions are cropped from the PCM WAV analysis master by byte arithmetic
 *    (`infra/wav-pcm.ts`), because AudioShake has no time-range parameter and
 *    bills every minute it is given. The size and duration guards run before the
 *    first submit, so a job that cannot succeed never spends a credit.
 * 2. **Poll** every submitted, unfinished task. `GET /tasks/{id}` also returns
 *    FRESH output links, which matters because links expire after an hour.
 * 3. **Copy** each finished region's audio outputs into S3 (streamed, hashed,
 *    host-allowlisted — `infra/s3-stream-copy.ts`), then write the region's
 *    fragment and mark its handle `Completed`.
 * 4. **Assemble** the separation manifest from the fragments once every region is
 *    complete. `separation-collect` 1.1.0 and `stem-register` 1.1.0 read it.
 *
 * ## Analysis
 *
 * Diarization, music detection and music identification
 * ({@link processAudioShakeAnalysis}) are the same task, narrowed: the whole file,
 * one target (the referenced model), JSON only. They share every step up to a
 * terminal task — the guards, the marker-then-adopt submit, the callback, polling
 * and the poll bound — and part at the end: the target's JSON is copied into S3,
 * read back, normalised (`audioshake-results.ts`) and written as the job's
 * `result.json`, which the analysis collect nodes read.
 *
 * ## Double-billing
 *
 * AudioShake has no idempotency key, so a submit that times out after the request
 * left this Lambda may or may not have created (and billed) a task. Before each
 * POST a marker handle with an empty `invocationArn` is persisted on the job, and
 * the task's `metadata` carries `<jobId>:r<index>` and nothing else. A later
 * pickup that finds a marker lists the account's recent tasks and adopts the one
 * whose metadata matches before it submits again.
 *
 * ## What the job record holds — and what it deliberately does not
 *
 * One handle per region (`itemIndex` = region index). Copy progress is NOT kept
 * per output: DynamoDB caps an item at 400 KB and a 200-region job of twenty stems
 * would not fit. Copies overwrite their key, so a region interrupted mid-copy is
 * simply re-copied from its first output on the next pickup, with fresh links. The
 * cost is repeated bytes for an interrupted region, which a pickup's ~14-minute
 * budget makes rare.
 *
 * ## Links are credentials
 *
 * The presigned input URL, every output link and the callback URL are bearer
 * credentials for tenant media or for waking a job. None of them appears in a log
 * line, a stored error, the task `metadata`, the manifest, an analysis result
 * document or their provenance. Logs carry task ids, hostnames and counts;
 * AudioShake's own error text passes through `redactUrls`.
 *
 */

import { GetObjectCommand, HeadObjectCommand, S3Client } from '@aws-sdk/client-s3';
import { Logger } from '@aws-lambda-powertools/logger';
import { resolveKeyedProviderCredentials } from '../../application/provider-credentials.js';
import {
    AUDIOSHAKE_MAX_POLL_ATTEMPTS,
    AUDIOSHAKE_REQUEUE_DELAY_SECONDS,
} from '../../domain/job-deadlines.js';
import type { ProviderCredentials, UsageQuantities } from '../../domain/models.js';
import {
    AUDIOSHAKE_MEDIA_URL_TTL_SECONDS,
    AudioShakeApiError,
    audioShakeRequest,
    toFetchableUrl,
} from '../../infra/audioshake-client.js';
import { getProviderModel } from '../../infra/catalog-repository.js';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import { STREAM_COPY_TIMEOUT_MS, copyUrlToS3 } from '../../infra/s3-stream-copy.js';
import {
    StreamTransferError,
    uploadStreamToS3,
    type StreamUploadResult,
} from '../../infra/s3-stream-upload.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import { redactUrls } from '../../infra/twelvelabs-client.js';
import {
    WavFormatError,
    cropPcmWavRegion,
    readPcmWavInfo,
    type PcmWavInfo,
} from '../../infra/wav-pcm.js';
import { mintJobCallback } from '../../infra/webhook-callbacks.js';
import type { AudioOutcome } from './audio-processor.js';
import {
    asRecord,
    describeAnalysisMode,
    finiteNumber,
    normaliseAudioShakeAnalysis,
    speakerLabel,
    type AudioShakeAnalysisMode,
} from './audioshake-results.js';

const logger = new Logger({ serviceName: 'models-audioshake-task' });

// ─── Limits and tunables ──────────────────────────────────────────────

const PROVIDER = 'audioshake';

/**
 * AudioShake's input cap. Checked before the first submit — on the object for a
 * whole-file task, on each cropped file for a region task — because an oversized
 * input fails at AudioShake only after the job was queued and earlier regions were
 * already billed.
 */
export const AUDIOSHAKE_INPUT_MAX_BYTES = 2_000_000_000;

/**
 * Refuse an output larger than this. A stem is at most the size of its input,
 * re-encoded as WAV, so 6 GiB leaves room for a 2 GB compressed input decoded to
 * PCM while still bounding what one link can make the worker write.
 */
export const AUDIOSHAKE_ARTIFACT_MAX_BYTES = 6 * 1024 ** 3;

/**
 * Refuse an analysis result larger than this: the one JSON document an analysis task
 * returns. The documented shapes run to kilobytes for an hour of audio (10-second
 * music windows, speaker turns, identification events), but the document is read
 * back whole and parsed inside the worker, so the cap is what bounds the memory one
 * link can make it hold — with room for per-frame scores, should AudioShake add them.
 */
export const AUDIOSHAKE_RESULT_MAX_BYTES = 64 * 1024 ** 2;

/** Output-link hosts admitted when `AUDIOSHAKE_ARTIFACT_HOSTS` is unset (a domain entry). */
export const DEFAULT_AUDIOSHAKE_ARTIFACT_HOSTS: readonly string[] = ['.audioshake.ai'];

/**
 * Time kept free at the end of a pickup: the fragment and handle writes, then the
 * runner's own terminal writes (result offload, job record, ledger, events). Nothing
 * is started that would eat into it.
 */
export const AUDIOSHAKE_TAIL_RESERVE_MS = 60_000;

/**
 * A region is submitted only with this much time left beyond the tail reserve: a
 * crop of a long region, the 20-second POST timeout and two record writes. The
 * first region of a pickup is always attempted, so a pickup cannot loop doing
 * nothing; a Lambda that dies mid-submit leaves the marker that makes the retry safe.
 */
const SUBMIT_WINDOW_MS = 45_000;

/** A copy is started only with this much time left beyond the tail reserve. */
const MIN_COPY_WINDOW_MS = 30_000;

/** Park delay for a throttled call that named no `Retry-After` (the queued-media precedent). */
const THROTTLE_DELAY_SECONDS = 30;

/** SQS's ceiling on a message delay. */
const MAX_REQUEUE_DELAY_SECONDS = 900;

/** `GET /tasks` page size: AudioShake's maximum `take`. */
const TASK_LIST_PAGE_SIZE = 100;

/**
 * How long the callback URL stays valid: as long as the presigned input, which
 * already outlives every poll the job can make (400 pickups 20 s apart is ~2 h 13 min).
 */
const CALLBACK_TTL_SECONDS = AUDIOSHAKE_MEDIA_URL_TTL_SECONDS;

/**
 * Most bytes of JSON read back into memory: `multi_voice` results and our own
 * fragments. A results file over it is kept in S3 (and its URI recorded) but not
 * parsed, so an unexpectedly large one costs the diarization summary, not the job.
 */
const MAX_JSON_READ_BYTES = 32 * 1024 * 1024;

/** Longest provider error text kept per target, after redaction. */
const MAX_TARGET_ERROR_TEXT = 300;

/** The one model whose outputs include a speaker count and a diarization JSON. */
const MULTI_VOICE = 'multi_voice';

/**
 * Output formats treated as audio, with the extension and content type their copy
 * is stored under. Only `wav` is requested (`stem-register` writes `audio/wav`), but
 * an output in another format is stored as what it is rather than mislabelled.
 */
const AUDIO_FORMATS: Readonly<Record<string, { ext: string; contentType: string }>> = {
    wav: { ext: 'wav', contentType: 'audio/wav' },
    mp3: { ext: 'mp3', contentType: 'audio/mpeg' },
    flac: { ext: 'flac', contentType: 'audio/flac' },
    aiff: { ext: 'aiff', contentType: 'audio/aiff' },
    mp4: { ext: 'mp4', contentType: 'audio/mp4' },
};

/** Extensions an output name may carry; stripped so `vocals.wav` and `vocals` are one stem. */
const NAME_EXTENSION = /\.(wav|mp3|flac|aiff?|mp4|m4a|json|txt|srt)$/i;

// ─── Injectable seams for tests ───────────────────────────────────────

let s3Client: S3Client | null = null;

/** Built on first use, so importing this module constructs nothing. */
function s3(): S3Client {
    s3Client ??= new S3Client({ region: process.env.AWS_REGION || 'us-east-1' });
    return s3Client;
}

/**
 * Visible for testing — inject a fake S3 client for this module's reads (the
 * input's HEAD and the JSON it reads back). Crops and header reads go through
 * `_setWavS3Client`, every write through `_setStreamUploadS3Client`.
 */
export function _setAudioShakeTaskS3Client(c: S3Client): void {
    s3Client = c;
}

/** Reset to a real client, built on next use. */
export function _resetAudioShakeTaskS3Client(): void {
    s3Client = null;
}

let nowFn: () => number = () => Date.now();

/** Visible for testing — drive the pickup's time budget from a fake clock. */
export function _setAudioShakeTaskClock(now: () => number): void {
    nowFn = now;
}

/** Reset to the wall clock. */
export function _resetAudioShakeTaskClock(): void {
    nowFn = () => Date.now();
}

// ─── Types ────────────────────────────────────────────────────────────

/** What a pickup needs beyond the persisted handles. */
export interface AudioShakeStep {
    /** Milliseconds left in this Lambda invocation when the pickup was handed the job. */
    remainingMs: number;
    /**
     * Save handles on the job NOW. Called before each POST (the marker) and after it,
     * so a crash between AudioShake accepting a task and the pickup ending cannot
     * lose — and later re-submit and re-bill — the task.
     */
    persistHandles?: (handles: ProviderInvocationHandle[]) => Promise<void>;
}

/** One task target, as enqueue checked it and stored it on the request. */
interface Target {
    id: string;
    residual?: boolean;
    numSpeakers?: number;
}

/** One task's worth of input: a cropped region, or the whole file. */
type RegionSpec =
    | { index: number; whole: true }
    | { index: number; whole: false; startMs: number; endMs: number };

/** The `/invoke` fields these modes read, as stored on the job record. */
interface StoredTaskRequest {
    input?: {
        audioUri?: unknown;
        /** The batch-transcription spelling of the audio (`audio-transcribe`). */
        audioS3Uri?: unknown;
        regions?: unknown;
        stems?: unknown;
        language?: unknown;
        transcript?: unknown;
        transcriptSpans?: unknown;
    };
}

/**
 * What an analysis target is sent besides its model: a lyric model's language, and
 * the transcript an alignment places in time. Both are optional; absent, AudioShake
 * detects the language and transcribes before it aligns.
 */
interface AnalysisOptions {
    /** ISO 639-1, as AudioShake's `language` target field takes it. */
    language?: string;
    /** The transcript to align (`audio-align`), uploaded and sent as a presigned `transcriptUrl`. */
    transcript?: string;
}

/**
 * What a task is for. Separation and the analysis modes share every step up to a
 * terminal task and part at what a finished task becomes: stems and a manifest, or
 * one normalised result document.
 */
type TaskPurpose = { kind: 'separation' } | { kind: 'analysis'; mode: AudioShakeAnalysisMode };

/** An AudioShake task, reduced to the fields read here. */
interface AsTask {
    id: string;
    metadata: string | null;
    cost: number | null;
    targets: AsTarget[];
}

interface AsTarget {
    model: string;
    status: string;
    output: AsOutput[];
    cost: number | null;
    duration: number | null;
    error: { code: number | string | null; message: string } | null;
}

interface AsOutput {
    name: string;
    format: string;
    link: string | null;
}

/** One output to copy, with where it goes and what it becomes in the manifest. */
interface OutputPlan {
    kind: 'audio' | 'results';
    /** The AudioShake target that produced it. */
    target: string;
    /** Unique within the region; the manifest key and the object's base name. */
    stemKey: string;
    format: string;
    contentType: string;
    s3Key: string;
    link: string;
    speaker: string | null;
}

interface StemEntry {
    uri: string;
    sizeBytes: number;
    sha256: string;
    format: string;
    target: string;
    speaker?: string;
}

interface DiarizationBlock {
    segments: Array<{ speaker: string; start: number; end: number }>;
    numSpeakers: number | null;
    confidence: { assignment: number | null; separation: number | null };
    resultsUri: string;
}

type TargetEntry =
    | {
          model: string;
          regionIndex: number;
          status: 'completed';
          credits?: number;
          durationSeconds?: number;
      }
    | {
          model: string;
          regionIndex: number;
          status: 'error';
          error: { code: number | string | null; message: string };
      };

/**
 * What one finished region contributes to the manifest, written next to its stems.
 *
 * Kept in S3 rather than on the handle for the same reason copy progress is: the
 * job record has a 400 KB ceiling, and a region's stems and diarization segments
 * would breach it on exactly the long assets this provider exists for.
 */
interface RegionFragment {
    schemaVersion: 1;
    index: number;
    startMs: number;
    endMs: number | null;
    taskId: string;
    sampleRate: number | null;
    stems: Record<string, StemEntry>;
    diarization?: DiarizationBlock;
    targets: TargetEntry[];
}

interface PickupClock {
    /** Milliseconds until this Lambda invocation ends. */
    remainingMs(): number;
    /** Milliseconds left for new work once the tail reserve is kept back. */
    budgetMs(): number;
}

/** Everything one pickup works with. `handles` is replaced, never mutated in place. */
interface Pickup {
    payload: HydratedJobPayload;
    purpose: TaskPurpose;
    audioUri: string;
    regions: RegionSpec[];
    targets: Target[];
    /** An analysis target's language and transcript; none for a separation. */
    analysis?: AnalysisOptions;
    io: { bucket: string; prefix: string };
    hosts: string[];
    credentials: ProviderCredentials;
    pollAttempts: number;
    clock: PickupClock;
    persist: ((handles: ProviderInvocationHandle[]) => Promise<void>) | undefined;
    handles: ProviderInvocationHandle[];
    /** The input's PCM WAV header, read once per pickup; null for a whole file that is not PCM. */
    wav: () => Promise<PcmWavInfo | null>;
}

// ─── Entry point ──────────────────────────────────────────────────────

/**
 * Run one pickup of an AudioShake separation job.
 *
 * @returns `pending` while a region is unsubmitted, a task is still processing or a
 *   copy was interrupted; `done` with the manifest once every region is copied
 * @throws {AudioShakeApiError} a refused request, a guard (`AUDIOSHAKE_INPUT_TOO_LARGE`,
 *   `AUDIOSHAKE_DURATION_LIMIT`), the poll bound (`AUDIOSHAKE_TASK_TIMEOUT`) or every
 *   target failing (`AUDIOSHAKE_TASK_FAILED`)
 * @throws {WavFormatError} regions were requested over an input that is not PCM WAV
 * @throws {StreamTransferError} an output link that cannot be copied on any retry
 */
export async function processAudioShakeSeparation(
    payload: HydratedJobPayload,
    providerInvocations: ProviderInvocationHandle[],
    pollAttempts: number,
    step: AudioShakeStep,
): Promise<AudioOutcome> {
    const clock = pickupClock(step.remainingMs);
    // Configuration and request shape first: they fail the same way on every
    // pickup, so they are refused before anything is read or spent.
    const io = ioPrefix();
    const hosts = artifactHosts();
    const { audioUri, regions, targets } = readRequest(payload);

    const ctx: Pickup = {
        payload,
        purpose: { kind: 'separation' },
        audioUri,
        regions,
        targets,
        io,
        hosts,
        credentials: {},
        pollAttempts,
        clock,
        persist: step.persistHandles,
        handles: [...providerInvocations].sort((a, b) => a.itemIndex - b.itemIndex),
        wav: wavReader(payload.jobId, audioUri, !regions[0]?.whole),
    };
    return runPickup(ctx, pollPhase);
}

/**
 * Run one pickup of an AudioShake analysis job: diarization, music detection or
 * music identification.
 *
 * One task over the whole file with one target — the referenced model — asking for
 * JSON. `input.regions` is refused rather than ignored: each region would be its own
 * cropped task whose times must be shifted back into asset time, which this path
 * does not do, and analysing the whole file instead would bill minutes the caller
 * asked to skip. `input.stems` is refused because an analysis task has exactly one
 * target, so a stem list could only be silently dropped.
 *
 * @param mode The analysis mode, fixed by the processor registry entry, which picks
 *   the normaliser — never read from the stored request.
 * @returns `pending` while the task is unsubmitted or processing, or its result copy
 *   was interrupted; `done` with the result document's URI once it is written
 * @throws {AudioShakeApiError} a refused request (`AUDIOSHAKE_INPUT_MISSING`,
 *   `AUDIOSHAKE_REGIONS_UNSUPPORTED`, `AUDIOSHAKE_STEMS_UNSUPPORTED`), a guard
 *   (`AUDIOSHAKE_INPUT_TOO_LARGE`, `AUDIOSHAKE_DURATION_LIMIT`), the poll bound
 *   (`AUDIOSHAKE_TASK_TIMEOUT`), the target failing (`AUDIOSHAKE_TASK_FAILED`), no JSON
 *   output (`AUDIOSHAKE_OUTPUT_MISSING`) or a result in no documented shape
 *   (`AUDIOSHAKE_RESULT_UNREADABLE`)
 * @throws {StreamTransferError} a result link that cannot be copied on any retry
 */
export async function processAudioShakeAnalysis(
    payload: HydratedJobPayload,
    providerInvocations: ProviderInvocationHandle[],
    pollAttempts: number,
    step: AudioShakeStep,
    mode: AudioShakeAnalysisMode,
): Promise<AudioOutcome> {
    const clock = pickupClock(step.remainingMs);
    const io = ioPrefix();
    const hosts = artifactHosts();
    const { audioUri, options } = readAnalysisRequest(payload, mode);

    const ctx: Pickup = {
        payload,
        purpose: { kind: 'analysis', mode },
        audioUri,
        regions: [{ index: 0, whole: true }],
        targets: [{ id: payload.providerModelId }],
        analysis: options,
        io,
        hosts,
        credentials: {},
        pollAttempts,
        clock,
        persist: step.persistHandles,
        handles: [...providerInvocations].sort((a, b) => a.itemIndex - b.itemIndex),
        // A whole file need not be PCM WAV: one that is not is checked by size alone.
        wav: wavReader(payload.jobId, audioUri, false),
    };
    return runPickup(ctx, (pickup) => pollAnalysis(pickup, mode));
}

/**
 * Resolve the key, then submit whatever is unsubmitted, else poll.
 *
 * A transient failure says nothing about the tasks, which keep running and billing
 * on AudioShake's side. Failing the job here would throw that work away, so it parks
 * with the handles it has — the poll bound still caps it.
 */
async function runPickup(
    ctx: Pickup,
    poll: (ctx: Pickup) => Promise<AudioOutcome>,
): Promise<AudioOutcome> {
    try {
        ctx.credentials = await resolveKeyedProviderCredentials(ctx.payload.tenantId, PROVIDER);
        if (ctx.regions.some((region) => !submittedHandle(ctx, region.index))) {
            return await submitPhase(ctx);
        }
        return await poll(ctx);
    } catch (error) {
        const delay = transientDelaySeconds(error);
        if (delay === null) throw error;
        logger.warn('AudioShake job parked on a transient failure', {
            jobId: ctx.payload.jobId,
            error: errorName(error),
            code: errorCode(error),
            requeueDelaySeconds: delay,
        });
        return park(ctx, delay);
    }
}

// ─── Setup ────────────────────────────────────────────────────────────

function pickupClock(remainingMs: number): PickupClock {
    const deadline = nowFn() + remainingMs;
    return {
        remainingMs: () => deadline - nowFn(),
        budgetMs: () => deadline - nowFn() - AUDIOSHAKE_TAIL_RESERVE_MS,
    };
}

/**
 * `AUDIOSHAKE_IO_PREFIX` (`s3://{bucket}/audio-models/audioshake/`) as a bucket and
 * key prefix. Missing is a deployment fault no retry can fix, so it is refused by
 * name — without echoing the value — before anything is submitted.
 */
function ioPrefix(): { bucket: string; prefix: string } {
    const raw = (process.env.AUDIOSHAKE_IO_PREFIX ?? '').trim();
    const match = /^s3:\/\/([^/]+)\/?(.*)$/.exec(raw);
    if (!match) {
        throw new AudioShakeApiError(
            'AUDIOSHAKE_IO_PREFIX is not set to an s3:// prefix on the async worker, so there is ' +
                'nowhere to stage AudioShake inputs or store its stems',
            { statusCode: 500, retryable: false, code: 'AUDIOSHAKE_IO_PREFIX_MISSING' },
        );
    }
    const key = match[2];
    return { bucket: match[1], prefix: key && !key.endsWith('/') ? `${key}/` : key };
}

/**
 * The output-link host allowlist. Blank is the default rather than "nothing", because
 * an empty allowlist would refuse every copy after the credits were already spent.
 */
function artifactHosts(): string[] {
    const configured = (process.env.AUDIOSHAKE_ARTIFACT_HOSTS ?? '')
        .split(',')
        .map((host) => host.trim())
        .filter(Boolean);
    return configured.length > 0 ? configured : [...DEFAULT_AUDIOSHAKE_ARTIFACT_HOSTS];
}

/** The stored request, read the way `storedRequest()` in `audio-processor.ts` reads it. */
function storedRequestOf(payload: HydratedJobPayload): StoredTaskRequest {
    return ((payload.requestPayload as { request?: unknown })?.request ?? {}) as StoredTaskRequest;
}

function readRequest(payload: HydratedJobPayload): {
    audioUri: string;
    regions: RegionSpec[];
    targets: Target[];
} {
    const input = storedRequestOf(payload).input ?? {};
    const audioUri = audioUriOf(input, 'audio-separate', 'the PCM WAV analysis master');
    return { audioUri, regions: regionsOf(input.regions), targets: targetsOf(input.stems, payload) };
}

/**
 * An analysis request: the audio, and neither of the separation options — see
 * {@link processAudioShakeAnalysis} for why each is refused rather than ignored. An
 * empty list asks for nothing and reads as absent, as an empty `regions` does for
 * `audio-separate`.
 */
function readAnalysisRequest(
    payload: HydratedJobPayload,
    mode: AudioShakeAnalysisMode,
): { audioUri: string; options: AnalysisOptions } {
    const input = storedRequestOf(payload).input ?? {};
    // A transcription request names its audio as batch transcription does, by
    // `audioS3Uri`; every other mode, and an AudioShake caller that follows them, by
    // `audioUri`.
    const audioUri =
        mode === 'audio-transcribe' && input.audioUri === undefined
            ? audioUriOf({ audioUri: input.audioS3Uri }, mode, 'the audio to transcribe', 'input.audioS3Uri')
            : audioUriOf(input, mode, 'the audio to analyse');
    if (isPresent(input.regions)) {
        throw new AudioShakeApiError(
            `mode '${mode}' analyses the whole file and takes no input.regions; ` +
                'send the request without them',
            { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_REGIONS_UNSUPPORTED' },
        );
    }
    if (isPresent(input.stems)) {
        throw new AudioShakeApiError(
            `mode '${mode}' runs one target, the referenced model, and takes no input.stems; ` +
                "stems are an 'audio-separate' option",
            { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_STEMS_UNSUPPORTED' },
        );
    }
    if (mode !== 'audio-transcribe' && mode !== 'audio-align') return { audioUri, options: {} };

    const options: AnalysisOptions = {};
    const language = lyricLanguageOf(input.language, mode);
    if (language) options.language = language;
    if (mode === 'audio-align') {
        if (isPresent(input.transcriptSpans)) {
            // AudioShake aligns the whole file in one task and has no notion of spans;
            // honouring them would mean one cropped task per span, billed separately.
            throw new AudioShakeApiError(
                "mode 'audio-align' on AudioShake aligns the whole file and takes no " +
                    'input.transcriptSpans; send the whole transcript as input.transcript',
                { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_SPANS_UNSUPPORTED' },
            );
        }
        if (typeof input.transcript === 'string' && input.transcript.trim()) {
            options.transcript = input.transcript;
        }
    }
    return { audioUri, options };
}

/**
 * The language a lyric model is told, as AudioShake takes it: ISO 639-1. A
 * `language-REGION` tag (`en-US`, the form batch transcription takes) is cut to its
 * language. Absent, blank or `auto` sends none, and AudioShake detects it.
 */
function lyricLanguageOf(value: unknown, mode: string): string | undefined {
    if (value === undefined || value === null) return undefined;
    const raw = typeof value === 'string' ? value.trim() : '';
    if (!raw || raw.toLowerCase() === 'auto') return undefined;
    const match = /^([A-Za-z]{2})(?:[-_][A-Za-z0-9]{2,8})*$/.exec(raw);
    if (!match) {
        throw new AudioShakeApiError(
            `mode '${mode}' takes input.language as an ISO 639-1 code such as 'en' or 'en-US'`,
            { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_LANGUAGE_INVALID' },
        );
    }
    return match[1]!.toLowerCase();
}

/** An s3:// audio URI, which every AudioShake mode needs: presigned, it is what AudioShake fetches. */
function audioUriOf(
    input: { audioUri?: unknown },
    mode: string,
    of: string,
    field = 'input.audioUri',
): string {
    const audioUri = input.audioUri;
    if (typeof audioUri !== 'string' || !/^s3:\/\/[^/]+\/.+/.test(audioUri)) {
        throw new AudioShakeApiError(`mode '${mode}' requires ${field}, an s3:// URI of ${of}`, {
            statusCode: 422,
            retryable: false,
            code: 'AUDIOSHAKE_INPUT_MISSING',
        });
    }
    return audioUri;
}

/** A request field that asks for something: anything but absent, null or an empty list. */
function isPresent(value: unknown): boolean {
    if (value === undefined || value === null) return false;
    return !Array.isArray(value) || value.length > 0;
}

/** One spec per requested region, or one whole-file spec when none (or an empty list) was sent. */
function regionsOf(raw: unknown): RegionSpec[] {
    if (!Array.isArray(raw) || raw.length === 0) return [{ index: 0, whole: true }];
    return raw.map((entry, index) => {
        const region = asRecord(entry);
        const startMs = finiteNumber(region.startMs);
        const endMs = finiteNumber(region.endMs);
        if (startMs === null || endMs === null || endMs <= startMs) {
            throw new AudioShakeApiError(
                `Region ${index} needs a startMs and a later endMs, in milliseconds of the audio`,
                { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_REGION_INVALID' },
            );
        }
        return { index, whole: false, startMs, endMs };
    });
}

/**
 * The task targets enqueue checked (`application/audioshake-targets.ts`). When the
 * list names none, the referenced model alone — the same default enqueue applies
 * to a separation that names no stems.
 */
function targetsOf(raw: unknown, payload: HydratedJobPayload): Target[] {
    const stems = Array.isArray(raw) ? raw : [];
    const targets = stems.flatMap((stem): Target[] => {
        if (typeof stem === 'string' && stem) return [{ id: stem }];
        const record = asRecord(stem);
        if (typeof record.id !== 'string' || !record.id) return [];
        return [
            {
                id: record.id,
                ...(typeof record.residual === 'boolean' ? { residual: record.residual } : {}),
                ...(typeof record.numSpeakers === 'number' ? { numSpeakers: record.numSpeakers } : {}),
            },
        ];
    });
    return targets.length > 0 ? targets : [{ id: payload.providerModelId }];
}

/**
 * The input's WAV header, read at most once per pickup.
 *
 * A whole file AudioShake can take as-is need not be PCM WAV, so for it a
 * `WavFormatError` means "send it whole, check only its size". Regions are cut by
 * byte arithmetic, which needs PCM — there the error stands.
 */
function wavReader(
    jobId: string,
    audioUri: string,
    regionsRequested: boolean,
): () => Promise<PcmWavInfo | null> {
    let memo: Promise<PcmWavInfo | null> | null = null;
    const read = async (): Promise<PcmWavInfo | null> => {
        try {
            return await readPcmWavInfo(audioUri);
        } catch (error) {
            if (error instanceof WavFormatError && !regionsRequested) {
                logger.info('The input is not a PCM WAV; it is sent whole and only its size is checked', {
                    jobId,
                    code: error.code,
                });
                return null;
            }
            throw error;
        }
    };
    return () => (memo ??= read());
}

// ─── Submission ───────────────────────────────────────────────────────

/**
 * Submit every region that has no task yet, as far as the budget allows.
 *
 * Always ends `pending`: with no delay while regions remain (the next pickup carries
 * on at once), otherwise with the polling delay — a task submitted seconds ago is
 * not done, and its webhook can wake the job sooner.
 */
async function submitPhase(ctx: Pickup): Promise<AudioOutcome> {
    // A marker on the record means an earlier pickup already passed the guards for
    // every region, so they run once, before the job's first submit.
    if (ctx.handles.length === 0) await assertSubmittable(ctx);

    let attempted = 0;
    let recent: AsTask[] | null = null;
    let callbackUrl: string | null | undefined;
    for (const region of ctx.regions) {
        const existing = handleFor(ctx, region.index);
        if (existing?.invocationArn) continue;
        if (attempted > 0 && ctx.clock.budgetMs() < SUBMIT_WINDOW_MS) {
            logger.info('Pickup budget spent; the remaining regions are submitted on the next pickup', {
                jobId: ctx.payload.jobId,
                submitted: ctx.handles.filter((handle) => handle.invocationArn).length,
                regionCount: ctx.regions.length,
            });
            return park(ctx, 0);
        }
        attempted += 1;

        if (existing) {
            // A marker with no task id: an earlier pickup may have sent the POST and
            // lost the answer. Adopting is the only defence against a second charge.
            recent ??= await listRecentTasks(ctx);
            const adopted = adoptable(recent, metadataFor(ctx, region.index));
            if (adopted) {
                await recordSubmitted(ctx, existing, adopted.id, 'adopted');
                continue;
            }
        }

        if (callbackUrl === undefined) callbackUrl = await jobCallbackUrl(ctx);
        await submitRegion(ctx, region, callbackUrl);
    }
    return park(ctx, AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
}

/**
 * The pre-submit guards: size and duration, for the whole file or every region.
 *
 * Both are cheap here (one HEAD, one 64 KiB header read, a catalog read per target)
 * and expensive to learn later: AudioShake refuses an oversized input only after
 * earlier regions have run and been billed.
 */
async function assertSubmittable(ctx: Pickup): Promise<void> {
    const info = await ctx.wav();
    const limit = await strictestDurationLimit(ctx);

    for (const region of ctx.regions) {
        if (region.whole) {
            const size = info ? info.objectSize : await headObjectSize(ctx.audioUri);
            if (!(size > 0)) {
                throw new AudioShakeApiError('The input audio is empty', {
                    statusCode: 422,
                    retryable: false,
                    code: 'AUDIOSHAKE_INPUT_EMPTY',
                });
            }
            assertWithinLimits(ctx, region, size, info ? info.durationSeconds : null, limit);
            continue;
        }
        if (!info) {
            // Unreachable: the reader rethrows WavFormatError when regions were requested.
            throw new WavFormatError('WAV_UNREADABLE', 'Regions need a PCM WAV input to crop from');
        }
        const extent = regionExtent(info, region);
        assertWithinLimits(ctx, region, extent.bytes, extent.durationSeconds, limit);
    }
}

function assertWithinLimits(
    ctx: Pickup,
    region: RegionSpec,
    sizeBytes: number,
    durationSeconds: number | null,
    limit: { seconds: number; model: string } | null,
): void {
    const what = region.whole ? 'The input audio' : `Region ${region.index}`;
    if (sizeBytes > AUDIOSHAKE_INPUT_MAX_BYTES) {
        // The fix depends on the mode: a separation can be cut to its music regions,
        // an analysis cannot be cut at all.
        const fix = !region.whole
            ? '; split the region'
            : ctx.purpose.kind === 'separation'
              ? '; send music regions instead of the whole file'
              : '; this mode analyses the whole file, so send it in a smaller encoding';
        throw new AudioShakeApiError(
            `${what} is ${sizeBytes} bytes, over AudioShake's ${AUDIOSHAKE_INPUT_MAX_BYTES}-byte input limit${fix}`,
            { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_INPUT_TOO_LARGE' },
        );
    }
    if (limit && durationSeconds !== null && durationSeconds > limit.seconds) {
        throw new AudioShakeApiError(
            `${what} is ${durationSeconds.toFixed(1)} s long, over the ${limit.seconds} s limit of ` +
                `AudioShake model '${limit.model}'`,
            { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_DURATION_LIMIT' },
        );
    }
}

/**
 * The lowest `audioAnalysis.maxDurationSeconds` among the targets' catalog rows.
 * A task runs every target over the same audio, so the strictest one decides. A row
 * with no limit (AudioShake publishes none for its stem models) imposes none.
 */
async function strictestDurationLimit(ctx: Pickup): Promise<{ seconds: number; model: string } | null> {
    const rows = await Promise.all(
        ctx.targets.map((target) => getProviderModel(ctx.payload.tenantId, PROVIDER, target.id)),
    );
    let strictest: { seconds: number; model: string } | null = null;
    for (const [index, row] of rows.entries()) {
        const seconds = row?.audioAnalysis?.maxDurationSeconds;
        if (typeof seconds !== 'number' || !(seconds > 0)) continue;
        if (!strictest || seconds < strictest.seconds) strictest = { seconds, model: ctx.targets[index].id };
    }
    return strictest;
}

/**
 * Where a region crop lands, and how long it is.
 *
 * Mirrors `cropPcmWavRegion`'s arithmetic exactly — clamp to the audio, align both
 * ends to whole frames, round the boundaries to the millisecond — so the guards
 * judge the file that will actually be sent and the manifest records the cut that
 * was actually made, on every pickup, without carrying either on the job record.
 */
function regionExtent(
    info: PcmWavInfo,
    region: { index: number; startMs: number; endMs: number },
): { bytes: number; durationSeconds: number; startMs: number; endMs: number } {
    const totalFrames = Math.floor(info.dataSize / info.blockAlign);
    const frameAt = (ms: number) =>
        Math.min(totalFrames, Math.max(0, Math.floor((ms * info.sampleRate) / 1000)));
    const startFrame = frameAt(region.startMs);
    const endFrame = frameAt(region.endMs);
    if (endFrame <= startFrame) {
        throw new AudioShakeApiError(
            `Region ${region.index} (${region.startMs}-${region.endMs} ms) holds no audio; the input is ` +
                `${info.durationSeconds.toFixed(3)} s long`,
            { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_REGION_INVALID' },
        );
    }
    const dataLength = (endFrame - startFrame) * info.blockAlign;
    const msAt = (frame: number) => Math.round((frame * 1000) / info.sampleRate);
    return {
        // The canonical 44-byte header plus the RIFF pad byte, as the crop writes it.
        bytes: 44 + dataLength + (dataLength % 2),
        durationSeconds: (endFrame - startFrame) / info.sampleRate,
        startMs: msAt(startFrame),
        endMs: msAt(endFrame),
    };
}

/**
 * The job's one callback URL: the one an earlier submit stored, or a new one.
 *
 * One per job, not per task, because the wake worker matches a delivery to the job
 * and the URL is single-use; the 20 s backstop carries every delivery after the first.
 */
async function jobCallbackUrl(ctx: Pickup): Promise<string | null> {
    const stored = ctx.handles.find((handle) => handle.callbackUrl)?.callbackUrl;
    if (stored) return stored;
    return mintJobCallback({
        tenantId: ctx.payload.tenantId,
        jobId: ctx.payload.jobId,
        ttlSeconds: CALLBACK_TTL_SECONDS,
        provider: PROVIDER,
    });
}

/** Crop (for a region), presign, persist the marker, POST, record the task id. */
async function submitRegion(ctx: Pickup, region: RegionSpec, callbackUrl: string | null): Promise<void> {
    const source = region.whole ? ctx.audioUri : await cropRegion(ctx, region);
    const url = await toFetchableUrl(source, AUDIOSHAKE_MEDIA_URL_TTL_SECONDS);
    const transcriptUrl = await transcriptUrlFor(ctx);

    // On the record BEFORE the POST, and not best-effort: without it, a Lambda that
    // dies after AudioShake accepted the task leaves nothing that says a task may
    // exist, and the next pickup would submit — and pay for — a second one.
    const marker: ProviderInvocationHandle = {
        itemIndex: region.index,
        itemId: itemIdFor(region.index),
        invocationArn: '',
        outputS3Uri: '',
        status: 'InProgress',
        ...(callbackUrl ? { callbackUrl, wake: wakePayload(ctx.payload) } : {}),
    };
    setHandle(ctx, marker);
    if (ctx.persist) await ctx.persist(ctx.handles);

    if (!callbackUrl) {
        logger.warn('AUDIOSHAKE_CALLBACK_UNAVAILABLE', {
            jobId: ctx.payload.jobId,
            regionIndex: region.index,
            detail: 'no callback URL could be minted; the task is followed by polling only',
        });
    }

    const created = await audioShakeRequest({
        credentials: ctx.credentials,
        method: 'POST',
        path: '/tasks',
        body: {
            url,
            targets: ctx.targets.map((target) => ({
                model: target.id,
                formats: targetFormats(ctx.purpose),
                ...(target.residual !== undefined ? { residual: target.residual } : {}),
                ...(target.numSpeakers !== undefined ? { numSpeakers: target.numSpeakers } : {}),
                ...(ctx.analysis?.language ? { language: ctx.analysis.language } : {}),
                ...(transcriptUrl ? { transcriptUrl } : {}),
            })),
            ...(callbackUrl ? { webhookUrl: callbackUrl } : {}),
            // The job id and region only: metadata is stored by AudioShake and echoed
            // in every listing and webhook, so nothing else belongs in it.
            metadata: metadataFor(ctx, region.index),
        },
        operation: 'AudioShake create task',
    });
    const task = parseTask(created);
    if (!task) {
        throw new AudioShakeApiError('AudioShake create task answered without a task id', {
            statusCode: 502,
            retryable: false,
            code: 'AUDIOSHAKE_RESPONSE_UNREADABLE',
        });
    }
    await recordSubmitted(ctx, marker, task.id, 'submitted');
}

/**
 * The output format a target asks for. Separation asks for WAV only, because
 * `stem-register` registers every stem as `audio/wav`. The analysis models answer
 * in JSON only (their catalog `outputFormats` is `['json']`), and JSON is the one
 * document their normalisers read.
 */
function targetFormats(purpose: TaskPurpose): string[] {
    return purpose.kind === 'separation' ? ['wav'] : ['json'];
}

/**
 * The transcript an alignment is sent, as a presigned link AudioShake fetches: the
 * caller's text, uploaded beside the job's other inputs. None when the request
 * carried no transcript, and AudioShake transcribes before it aligns.
 *
 * Uploaded on every submit attempt onto the same key, so a retry sends the same
 * text and leaves nothing behind. The link is a bearer credential like the input's,
 * and goes nowhere but the task body.
 */
async function transcriptUrlFor(ctx: Pickup): Promise<string | null> {
    const transcript = ctx.analysis?.transcript;
    if (!transcript) return null;
    const uri = await writeText(
        ctx.io.bucket,
        `${ctx.io.prefix}async-input/${jobPath(ctx)}/transcript.txt`,
        transcript,
    );
    return toFetchableUrl(uri, AUDIOSHAKE_MEDIA_URL_TTL_SECONDS);
}

async function cropRegion(
    ctx: Pickup,
    region: { index: number; startMs: number; endMs: number },
): Promise<string> {
    const info = await ctx.wav();
    if (!info) throw new WavFormatError('WAV_UNREADABLE', 'Regions need a PCM WAV input to crop from');
    // Overwrites the same key on a retry, so an interrupted crop leaves nothing behind.
    const cropped = await cropPcmWavRegion({
        sourceUri: ctx.audioUri,
        info,
        startMs: region.startMs,
        endMs: region.endMs,
        bucket: ctx.io.bucket,
        key: `${ctx.io.prefix}async-input/${jobPath(ctx)}/r${region.index}.wav`,
    });
    return cropped.uri;
}

async function recordSubmitted(
    ctx: Pickup,
    handle: ProviderInvocationHandle,
    taskId: string,
    how: 'submitted' | 'adopted',
): Promise<void> {
    setHandle(ctx, { ...handle, invocationArn: taskId });
    // Best-effort: the runner saves the handles again when this pickup parks, and if
    // the Lambda dies first the marker already on the record leads to adoption.
    await persistBestEffort(ctx, how);
    const message =
        how === 'adopted'
            ? 'Adopted the AudioShake task an interrupted pickup submitted'
            : 'AudioShake task submitted';
    logger.info(message, {
        jobId: ctx.payload.jobId,
        regionIndex: handle.itemIndex,
        taskId,
        targets: ctx.targets.length,
        withCallback: Boolean(handle.callbackUrl),
    });
}

/**
 * The most recent page of the account's tasks.
 *
 * One page because that is what an interrupted submit can need: the task it may
 * have created was created moments ago. The page's order is undocumented, so the
 * caller scans all of it rather than assuming the newest comes first.
 */
async function listRecentTasks(ctx: Pickup): Promise<AsTask[]> {
    const page = await audioShakeRequest<unknown>({
        credentials: ctx.credentials,
        method: 'GET',
        path: '/tasks',
        query: { skip: 0, take: TASK_LIST_PAGE_SIZE },
        operation: 'AudioShake list tasks',
    });
    const record = asRecord(page);
    const items = Array.isArray(page)
        ? page
        : [record.tasks, record.data, record.items, record.results].find(Array.isArray) ?? [];
    return (items as unknown[]).flatMap((item) => {
        const task = parseTask(item);
        return task ? [task] : [];
    });
}

function adoptable(tasks: readonly AsTask[], metadata: string): AsTask | null {
    const matches = tasks.filter((task) => task.metadata === metadata);
    if (matches.length > 1) {
        logger.warn('More than one AudioShake task carries this region\'s metadata; adopting the first', {
            metadata,
            taskIds: matches.map((task) => task.id),
        });
    }
    return matches[0] ?? null;
}

// ─── Polling and copying ──────────────────────────────────────────────

/**
 * Read every submitted, unfinished task; copy each terminal one; assemble when all
 * are copied. A region still processing does not hold up copying another that is done.
 */
async function pollPhase(ctx: Pickup): Promise<AudioOutcome> {
    let running = 0;
    for (const region of ctx.regions) {
        const handle = handleFor(ctx, region.index);
        if (!handle || handle.status === 'Completed') continue;
        const task = await readTask(ctx, handle.invocationArn);
        if (!isTerminal(task)) {
            running += 1;
            continue;
        }
        const copied = await copyRegion(ctx, region, handle, task);
        if (copied !== 'completed') return park(ctx, copied.parkSeconds);
    }
    if (running > 0) {
        logger.info('AudioShake tasks still processing', {
            jobId: ctx.payload.jobId,
            running,
            pollAttempts: ctx.pollAttempts + 1,
        });
        return park(ctx, AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
    }
    return assemble(ctx);
}

async function readTask(ctx: Pickup, taskId: string): Promise<AsTask> {
    const raw = await audioShakeRequest<unknown>({
        credentials: ctx.credentials,
        method: 'GET',
        path: `/tasks/${encodeURIComponent(taskId)}`,
        operation: 'AudioShake get task',
    });
    // The id asked for stands in for a body that omits it.
    return parseTask(raw, taskId) ?? { id: taskId, metadata: null, cost: null, targets: [] };
}

/**
 * Terminal once every target completed or failed. A task with no targets is still
 * being set up as far as this reader can tell, so it is polled again rather than
 * recorded as a region that produced nothing.
 */
function isTerminal(task: AsTask): boolean {
    return (
        task.targets.length > 0 &&
        task.targets.every((target) => targetState(target.status) !== 'processing')
    );
}

function targetState(status: string): 'completed' | 'error' | 'processing' {
    if (status === 'completed') return 'completed';
    if (status === 'error' || status === 'failed') return 'error';
    return 'processing';
}

/**
 * Copy one terminal region's outputs, then write its fragment and complete its handle.
 *
 * Uses the links from this pickup's read. An expired link (403) gets one re-read of
 * the task for fresh links; a retryable failure or a spent budget parks the job with
 * no delay, and the region is copied again from its first output next time — copies
 * overwrite, and the job record keeps no per-output progress.
 */
async function copyRegion(
    ctx: Pickup,
    region: RegionSpec,
    handle: ProviderInvocationHandle,
    firstRead: AsTask,
): Promise<'completed' | { parkSeconds: number }> {
    const taskId = handle.invocationArn;
    let task = firstRead;
    let plan = planOutputs(ctx, region.index, task);
    let reread = false;
    const copied = new Map<string, StreamUploadResult>();

    for (let i = 0; i < plan.length; ) {
        const item = plan[i];
        if (ctx.clock.budgetMs() < MIN_COPY_WINDOW_MS) {
            logger.info('Too little time left to start another copy; the region resumes on the next pickup', {
                jobId: ctx.payload.jobId,
                regionIndex: region.index,
                taskId,
                copied: copied.size,
                outputs: plan.length,
            });
            return { parkSeconds: 0 };
        }
        try {
            const result = await copyUrlToS3({
                url: item.link,
                bucket: ctx.io.bucket,
                key: item.s3Key,
                allowedHosts: ctx.hosts,
                maxBytes: AUDIOSHAKE_ARTIFACT_MAX_BYTES,
                contentType: item.contentType,
                timeoutMs: Math.floor(
                    Math.min(STREAM_COPY_TIMEOUT_MS, ctx.clock.remainingMs() - AUDIOSHAKE_TAIL_RESERVE_MS),
                ),
            });
            copied.set(item.s3Key, result);
            i += 1;
        } catch (error) {
            if (error instanceof StreamTransferError && error.expired && !reread) {
                reread = true;
                logger.info('An AudioShake output link expired; re-reading the task for fresh links', {
                    jobId: ctx.payload.jobId,
                    regionIndex: region.index,
                    taskId,
                    host: hostOf(item.link),
                });
                task = await readTask(ctx, taskId);
                const fresh = planOutputs(ctx, region.index, task);
                // The same outputs in the same order (the expected case) keep what was
                // copied; anything else starts the region over so no key is stale.
                if (!samePlan(plan, fresh)) {
                    copied.clear();
                    i = 0;
                }
                plan = fresh;
                continue;
            }
            if ((error instanceof StreamTransferError && error.retryable) || isTransientAwsError(error)) {
                logger.warn('An AudioShake output copy failed transiently; the region resumes next pickup', {
                    jobId: ctx.payload.jobId,
                    regionIndex: region.index,
                    taskId,
                    error: errorName(error),
                    code: errorCode(error),
                });
                return { parkSeconds: 0 };
            }
            throw error;
        }
    }

    const stems: Record<string, StemEntry> = {};
    let diarization: DiarizationBlock | undefined;
    for (const item of plan) {
        const result = copied.get(item.s3Key);
        if (!result) continue;
        if (item.kind === 'results') {
            diarization = await diarizationFromResults(ctx, region.index, result);
            continue;
        }
        stems[item.stemKey] = {
            uri: result.uri,
            sizeBytes: result.sizeBytes,
            sha256: result.sha256,
            format: item.format,
            target: item.target,
            ...(item.speaker ? { speaker: item.speaker } : {}),
        };
    }

    const bounds = await regionBounds(ctx, region);
    const info = await ctx.wav();
    const fragment: RegionFragment = {
        schemaVersion: 1,
        index: region.index,
        startMs: bounds.startMs,
        endMs: bounds.endMs,
        taskId,
        sampleRate: info?.sampleRate ?? null,
        stems,
        ...(diarization ? { diarization } : {}),
        targets: task.targets.map((target) => targetEntry(ctx, region.index, target)),
    };
    const fragmentUri = await writeJson(
        ctx.io.bucket,
        `${regionPrefix(ctx, region.index)}region.json`,
        fragment,
    );

    // The wake payload only serves a handle the wake worker can still match; a
    // finished region's would just occupy the job record.
    const { wake: _wake, ...rest } = handle;
    void _wake;
    setHandle(ctx, { ...rest, status: 'Completed', outputS3Uri: fragmentUri });
    await persistBestEffort(ctx, 'region completed');

    logger.info('AudioShake region copied', {
        jobId: ctx.payload.jobId,
        regionIndex: region.index,
        taskId,
        stems: Object.keys(stems).length,
        failedTargets: fragment.targets.filter((target) => target.status === 'error').length,
        hosts: [...new Set(plan.map((item) => hostOf(item.link)))],
        reread,
    });
    return 'completed';
}

/**
 * The outputs of one terminal task to copy, in a deterministic order.
 *
 * Every completed target's audio outputs, whatever their names — `drum_kit` returns
 * six, `multi_voice` one per speaker, and a target's `residual: true` adds one whose
 * name is undocumented — plus `multi_voice`'s JSON results. Stem keys are the output
 * name without its extension; a name already taken in the region becomes
 * `<target>.<name>`. The same task read twice yields the same plan, which is what
 * lets an interrupted region be re-copied onto the same keys.
 */
function planOutputs(ctx: Pickup, regionIndex: number, task: AsTask): OutputPlan[] {
    const prefix = regionPrefix(ctx, regionIndex);
    const used = new Set<string>();
    const plan: OutputPlan[] = [];
    let haveResults = false;

    for (const target of task.targets) {
        if (targetState(target.status) !== 'completed') continue;
        const targetName = safeToken(target.model);
        let audioOutputs = 0;
        for (const output of target.output) {
            const format = output.format.toLowerCase();
            const audio = AUDIO_FORMATS[format];
            const isResults = format === 'json' && target.model === MULTI_VOICE && !haveResults;
            if (!audio && !isResults) continue;
            if (!output.link) {
                throw new AudioShakeApiError(
                    `AudioShake task ${task.id} reports target '${target.model}' completed, but its ` +
                        `output '${safeToken(output.name)}' has no link`,
                    { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_OUTPUT_MISSING' },
                );
            }
            if (isResults) {
                haveResults = true;
                plan.push({
                    kind: 'results',
                    target: target.model,
                    stemKey: 'results',
                    format,
                    contentType: 'application/json',
                    s3Key: `${prefix}results.json`,
                    link: output.link,
                    speaker: null,
                });
                continue;
            }
            // An output with no name is the target's own stem: `vocals`, not `output`.
            const named = output.name.split(/[\\/]/).pop()?.replace(NAME_EXTENSION, '') ?? '';
            const base = named.trim() ? safeToken(named) : targetName;
            let stemKey = used.has(base) ? `${targetName}.${base}` : base;
            for (let n = 2; used.has(stemKey); n += 1) stemKey = `${targetName}.${base}.${n}`;
            used.add(stemKey);
            audioOutputs += 1;
            plan.push({
                kind: 'audio',
                target: target.model,
                stemKey,
                format,
                contentType: audio.contentType,
                s3Key: `${prefix}${stemKey}.${audio.ext}`,
                link: output.link,
                speaker: target.model === MULTI_VOICE ? stemSpeaker(base) : null,
            });
        }
        if (audioOutputs === 0) {
            // Every AudioShake target this path submits is a separation, so a completed
            // one with no audio output is a contract change, not an empty result.
            // Refused rather than skipped: skipped, the job would succeed without the
            // stem AudioShake billed for, and `missing_stems` would not list it either,
            // because the target reports itself completed.
            const formats = [...new Set(target.output.map((output) => safeToken(output.format)))];
            throw new AudioShakeApiError(
                `AudioShake task ${task.id} reports target '${target.model}' completed with no ` +
                    `audio output (formats: ${formats.length ? formats.join(', ') : 'none'})`,
                { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_OUTPUT_MISSING' },
            );
        }
    }
    return plan;
}

function samePlan(a: readonly OutputPlan[], b: readonly OutputPlan[]): boolean {
    return a.length === b.length && a.every((item, index) => item.s3Key === b[index].s3Key);
}

/** `speaker_01` → `SPEAKER_01`; any other `multi_voice` output (its residual) has no speaker. */
function stemSpeaker(base: string): string | null {
    const match = /^speaker_(\d+)$/.exec(base);
    return match ? `SPEAKER_${match[1].padStart(2, '0')}` : null;
}

/**
 * The region's `diarization` block, read back from the copy of `multi_voice`'s JSON.
 *
 * Read from our own copy rather than from the link: the link already went through
 * the host allowlist and size cap once, and the copy is what `resultsUri` names.
 * An unreadable or unexpected document costs the summary, never the stems.
 */
async function diarizationFromResults(
    ctx: Pickup,
    regionIndex: number,
    copy: StreamUploadResult,
): Promise<DiarizationBlock> {
    const block: DiarizationBlock = {
        segments: [],
        numSpeakers: null,
        confidence: { assignment: null, separation: null },
        resultsUri: copy.uri,
    };
    const parsed = copy.sizeBytes <= MAX_JSON_READ_BYTES ? await readJson(copy.bucket, copy.key) : undefined;
    if (parsed === undefined) {
        logger.warn('multi_voice results could not be read back; the diarization block is empty', {
            jobId: ctx.payload.jobId,
            regionIndex,
            sizeBytes: copy.sizeBytes,
        });
        return block;
    }
    const root = asRecord(parsed);
    const diarization = asRecord(asRecord(root.results).diarization ?? root.diarization);
    const segments = Array.isArray(diarization.segments) ? diarization.segments : [];
    for (const raw of segments) {
        const segment = asRecord(raw);
        const speaker = speakerLabel(segment.speaker);
        const start = finiteNumber(segment.start);
        const end = finiteNumber(segment.end);
        if (speaker !== null && start !== null && end !== null) block.segments.push({ speaker, start, end });
    }
    const reported = finiteNumber(diarization.num_speakers ?? diarization.numSpeakers);
    block.numSpeakers =
        reported ?? (block.segments.length > 0 ? new Set(block.segments.map((s) => s.speaker)).size : null);
    const outer = asRecord(diarization.scores);
    const scores = asRecord(outer.scores ?? outer);
    block.confidence = {
        assignment: finiteNumber(scores.assignment_confidence),
        separation: finiteNumber(scores.separation_confidence),
    };
    return block;
}

/** Where the region sits in the asset: the cut that was sent, or the whole file. */
async function regionBounds(
    ctx: Pickup,
    region: RegionSpec,
): Promise<{ startMs: number; endMs: number | null }> {
    const info = await ctx.wav();
    if (region.whole) {
        return { startMs: 0, endMs: info ? Math.round(info.durationSeconds * 1000) : null };
    }
    if (!info) throw new WavFormatError('WAV_UNREADABLE', 'Regions need a PCM WAV input to crop from');
    const extent = regionExtent(info, region);
    return { startMs: extent.startMs, endMs: extent.endMs };
}

function targetEntry(ctx: Pickup, regionIndex: number, target: AsTarget): TargetEntry {
    if (targetState(target.status) === 'completed') {
        return {
            model: target.model,
            regionIndex,
            status: 'completed',
            ...(target.cost !== null ? { credits: target.cost } : {}),
            ...(target.duration !== null ? { durationSeconds: target.duration } : {}),
        };
    }
    return {
        model: target.model,
        regionIndex,
        status: 'error',
        error: {
            code: target.error?.code ?? null,
            message: safeProviderText(target.error?.message ?? '', ctx.credentials.apiKey),
        },
    };
}

// ─── Assembly ─────────────────────────────────────────────────────────

/**
 * Write the separation manifest from every region's fragment and finish the job.
 *
 * The job succeeds when at least one target completed anywhere: a stem that did
 * separate is worth registering, and `separation-collect` names the missing ones.
 * Only a job with nothing to show fails, listing each target's AudioShake code.
 */
async function assemble(ctx: Pickup): Promise<AudioOutcome> {
    const fragments: RegionFragment[] = [];
    for (const region of ctx.regions) {
        const handle = handleFor(ctx, region.index);
        fragments.push(await readFragment(handle?.outputS3Uri ?? '', region.index));
    }
    fragments.sort((a, b) => a.index - b.index);

    const targets = fragments.flatMap((fragment) => fragment.targets);
    const completed = targets.filter((target) => target.status === 'completed');
    if (completed.length === 0) throw everyTargetFailed(targets);

    const taskIds = fragments.map((fragment) => fragment.taskId);
    // Key order is the contract's, so a reader diffing two manifests sees content only.
    const manifest = {
        schemaVersion: 1,
        model: `${PROVIDER}/${ctx.payload.providerModelId}`,
        producer: PROVIDER,
        sampleRate: fragments[0]?.sampleRate ?? null,
        regions: fragments.map((fragment) => ({
            index: fragment.index,
            startMs: fragment.startMs,
            endMs: fragment.endMs,
            taskId: fragment.taskId,
            stems: fragment.stems,
            ...(fragment.diarization ? { diarization: fragment.diarization } : {}),
        })),
        targets,
        provenance: {
            provider: PROVIDER,
            // AudioShake publishes no model versions.
            modelVersion: 'unversioned',
            requestedStems: ctx.targets.map((target) => target.id),
            taskIds,
        },
    };
    const resultUri = await writeJson(ctx.io.bucket, `${resultsPrefix(ctx)}manifest.json`, manifest);

    const stemCount = fragments.reduce((sum, fragment) => sum + Object.keys(fragment.stems).length, 0);
    const failedTargets = targets.flatMap((target) =>
        target.status === 'error'
            ? [{ model: target.model, regionIndex: target.regionIndex, code: target.error.code }]
            : [],
    );
    const usage = usageOf(ctx, completed);
    logger.info('AudioShake separation completed', {
        jobId: ctx.payload.jobId,
        regionCount: fragments.length,
        stemCount,
        failedTargetCount: failedTargets.length,
        taskCount: taskIds.length,
        credits: usage.credits,
        audioSeconds: usage.audioSeconds,
        pollAttempts: ctx.pollAttempts,
    });

    return {
        outcome: 'done',
        result: {
            resultUri,
            summary: { regionCount: fragments.length, stemCount, failedTargets, taskIds },
            provider: { name: PROVIDER, taskIds },
        },
        usage,
        providerInvocations: ctx.handles,
    };
}

/**
 * What the job consumed: credits and seconds of source audio, summed over the
 * completed targets as AudioShake reported them.
 *
 * A unit is reported only when EVERY completed target carried it. A partial sum
 * would price the job below what AudioShake billed and look exact doing it; absent
 * makes the cost an explicit unknown instead, which is the honest answer.
 */
function usageOf(
    ctx: Pickup,
    completed: ReadonlyArray<Extract<TargetEntry, { status: 'completed' }>>,
): UsageQuantities {
    const usage: UsageQuantities = {};
    const sum = (values: number[]) =>
        Math.round(values.reduce((total, value) => total + value, 0) * 1000) / 1000;
    const credits = completed.flatMap((target) => (target.credits !== undefined ? [target.credits] : []));
    const seconds = completed.flatMap((target) =>
        target.durationSeconds !== undefined ? [target.durationSeconds] : [],
    );
    if (credits.length === completed.length) usage.credits = sum(credits);
    if (seconds.length === completed.length) usage.audioSeconds = sum(seconds);
    const partial = (reported: number) => reported > 0 && reported < completed.length;
    if (partial(credits.length) || partial(seconds.length)) {
        logger.warn('AudioShake reported usage for only some completed targets; the unit is left unmeasured', {
            jobId: ctx.payload.jobId,
            completed: completed.length,
            withCredits: credits.length,
            withDuration: seconds.length,
        });
    }
    return usage;
}

function everyTargetFailed(targets: readonly TargetEntry[]): AudioShakeApiError {
    const parts = targets.flatMap((target) => {
        if (target.status !== 'error') return [];
        const code = target.error.code ?? 'no code';
        // Already redacted when the fragment was written.
        const detail = target.error.message ? ` — ${target.error.message.slice(0, 120)}` : '';
        return [`${target.model} (r${target.regionIndex}): ${code}${detail}`];
    });
    return new AudioShakeApiError(
        `Every AudioShake target failed, so the job produced no stems: ${parts.join('; ')}`.slice(0, 1500),
        { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_TASK_FAILED' },
    );
}

async function readFragment(uri: string, index: number): Promise<RegionFragment> {
    const location = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
    const parsed = location ? await readJson(location[1], location[2]) : undefined;
    const fragment = asRecord(parsed);
    if (!location || fragment.index !== index || !Array.isArray(fragment.targets)) {
        throw new AudioShakeApiError(`The stored result for region ${index} could not be read back`, {
            statusCode: 500,
            retryable: false,
            code: 'AUDIOSHAKE_FRAGMENT_UNREADABLE',
        });
    }
    return fragment as unknown as RegionFragment;
}

// ─── Analysis ─────────────────────────────────────────────────────────

/** Read the analysis task; once it is terminal, copy and normalise its result. */
async function pollAnalysis(ctx: Pickup, mode: AudioShakeAnalysisMode): Promise<AudioOutcome> {
    const handle = submittedHandle(ctx, 0);
    // Unreachable in practice: `runPickup` submits before it polls.
    if (!handle) return submitPhase(ctx);
    const task = await readTask(ctx, handle.invocationArn);
    if (!isTerminal(task)) {
        logger.info('AudioShake task still processing', {
            jobId: ctx.payload.jobId,
            mode,
            taskId: handle.invocationArn,
            pollAttempts: ctx.pollAttempts + 1,
        });
        return park(ctx, AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
    }
    return collectAnalysis(ctx, mode, handle, task);
}

/**
 * Copy a terminal analysis task's JSON into S3, normalise it, and write the result.
 *
 * Copied before it is parsed — through the same host allowlist as a stem, under its
 * own size cap — and parsed from our copy, which is what `rawUri` names: the raw
 * document stays available to re-normalise, and nothing is parsed that the cap did
 * not bound. An expired link gets one re-read of the task for a fresh one. A
 * retryable failure or a spent budget parks the job with no delay, and the next
 * pickup copies again with fresh links onto the same key.
 */
async function collectAnalysis(
    ctx: Pickup,
    mode: AudioShakeAnalysisMode,
    handle: ProviderInvocationHandle,
    firstRead: AsTask,
): Promise<AudioOutcome> {
    const taskId = handle.invocationArn;
    const model = ctx.payload.providerModelId;
    const rawKey = `${regionPrefix(ctx, 0)}${safeToken(model)}.json`;
    let task = firstRead;
    let found = analysisOutputOf(ctx, mode, task);
    let reread = false;
    let copy: StreamUploadResult | undefined;

    while (!copy) {
        if (ctx.clock.budgetMs() < MIN_COPY_WINDOW_MS) {
            logger.info('Too little time left to copy the AudioShake result; it is copied on the next pickup', {
                jobId: ctx.payload.jobId,
                mode,
                taskId,
            });
            return park(ctx, 0);
        }
        try {
            copy = await copyUrlToS3({
                url: found.link,
                bucket: ctx.io.bucket,
                key: rawKey,
                allowedHosts: ctx.hosts,
                maxBytes: AUDIOSHAKE_RESULT_MAX_BYTES,
                contentType: 'application/json',
                timeoutMs: Math.floor(
                    Math.min(STREAM_COPY_TIMEOUT_MS, ctx.clock.remainingMs() - AUDIOSHAKE_TAIL_RESERVE_MS),
                ),
            });
        } catch (error) {
            if (error instanceof StreamTransferError && error.expired && !reread) {
                reread = true;
                logger.info('The AudioShake result link expired; re-reading the task for a fresh link', {
                    jobId: ctx.payload.jobId,
                    mode,
                    taskId,
                    host: hostOf(found.link),
                });
                task = await readTask(ctx, taskId);
                found = analysisOutputOf(ctx, mode, task);
                continue;
            }
            if ((error instanceof StreamTransferError && error.retryable) || isTransientAwsError(error)) {
                logger.warn('Copying the AudioShake result failed transiently; it is copied on the next pickup', {
                    jobId: ctx.payload.jobId,
                    mode,
                    taskId,
                    error: errorName(error),
                    code: errorCode(error),
                });
                return park(ctx, 0);
            }
            throw error;
        }
    }

    const document = await readJson(copy.bucket, copy.key, AUDIOSHAKE_RESULT_MAX_BYTES);
    if (document === undefined) {
        throw new AudioShakeApiError(
            `AudioShake's ${describeAnalysisMode(mode)} result for task ${taskId} is not a JSON document`,
            { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_RESULT_UNREADABLE' },
        );
    }
    const normalised = normaliseAudioShakeAnalysis(mode, document);
    if (normalised.dropped > 0) {
        logger.warn('Unreadable entries were dropped from the AudioShake result', {
            jobId: ctx.payload.jobId,
            mode,
            taskId,
            dropped: normalised.dropped,
        });
    }

    // Key order is the contract's, so a reader diffing two results sees content only.
    const resultDocument = {
        schemaVersion: 1,
        producer: PROVIDER,
        model: `${PROVIDER}/${model}`,
        mode,
        taskId,
        rawUri: copy.uri,
        durationSeconds: found.target.duration,
        [normalised.key]: normalised.block,
        provenance: {
            provider: PROVIDER,
            // AudioShake publishes no model versions.
            modelVersion: 'unversioned',
            taskIds: [taskId],
        },
    };
    const resultUri = await writeJson(ctx.io.bucket, `${resultsPrefix(ctx)}result.json`, resultDocument);

    // The wake payload only serves a handle the wake worker can still match.
    const { wake: _wake, ...rest } = handle;
    void _wake;
    setHandle(ctx, { ...rest, status: 'Completed', outputS3Uri: resultUri });
    const usage = analysisUsage(task, found.target);
    logger.info('AudioShake analysis completed', {
        jobId: ctx.payload.jobId,
        mode,
        taskId,
        ...normalised.summary,
        credits: usage.credits,
        audioSeconds: usage.audioSeconds,
        host: hostOf(found.link),
        reread,
        pollAttempts: ctx.pollAttempts,
    });

    return {
        outcome: 'done',
        result: {
            resultUri,
            summary: normalised.summary,
            provider: { name: PROVIDER, taskIds: [taskId] },
            // A lyric transcription also answers in the envelope every queued
            // transcription answers in, so a transcription consumer reads
            // `output.{text,language,segments}` whichever provider ran it. AudioShake's
            // transcription has no timing, so it has no segments; its timed lyrics are
            // the alignment model's.
            ...(normalised.key === 'transcription'
                ? {
                      output: {
                          text: normalised.block.text,
                          language: normalised.block.language,
                          segments: [],
                      },
                  }
                : {}),
        },
        usage,
        providerInvocations: ctx.handles,
    };
}

/**
 * The analysis target and its JSON output's link, or why there is none.
 *
 * The task has one target, so its failure is the job's: the error carries
 * AudioShake's code and its redacted message, and nothing is copied. A target
 * reported completed with no JSON output is a contract change, refused rather than
 * read as "nothing found" — AudioShake billed it as done.
 */
function analysisOutputOf(
    ctx: Pickup,
    mode: AudioShakeAnalysisMode,
    task: AsTask,
): { target: AsTarget; link: string } {
    const model = ctx.payload.providerModelId;
    // `isTerminal` admits only a task with targets, so the fallback always exists.
    const target = task.targets.find((candidate) => candidate.model === model) ?? task.targets[0];
    if (targetState(target.status) === 'error') {
        const code = target.error?.code ?? 'no code';
        const text = safeProviderText(target.error?.message ?? '', ctx.credentials.apiKey).slice(0, 120);
        throw new AudioShakeApiError(
            `AudioShake ${describeAnalysisMode(mode)} failed: task ${task.id}, target '${model}', ` +
                `error ${code}${text ? ` — ${text}` : ''}`,
            { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_TASK_FAILED' },
        );
    }
    const output = target.output.find((candidate) => candidate.format === 'json');
    if (!output?.link) {
        const formats = [...new Set(target.output.map((candidate) => safeToken(candidate.format)))];
        throw new AudioShakeApiError(
            `AudioShake task ${task.id} reports target '${model}' completed with no JSON output ` +
                `(formats: ${formats.length ? formats.join(', ') : 'none'})`,
            { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_OUTPUT_MISSING' },
        );
    }
    return { target, link: output.link };
}

/**
 * What the task consumed, as AudioShake reported it: the target's seconds of source
 * audio and its credits. The task has one target, so the task's own `cost` is that
 * target's when the target carries none. A unit AudioShake did not report is left
 * out — unmeasured, not zero — so the cost reads unknown rather than free.
 */
function analysisUsage(task: AsTask, target: AsTarget): UsageQuantities {
    const credits = target.cost ?? task.cost;
    return {
        ...(target.duration !== null ? { audioSeconds: target.duration } : {}),
        ...(credits !== null ? { credits } : {}),
    };
}

// ─── Re-drive ─────────────────────────────────────────────────────────

/**
 * `pending`, unless the job has used up its pickups.
 *
 * Every re-drive counts — polls, throttled parks, interrupted copies — so the bound
 * caps the job however it is spending its time, and the job deadline derived from
 * the same constant (`deadlineMsFor`) cannot disagree with it.
 */
function park(ctx: Pickup, delaySeconds: number): AudioOutcome {
    if (ctx.pollAttempts >= AUDIOSHAKE_MAX_POLL_ATTEMPTS) throw timedOut(ctx);
    return {
        outcome: 'pending',
        providerInvocations: ctx.handles,
        requeueDelaySeconds: Math.min(MAX_REQUEUE_DELAY_SECONDS, Math.max(0, Math.ceil(delaySeconds))),
    };
}

function timedOut(ctx: Pickup): AudioShakeApiError {
    const open = ctx.handles
        .filter((handle) => handle.invocationArn && handle.status !== 'Completed')
        .map((handle) => handle.invocationArn);
    const unsubmitted = ctx.regions.filter((region) => !submittedHandle(ctx, region.index)).length;
    const minutes = Math.round((AUDIOSHAKE_MAX_POLL_ATTEMPTS * AUDIOSHAKE_REQUEUE_DELAY_SECONDS) / 60);
    const { purpose } = ctx;
    const what = purpose.kind === 'separation' ? 'separation' : describeAnalysisMode(purpose.mode);
    const neverSubmitted =
        purpose.kind === 'separation' ? `${unsubmitted} region(s) never submitted` : 'the task was never submitted';
    return new AudioShakeApiError(
        `AudioShake ${what} did not complete within ${AUDIOSHAKE_MAX_POLL_ATTEMPTS} pickups ` +
            `(~${minutes} minutes); unfinished task(s): ${open.join(', ') || 'none'}` +
            (unsubmitted > 0 ? `; ${neverSubmitted}` : '') +
            '. AudioShake has no cancel, so a running task may still finish and be billed.',
        { statusCode: 504, retryable: false, code: 'AUDIOSHAKE_TASK_TIMEOUT' },
    );
}

/**
 * The re-drive delay for a failure worth waiting out, or null for one that is not.
 *
 * A throttled AudioShake call parks for its `Retry-After` (the 60 requests/s limit is
 * per account); other retryable AudioShake failures and transient AWS faults wait one
 * poll interval; a retryable transfer failure resumes at once.
 */
function transientDelaySeconds(error: unknown): number | null {
    if (error instanceof AudioShakeApiError) {
        if (error.throttled) return error.retryAfterSeconds ?? THROTTLE_DELAY_SECONDS;
        return error.retryable ? (error.retryAfterSeconds ?? AUDIOSHAKE_REQUEUE_DELAY_SECONDS) : null;
    }
    if (error instanceof StreamTransferError) return error.retryable ? 0 : null;
    return isTransientAwsError(error) ? AUDIOSHAKE_REQUEUE_DELAY_SECONDS : null;
}

/** An AWS SDK error a later attempt can get past: throttling, a 5xx, a timeout. */
function isTransientAwsError(error: unknown): boolean {
    if (!error || typeof error !== 'object') return false;
    const fault = error as {
        name?: unknown;
        $metadata?: { httpStatusCode?: number };
        $retryable?: unknown;
        $fault?: unknown;
    };
    if (fault.name === 'TimeoutError') return true;
    if (!fault.$metadata && fault.$fault === undefined) return false;
    const status = fault.$metadata?.httpStatusCode ?? 0;
    return Boolean(fault.$retryable) || fault.$fault === 'server' || status >= 500 || status === 429;
}

// ─── Handles ──────────────────────────────────────────────────────────

function itemIdFor(index: number): string {
    return `audioshake-r${index}`;
}

function metadataFor(ctx: Pickup, index: number): string {
    return `${ctx.payload.jobId}:r${index}`;
}

function handleFor(ctx: Pickup, index: number): ProviderInvocationHandle | undefined {
    return ctx.handles.find((handle) => handle.itemIndex === index);
}

function submittedHandle(ctx: Pickup, index: number): ProviderInvocationHandle | undefined {
    const handle = handleFor(ctx, index);
    return handle?.invocationArn ? handle : undefined;
}

/**
 * Replace a region's handle with a NEW array. Arrays already handed to
 * `persistHandles` are never touched, so what was saved stays what was saved.
 */
function setHandle(ctx: Pickup, handle: ProviderInvocationHandle): void {
    ctx.handles = [...ctx.handles.filter((h) => h.itemIndex !== handle.itemIndex), handle].sort(
        (a, b) => a.itemIndex - b.itemIndex,
    );
}

/** The re-drive message without the request body, so a callback can wake the job. */
function wakePayload(payload: HydratedJobPayload): Record<string, unknown> {
    const { requestPayload: _omitted, ...wake } = payload;
    void _omitted;
    return wake as Record<string, unknown>;
}

/**
 * Save the handles mid-pickup when a failure to do so is survivable: the runner
 * saves them again when the pickup ends. A refused transition is not survivable —
 * the job was closed under us — so it propagates instead of copying for nobody.
 */
async function persistBestEffort(ctx: Pickup, after: string): Promise<void> {
    if (!ctx.persist) return;
    try {
        await ctx.persist(ctx.handles);
    } catch (error) {
        if (errorName(error) === 'JobTransitionError') throw error;
        logger.warn('Could not save AudioShake handles mid-pickup; they are saved when the pickup ends', {
            jobId: ctx.payload.jobId,
            after,
            error: errorName(error),
        });
    }
}

// ─── S3 ───────────────────────────────────────────────────────────────

const jobPath = (ctx: Pickup) => `${ctx.payload.tenantId}/${ctx.payload.jobId}`;
const resultsPrefix = (ctx: Pickup) => `${ctx.io.prefix}async-output/results/${jobPath(ctx)}/`;
const regionPrefix = (ctx: Pickup, index: number) => `${resultsPrefix(ctx)}r${index}/`;

/** The input's size from HEAD, for an input that is not a PCM WAV. */
async function headObjectSize(uri: string): Promise<number> {
    const location = /^s3:\/\/([^/]+)\/(.+)$/.exec(uri);
    if (!location) return 0;
    const head = await s3().send(new HeadObjectCommand({ Bucket: location[1], Key: location[2] }));
    return typeof head.ContentLength === 'number' ? head.ContentLength : 0;
}

/**
 * A JSON document written by this module or copied by it; `undefined` when over
 * `maxBytes` or not JSON. The cap is the caller's: `multi_voice` results and our own
 * fragments take the default, an analysis result its own larger copy cap.
 */
async function readJson(bucket: string, key: string, maxBytes = MAX_JSON_READ_BYTES): Promise<unknown> {
    const answer = await s3().send(new GetObjectCommand({ Bucket: bucket, Key: key }));
    const body = answer.Body as unknown;
    if (!body || typeof (body as AsyncIterable<Uint8Array>)[Symbol.asyncIterator] !== 'function') {
        return undefined;
    }
    const chunks: Uint8Array[] = [];
    let total = 0;
    for await (const chunk of body as AsyncIterable<Uint8Array>) {
        total += chunk.byteLength;
        // Returning from the loop closes the stream rather than draining it.
        if (total > maxBytes) return undefined;
        chunks.push(chunk);
    }
    try {
        return JSON.parse(Buffer.concat(chunks, total).toString('utf8'));
    } catch {
        return undefined;
    }
}

async function writeJson(bucket: string, key: string, value: unknown): Promise<string> {
    const bytes = Buffer.from(JSON.stringify(value), 'utf8');
    const written = await uploadStreamToS3({
        bucket,
        key,
        body: (async function* () {
            yield bytes;
        })(),
        contentType: 'application/json',
    });
    return written.uri;
}

async function writeText(bucket: string, key: string, text: string): Promise<string> {
    const bytes = Buffer.from(text, 'utf8');
    const written = await uploadStreamToS3({
        bucket,
        key,
        body: (async function* () {
            yield bytes;
        })(),
        contentType: 'text/plain; charset=utf-8',
    });
    return written.uri;
}

// ─── Parsing ──────────────────────────────────────────────────────────

function parseTask(raw: unknown, fallbackId?: string): AsTask | null {
    const body = asRecord(raw);
    const id = typeof body.id === 'string' && body.id ? body.id : fallbackId;
    if (!id) return null;
    const targets = Array.isArray(body.targets) ? body.targets.map(parseTarget) : [];
    return {
        id,
        metadata: typeof body.metadata === 'string' ? body.metadata : null,
        cost: finiteNumber(body.cost),
        targets,
    };
}

function parseTarget(raw: unknown): AsTarget {
    const target = asRecord(raw);
    const error = target.error && typeof target.error === 'object' ? asRecord(target.error) : null;
    return {
        model: typeof target.model === 'string' && target.model ? target.model : 'unknown',
        status: typeof target.status === 'string' ? target.status.toLowerCase() : 'processing',
        output: Array.isArray(target.output) ? target.output.map(parseOutput) : [],
        cost: finiteNumber(target.cost),
        duration: finiteNumber(target.duration),
        error: error
            ? {
                  code: providerErrorCode(error.code),
                  message: typeof error.message === 'string' ? error.message : '',
              }
            : null,
    };
}

function parseOutput(raw: unknown): AsOutput {
    const output = asRecord(raw);
    const name = typeof output.name === 'string' ? output.name : '';
    return {
        name,
        format: normaliseFormat(typeof output.format === 'string' ? output.format : '', name),
        link: typeof output.link === 'string' && output.link ? output.link : null,
    };
}

/**
 * An output's format as a bare lower-case token (`wav`, `json`), whatever spelling
 * AudioShake used.
 *
 * The API documents `format: "wav"`. A MIME type (`audio/wav`, `audio/x-wav`,
 * `audio/mpeg`) or a leading dot is read the same way, and an output with no format
 * falls back to its name's extension. Without this, an unexpected spelling would not
 * match {@link AUDIO_FORMATS}, the output would be skipped, and a target AudioShake
 * billed as completed would contribute no stem. `planOutputs` now refuses that case
 * outright; this keeps the refusal for formats that really are unknown. An
 * unrecognised spelling is returned as it is, so it is never mislabelled.
 */
function normaliseFormat(format: string, name: string): string {
    let token = format.trim().toLowerCase();
    if (!token) token = (/\.([a-z0-9]+)$/i.exec(name)?.[1] ?? '').toLowerCase();
    token = token.replace(/^\./, '');
    const slash = token.lastIndexOf('/');
    if (slash >= 0) token = token.slice(slash + 1);
    token = token.replace(/^x-/, '');
    if (token === 'mpeg') return 'mp3';
    if (token === 'wave' || token === 'vnd.wave') return 'wav';
    if (token === 'aif') return 'aiff';
    return token;
}

/** AudioShake's per-target code: documented as a number; an identifier-shaped string is kept too. */
function providerErrorCode(value: unknown): number | string | null {
    if (typeof value === 'number' && Number.isFinite(value)) return value;
    if (typeof value === 'string' && /^[A-Za-z0-9_.-]{1,64}$/.test(value)) return value;
    return null;
}

// ─── Small helpers ────────────────────────────────────────────────────

/**
 * A provider-supplied name as an S3-key- and role-safe token: lower-case
 * `a-z 0-9 _ -`. Output names are AudioShake's text and become object keys and
 * representation roles, so a `/`, `..` or `.` in one must not reach either; the
 * dot is reserved for the `<target>.<name>` collision form.
 */
function safeToken(value: string): string {
    const token = value
        .trim()
        .toLowerCase()
        .replace(/[^a-z0-9_-]+/g, '_')
        .replace(/^_+|_+$/g, '');
    return token || 'output';
}

/** AudioShake's text as it may be stored: no key, no URL, bounded. */
function safeProviderText(text: string, apiKey: string | undefined): string {
    const withoutKey = apiKey ? text.split(apiKey).join('[REDACTED]') : text;
    return redactUrls(withoutKey).slice(0, MAX_TARGET_ERROR_TEXT);
}

/** A link's host for a log line — the most of a link that is ever logged. */
function hostOf(link: string): string {
    try {
        return new URL(link).hostname;
    } catch {
        return 'unparseable';
    }
}

function errorName(error: unknown): string {
    return error instanceof Error ? error.name : typeof error;
}

function errorCode(error: unknown): string | undefined {
    const code = (error as { code?: unknown } | null)?.code;
    return typeof code === 'string' ? code : undefined;
}

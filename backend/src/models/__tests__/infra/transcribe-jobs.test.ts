/**
 * Unit tests for the Amazon Transcribe batch adapter: infra/transcribe-jobs.ts
 *
 * The output fixture follows the documented Transcribe output document exactly:
 * `results.transcripts[].transcript` for the full text, `results.audio_segments[]`
 * for phrase cues with real `start_time`/`end_time`, and `results.items[]` for
 * per-token confidences that `audio_segments[].items` indexes into. Times are
 * STRINGS in that document, which is why every read goes through `Number()`.
 *
 * What these tests pin down:
 *  - The job NAME carries the tenant, because a `Transcribe Job State Change`
 *    event's detail is only `{TranscriptionJobName, TranscriptionJobStatus}` —
 *    there is no `userMetadata` to correlate through, unlike MediaConvert. If the
 *    name grammar changes here it must change in
 *    `backend/src/pipelines/workers/async_job_router/correlation.py` too, or
 *    every completion event is dropped and executions hang until their deadline.
 *  - A foreign job name parses to null. The EventBridge rule matches every
 *    `aws.transcribe` event in the account, so jobs this platform never started
 *    do arrive and must not be misattributed to a tenant.
 *  - Reading another tenant's job is NOT FOUND, not forbidden — a 403 would
 *    confirm the job exists.
 *  - A malformed cue is dropped, never repaired. Segment batches are validated
 *    all-or-nothing downstream, so one invented range discards a whole transcript.
 *  - `translate: true` is a hard rejection. Amazon Transcribe cannot translate,
 *    and ignoring the flag would return verbatim cues while reporting success.
 *  - An explicit `LanguageCode` is always passed, and a missing one is REJECTED
 *    rather than falling back to identification: automatic identification emits
 *    `Language Identification State Change` instead of the job-state-change event
 *    the pipeline's completion rule matches, so an auto-detect job would
 *    transcribe fine and still leave the execution parked.
 */
import { describe, it, expect, afterEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import {
    TranscribeClient,
    StartTranscriptionJobCommand,
    GetTranscriptionJobCommand,
} from '@aws-sdk/client-transcribe';
import { TranscriptionError } from '../../infra/transcription-adapters.js';
import {
    buildTranscriptionJobName,
    parseTenantFromTranscriptionJobName,
    normalizeTranscribeOutput,
    startTranscriptionJob,
    speakerLabelSettings,
    transcriptionIdempotencySeed,
    getTranscriptionJobResult,
    _setTranscribeClient,
    _setTranscriptFetchFn,
    _resetTranscribeSeams,
    _clientForTest,
} from '../../infra/transcribe-jobs.js';

// ─── Fixtures ─────────────────────────────────────────────────────────

/**
 * A Transcribe output document for two utterances by one speaker.
 *
 * `audio_segments[].items` are indexes into `results.items`; punctuation items
 * carry confidence 0 and must be excluded from the cue average or every cue is
 * dragged down.
 */
const TRANSCRIBE_OUTPUT = {
    jobName: 'mltx.ZGVmYXVsdA.0123456789abcdef0123456789abcdef',
    accountId: '123456789012',
    status: 'COMPLETED',
    results: {
        transcripts: [{ transcript: 'The quarterly dividend was approved. Northwind reports growth.' }],
        items: [
            { type: 'pronunciation', start_time: '0.0', end_time: '0.4', alternatives: [{ confidence: '0.99', content: 'The' }], speaker_label: 'spk_0' },
            { type: 'pronunciation', start_time: '0.4', end_time: '1.0', alternatives: [{ confidence: '0.97', content: 'quarterly' }], speaker_label: 'spk_0' },
            { type: 'pronunciation', start_time: '1.0', end_time: '1.6', alternatives: [{ confidence: '0.95', content: 'dividend' }], speaker_label: 'spk_0' },
            { type: 'pronunciation', start_time: '1.6', end_time: '1.9', alternatives: [{ confidence: '0.98', content: 'was' }], speaker_label: 'spk_0' },
            { type: 'pronunciation', start_time: '1.9', end_time: '2.5', alternatives: [{ confidence: '0.93', content: 'approved' }], speaker_label: 'spk_0' },
            { type: 'punctuation', alternatives: [{ confidence: '0.0', content: '.' }] },
            { type: 'pronunciation', start_time: '2.8', end_time: '3.4', alternatives: [{ confidence: '0.91', content: 'Northwind' }], speaker_label: 'spk_0' },
            { type: 'pronunciation', start_time: '3.4', end_time: '3.9', alternatives: [{ confidence: '0.89', content: 'reports' }], speaker_label: 'spk_0' },
            { type: 'pronunciation', start_time: '3.9', end_time: '4.4', alternatives: [{ confidence: '0.94', content: 'growth' }], speaker_label: 'spk_0' },
            { type: 'punctuation', alternatives: [{ confidence: '0.0', content: '.' }] },
        ],
        audio_segments: [
            {
                id: 0,
                transcript: 'The quarterly dividend was approved.',
                start_time: '0.0',
                end_time: '2.5',
                items: [0, 1, 2, 3, 4, 5],
                speaker_label: 'spk_0',
            },
            {
                id: 1,
                transcript: 'Northwind reports growth.',
                start_time: '2.8',
                end_time: '4.4',
                items: [6, 7, 8, 9],
                speaker_label: 'spk_0',
            },
        ],
    },
};

const transcribeMock = mockClient(TranscribeClient);

/** A fetch double returning one JSON body for the transcript download. */
function jsonFetch(body: unknown, init: { ok?: boolean; status?: number } = {}) {
    return vi.fn(async () =>
        ({
            ok: init.ok ?? true,
            status: init.status ?? 200,
            text: async () => JSON.stringify(body),
        }) as unknown as Response,
    );
}

afterEach(() => {
    transcribeMock.reset();
    _resetTranscribeSeams();
});

// ─── Job naming: the tenant correlation channel ────────────────────────

describe('transcription job names carry their tenant', () => {
    it('round-trips a tenant id through the job name', () => {
        const name = buildTranscriptionJobName('default');
        expect(parseTenantFromTranscriptionJobName(name)).toBe('default');
    });

    it('round-trips a tenant id containing characters Transcribe forbids', () => {
        // Transcribe job names allow only [0-9a-zA-Z._-], so the tenant segment is
        // base64url — a tenant id with a slash or a colon must still survive.
        const tenantId = 'tenant/with:odd chars';
        const name = buildTranscriptionJobName(tenantId);
        expect(name).toMatch(/^[0-9a-zA-Z._-]+$/);
        expect(parseTenantFromTranscriptionJobName(name)).toBe(tenantId);
    });

    it('produces a distinct name per submission when no seed is given', () => {
        expect(buildTranscriptionJobName('default')).not.toBe(buildTranscriptionJobName('default'));
    });

    it('produces the SAME name for the same idempotency seed', () => {
        // The whole point: StartTranscriptionJob has no client token, so the job
        // name is Transcribe's only idempotency control. A retry must rebuild the
        // name it used the first time.
        const seed = 'exec-1:inst-1:s3://bucket/a.mp3';
        expect(buildTranscriptionJobName('default', seed)).toBe(
            buildTranscriptionJobName('default', seed),
        );
    });

    it('produces different names for different seeds', () => {
        expect(buildTranscriptionJobName('default', 'exec-1:inst-1:s3://bucket/a.mp3')).not.toBe(
            buildTranscriptionJobName('default', 'exec-1:inst-2:s3://bucket/a.mp3'),
        );
    });

    it('keeps the 3-part grammar both parsers require, for a seeded name', () => {
        // Both parsers of this name — the regex below and `_TRANSCRIBE_JOB_UUID_RE`
        // in the pipelines async_job_router — demand exactly 32 lowercase hex chars
        // in the third segment. A wider digest, or base64, and every completion
        // event for our own jobs is silently dropped as "not ours".
        const name = buildTranscriptionJobName('default', 'exec-1:inst-1:s3://bucket/a.mp3');
        expect(name).toMatch(/^mltx\.[A-Za-z0-9_-]+\.[0-9a-f]{32}$/);
        expect(parseTenantFromTranscriptionJobName(name)).toBe('default');
    });

    it('keeps a seeded name inside the 200-character limit', () => {
        const name = buildTranscriptionJobName('t-' + 'x'.repeat(60), 'a'.repeat(500));
        expect(name.length).toBeLessThanOrEqual(200);
    });

    it('stays inside Transcribe\u2019s 200-character limit', () => {
        expect(buildTranscriptionJobName('t-' + 'x'.repeat(60)).length).toBeLessThanOrEqual(200);
    });

    it('rejects a tenant id too long to encode', () => {
        expect(() => buildTranscriptionJobName('t-' + 'x'.repeat(400))).toThrow(TranscriptionError);
    });

    it('returns null for a job name this platform did not create', () => {
        // The EventBridge rule matches every aws.transcribe event in the account,
        // so foreign jobs arrive and must be ignored rather than misattributed.
        expect(parseTenantFromTranscriptionJobName('my-first-transcription-job')).toBeNull();
        expect(parseTenantFromTranscriptionJobName('mltx.ZGVmYXVsdA')).toBeNull();
        expect(parseTenantFromTranscriptionJobName('other.ZGVmYXVsdA.0123456789abcdef0123456789abcdef')).toBeNull();
        expect(parseTenantFromTranscriptionJobName('')).toBeNull();
    });

    it('returns null when the uuid segment is not a uuid', () => {
        expect(parseTenantFromTranscriptionJobName('mltx.ZGVmYXVsdA.not-a-uuid')).toBeNull();
    });

    it('returns null when the tenant segment is not base64url this code emitted', () => {
        expect(
            parseTenantFromTranscriptionJobName('mltx.!!!.0123456789abcdef0123456789abcdef'),
        ).toBeNull();
    });
});

// ─── Normalization ────────────────────────────────────────────────────

describe('normalizeTranscribeOutput', () => {
    it('emits one cue per audio_segment with start + duration, never an end', () => {
        const result = normalizeTranscribeOutput(TRANSCRIBE_OUTPUT, { language: 'en-US' });
        expect(result.segments).toHaveLength(2);

        const [first, second] = result.segments;
        expect(first!.timeRange).toEqual({
            startTime: { value: 0, rate: 1 },
            duration: { value: 2.5, rate: 1 },
        });
        expect(first!.timeRange).not.toHaveProperty('endTime');
        expect(second!.timeRange.startTime.value).toBeCloseTo(2.8);
        expect(second!.timeRange.duration.value).toBeCloseTo(1.6);
    });

    it('carries the speaker label verbatim', () => {
        const result = normalizeTranscribeOutput(TRANSCRIBE_OUTPUT);
        expect(result.segments.map((s) => s.speaker)).toEqual(['spk_0', 'spk_0']);
    });

    it('averages the confidences of the cue\u2019s pronunciation tokens only', () => {
        const result = normalizeTranscribeOutput(TRANSCRIBE_OUTPUT);
        // (0.99 + 0.97 + 0.95 + 0.98 + 0.93) / 5 — the punctuation item's 0.0 is
        // excluded, or every cue would be dragged toward zero.
        expect(result.segments[0]!.confidence).toBeCloseTo(0.964, 3);
        // (0.91 + 0.89 + 0.94) / 3
        expect(result.segments[1]!.confidence).toBeCloseTo(0.9133, 3);
    });

    it('prefers the document\u2019s full transcript over joining cues', () => {
        const result = normalizeTranscribeOutput(TRANSCRIBE_OUTPUT);
        expect(result.text).toBe('The quarterly dividend was approved. Northwind reports growth.');
    });

    it('derives duration from the last cue end', () => {
        const result = normalizeTranscribeOutput(TRANSCRIBE_OUTPUT);
        expect(result.durationSeconds).toBeCloseTo(4.4);
    });

    it('takes the language from the document when present, else the job', () => {
        expect(normalizeTranscribeOutput(TRANSCRIBE_OUTPUT, { language: 'en-US' }).language).toBe('en-US');
        const withDocLanguage = {
            results: { ...TRANSCRIBE_OUTPUT.results, language_code: 'fr-FR' },
        };
        expect(normalizeTranscribeOutput(withDocLanguage, { language: 'en-US' }).language).toBe('fr-FR');
    });

    it('drops a malformed cue instead of failing the batch', () => {
        const payload = {
            results: {
                transcripts: [{ transcript: 'ok' }],
                items: [],
                audio_segments: [
                    // zero duration — cannot describe a range
                    { transcript: 'bad', start_time: '1.0', end_time: '1.0', items: [] },
                    // negative start
                    { transcript: 'bad', start_time: '-1.0', end_time: '2.0', items: [] },
                    // no text
                    { transcript: '   ', start_time: '3.0', end_time: '4.0', items: [] },
                    // usable
                    { transcript: 'good', start_time: '5.0', end_time: '6.0', items: [] },
                ],
            },
        };
        const result = normalizeTranscribeOutput(payload);
        expect(result.segments).toHaveLength(1);
        expect(result.segments[0]!.text).toBe('good');
    });

    it('reports null confidence rather than zero when no token is referenced', () => {
        const payload = {
            results: {
                transcripts: [{ transcript: 'x' }],
                items: [],
                audio_segments: [{ transcript: 'x', start_time: '0.0', end_time: '1.0', items: [] }],
            },
        };
        expect(normalizeTranscribeOutput(payload).segments[0]!.confidence).toBeNull();
    });

    it('falls back to grouping items when audio_segments is absent', () => {
        const payload = { results: { transcripts: [{ transcript: '' }], items: TRANSCRIBE_OUTPUT.results.items } };
        const result = normalizeTranscribeOutput(payload);
        expect(result.segments).toHaveLength(2);
        expect(result.segments[0]!.text).toBe('The quarterly dividend was approved.');
        expect(result.segments[1]!.text).toBe('Northwind reports growth.');
        expect(result.segments[0]!.timeRange.startTime.value).toBe(0);
    });

    it('returns an empty transcript rather than throwing on an empty document', () => {
        const result = normalizeTranscribeOutput({ results: {} });
        expect(result.segments).toEqual([]);
        expect(result.text).toBe('');
        expect(result.durationSeconds).toBeNull();
    });

    it('times every word of a cue, with its punctuation joined to the word before', () => {
        const [first] = normalizeTranscribeOutput(TRANSCRIBE_OUTPUT).segments;
        expect(first!.words).toEqual([
            { word: 'The', probability: 0.99, start: 0, end: 0.4 },
            { word: 'quarterly', probability: 0.97, start: 0.4, end: 1 },
            { word: 'dividend', probability: 0.95, start: 1, end: 1.6 },
            { word: 'was', probability: 0.98, start: 1.6, end: 1.9 },
            { word: 'approved.', probability: 0.93, start: 1.9, end: 2.5 },
        ]);
        // The words rebuild the cue's text exactly, which is what lets a consumer cut
        // the cue at a word without losing or inventing any of it.
        expect(first!.words!.map((w) => w.word).join(' ')).toBe(first!.text);
    });

    it('gives a cue no words rather than some of them', () => {
        const items = TRANSCRIBE_OUTPUT.results.items.map((item, index) =>
            index === 7 ? { ...item, start_time: undefined } : item,
        );
        const payload = { results: { ...TRANSCRIBE_OUTPUT.results, items } };
        const [first, second] = normalizeTranscribeOutput(payload).segments;
        expect(first!.words).toHaveLength(5);
        expect(second).not.toHaveProperty('words');
    });

    it('times the words of the cues it groups when audio_segments is absent', () => {
        const payload = { results: { transcripts: [{ transcript: '' }], items: TRANSCRIBE_OUTPUT.results.items } };
        const [, second] = normalizeTranscribeOutput(payload).segments;
        expect(second!.words!.map((w) => [w.word, w.start, w.end])).toEqual([
            ['Northwind', 2.8, 3.4],
            ['reports', 3.4, 3.9],
            ['growth.', 3.9, 4.4],
        ]);
    });
});

// ─── Submit ───────────────────────────────────────────────────────────

describe('startTranscriptionJob', () => {
    it('asks Transcribe for speaker labels when diarization is requested', async () => {
        transcribeMock.on(StartTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/a.mp4', language: 'en-US', diarize: true, maxSpeakers: 40 },
            { tenantId: 'default' },
        );
        const input = transcribeMock.commandCalls(StartTranscriptionJobCommand)[0]!.args[0].input;
        // Clamped to Transcribe's accepted range rather than failing the job.
        expect(input.Settings).toEqual({ ShowSpeakerLabels: true, MaxSpeakerLabels: 30 });
    });

    it('sends no Settings without diarization', async () => {
        transcribeMock.on(StartTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);
        await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/a.mp4', language: 'en-US' },
            { tenantId: 'default' },
        );
        const input = transcribeMock.commandCalls(StartTranscriptionJobCommand)[0]!.args[0].input;
        expect(input.Settings).toBeUndefined();
    });

    it('defaults the speaker bound to 10', () => {
        expect(speakerLabelSettings({ diarize: true })).toEqual({
            ShowSpeakerLabels: true,
            MaxSpeakerLabels: 10,
        });
        expect(speakerLabelSettings({ diarize: true, maxSpeakers: 1 })?.MaxSpeakerLabels).toBe(2);
    });

    it('submits with the explicit language and returns the job name as the id', async () => {
        transcribeMock.on(StartTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        const started = await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/proxy.mp3', language: 'en-US' },
            { tenantId: 'default', region: 'us-east-1' },
        );

        expect(started.status).toBe('processing');
        expect(parseTenantFromTranscriptionJobName(started.jobId)).toBe('default');

        const calls = transcribeMock.commandCalls(StartTranscriptionJobCommand);
        expect(calls).toHaveLength(1);
        const input = calls[0]!.args[0].input;
        expect(input.TranscriptionJobName).toBe(started.jobId);
        expect(input.Media).toEqual({ MediaFileUri: 's3://bucket/proxy.mp3' });
        expect(input.LanguageCode).toBe('en-US');
        // Automatic identification would emit a different detail-type that the
        // pipeline's completion rule does not match.
        expect(input.IdentifyLanguage).toBeUndefined();
        // No output bucket: Transcribe writes to a service-managed location and
        // hands back a presigned URI, so this service needs no write grant.
        expect(input.OutputBucketName).toBeUndefined();
    });

    it('rejects a missing language rather than letting Transcribe identify it', async () => {
        transcribeMock.on(StartTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        // The type requires `language`, but a body deserialised from JSON is not
        // type-checked, so the guard has to exist at runtime too. This used to fall
        // back to `IdentifyLanguage: true` — the job transcribed fine and emitted
        // `Language Identification State Change`, which the completion rule does not
        // match, so the execution parked until its deadline. Silent, and expensive.
        await expect(
            startTranscriptionJob(
                { audioS3Uri: 's3://bucket/a.mp3' } as never,
                { tenantId: 'default' },
            ),
        ).rejects.toThrow(/input\.language/);
        expect(transcribeMock.commandCalls(StartTranscriptionJobCommand)).toHaveLength(0);
    });

    it('never sends IdentifyLanguage, whatever the input', async () => {
        transcribeMock.on(StartTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/a.mp3', language: 'fr-FR' },
            { tenantId: 'default' },
        );

        const input = transcribeMock.commandCalls(StartTranscriptionJobCommand)[0]!.args[0].input;
        expect(input.IdentifyLanguage).toBeUndefined();
        expect(input.LanguageCode).toBe('fr-FR');
    });

    it('rejects translate:true with a reason naming the limitation', async () => {
        await expect(
            startTranscriptionJob(
                { audioS3Uri: 's3://bucket/a.mp3', language: 'en-US', translate: true },
                { tenantId: 'default' },
            ),
        ).rejects.toThrow(/cannot translate/i);
        expect(transcribeMock.commandCalls(StartTranscriptionJobCommand)).toHaveLength(0);
    });

    it('rejects a missing audioS3Uri, naming the field', async () => {
        await expect(
            startTranscriptionJob({ audioS3Uri: '', language: 'en-US' }, { tenantId: 'default' }),
        ).rejects.toThrow(/audioS3Uri/);
    });

    it('rejects a presigned https URL', async () => {
        await expect(
            startTranscriptionJob(
                {
                    audioS3Uri: 'https://bucket.s3.amazonaws.com/a.mp3?X-Amz-Signature=x',
                    language: 'en-US',
                },
                { tenantId: 'default' },
            ),
        ).rejects.toThrow(/s3:\/\/bucket\/key/);
    });

    it('rejects a media format batch transcription cannot read', async () => {
        await expect(
            startTranscriptionJob(
                { audioS3Uri: 's3://bucket/a.aiff', language: 'en-US' },
                { tenantId: 'default' },
            ),
        ).rejects.toThrow(/aiff/);
    });

    it.each(['mp3', 'm4a', 'mp4', 'wav', 'flac', 'ogg', 'webm', 'amr'])(
        'accepts .%s, which the platform can actually produce',
        async (ext) => {
            transcribeMock.on(StartTranscriptionJobCommand).resolves({});
            _setTranscribeClient(transcribeMock as unknown as TranscribeClient);
            await expect(
                startTranscriptionJob(
                    { audioS3Uri: `s3://bucket/a.${ext}`, language: 'en-US' },
                    { tenantId: 'default' },
                ),
            ).resolves.toMatchObject({ status: 'processing' });
        },
    );

    it('marks a throttled submission retryable', async () => {
        const throttle = Object.assign(new Error('Rate exceeded'), { name: 'ThrottlingException' });
        transcribeMock.on(StartTranscriptionJobCommand).rejects(throttle);
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        await expect(
            startTranscriptionJob(
                { audioS3Uri: 's3://bucket/a.mp3', language: 'en-US' },
                { tenantId: 'default' },
            ),
        ).rejects.toMatchObject({ retryable: true, statusCode: 503 });
    });
});

// ─── Submit idempotency ───────────────────────────────────────────────
//
// Every retry of the transcribe-submit node used to start an ADDITIONAL billable
// Transcribe job, because the job name was randomised per attempt rather than
// derived from the unit of work. The second job also produced a second completion
// event, arriving after the task token was already consumed.

describe('a retried submission does not start a second job', () => {
    const caller = {
        pipelineId: 'pl-1',
        executionId: 'exec-1',
        nodeId: 'transcribe-submit',
        instanceId: 'inst-1',
    };

    it('derives the same job name for the same execution, node instance and media', async () => {
        transcribeMock.on(StartTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        const first = await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/a.mp3', language: 'en-US' },
            { tenantId: 'default', caller },
        );
        const second = await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/a.mp3', language: 'en-US' },
            { tenantId: 'default', caller },
        );

        expect(second.jobId).toBe(first.jobId);
    });

    it('treats a duplicate-name rejection as the job already running', async () => {
        // This is the retry actually landing: the first attempt created the job, so
        // the second gets ConflictException. Returning the existing handle is the
        // desired semantics — the wait node parks on the job that is running.
        const conflict = Object.assign(new Error('The requested job name already exists'), {
            name: 'ConflictException',
        });
        transcribeMock.on(StartTranscriptionJobCommand).rejects(conflict);
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        const started = await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/a.mp3', language: 'en-US' },
            { tenantId: 'default', caller },
        );

        expect(started).toMatchObject({ status: 'processing' });
        expect(started.jobId).toBe(
            buildTranscriptionJobName('default', 'exec-1:inst-1:s3://bucket/a.mp3'),
        );
    });

    it('still fails a duplicate name that was NOT derived', async () => {
        // A random name that collides cannot be proved to be ours, so adopting it
        // would hand the caller a transcript of someone else's media.
        const conflict = Object.assign(new Error('The requested job name already exists'), {
            name: 'ConflictException',
        });
        transcribeMock.on(StartTranscriptionJobCommand).rejects(conflict);
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        await expect(
            startTranscriptionJob(
                { audioS3Uri: 's3://bucket/a.mp3', language: 'en-US' },
                { tenantId: 'default' },
            ),
        ).rejects.toMatchObject({ statusCode: 409 });
    });

    it('distinguishes different media in the same execution', async () => {
        transcribeMock.on(StartTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        const a = await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/a.mp3', language: 'en-US' },
            { tenantId: 'default', caller },
        );
        const b = await startTranscriptionJob(
            { audioS3Uri: 's3://bucket/b.mp3', language: 'en-US' },
            { tenantId: 'default', caller },
        );

        expect(b.jobId).not.toBe(a.jobId);
    });

    describe('transcriptionIdempotencySeed', () => {
        it('needs BOTH executionId and instanceId', () => {
            // A partial seed would be stable across submissions that are genuinely
            // different work, and collapsing those into one job is worse than the
            // duplicate: the second unit of work would adopt the first's transcript.
            expect(transcriptionIdempotencySeed(undefined, 's3://b/a.mp3')).toBeNull();
            expect(
                transcriptionIdempotencySeed({ executionId: 'exec-1' }, 's3://b/a.mp3'),
            ).toBeNull();
            expect(
                transcriptionIdempotencySeed({ instanceId: 'inst-1' }, 's3://b/a.mp3'),
            ).toBeNull();
            expect(
                transcriptionIdempotencySeed(
                    { executionId: 'exec-1', instanceId: 'inst-1' },
                    's3://b/a.mp3',
                ),
            ).toBe('exec-1:inst-1:s3://b/a.mp3');
        });

        it('ignores blank ids rather than seeding on whitespace', () => {
            expect(
                transcriptionIdempotencySeed(
                    { executionId: '  ', instanceId: 'inst-1' },
                    's3://b/a.mp3',
                ),
            ).toBeNull();
        });

        it('does not fold in pipelineId, so a redeploy is still the same work', () => {
            const before = transcriptionIdempotencySeed(
                { pipelineId: 'pl-1', executionId: 'exec-1', instanceId: 'inst-1' },
                's3://b/a.mp3',
            );
            const after = transcriptionIdempotencySeed(
                { pipelineId: 'pl-2', executionId: 'exec-1', instanceId: 'inst-1' },
                's3://b/a.mp3',
            );
            expect(after).toBe(before);
        });
    });
});

// ─── Read ─────────────────────────────────────────────────────────────

describe('getTranscriptionJobResult', () => {
    const jobId = 'mltx.ZGVmYXVsdA.0123456789abcdef0123456789abcdef';

    it('reads a completed job and normalizes its transcript', async () => {
        transcribeMock.on(GetTranscriptionJobCommand).resolves({
            TranscriptionJob: {
                TranscriptionJobName: jobId,
                TranscriptionJobStatus: 'COMPLETED',
                LanguageCode: 'en-US',
                Transcript: { TranscriptFileUri: 'https://transcribe-output/x.json' },
            },
        });
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);
        _setTranscriptFetchFn(jsonFetch(TRANSCRIBE_OUTPUT));

        const result = await getTranscriptionJobResult(jobId, { tenantId: 'default' });

        expect(result).not.toBeNull();
        expect(result!.status).toBe('completed');
        expect(result!.output!.segments).toHaveLength(2);
        expect(result!.audioSeconds).toBeCloseTo(4.4);
    });

    it('reports a failed job with its reason instead of an empty success', async () => {
        transcribeMock.on(GetTranscriptionJobCommand).resolves({
            TranscriptionJob: {
                TranscriptionJobName: jobId,
                TranscriptionJobStatus: 'FAILED',
                FailureReason: 'The media format is not valid.',
            },
        });
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        const result = await getTranscriptionJobResult(jobId, { tenantId: 'default' });
        expect(result).toMatchObject({
            status: 'failed',
            failureReason: 'The media format is not valid.',
        });
        expect(result!.output).toBeUndefined();
    });

    it('reports an in-progress job as processing with no output', async () => {
        transcribeMock.on(GetTranscriptionJobCommand).resolves({
            TranscriptionJob: { TranscriptionJobName: jobId, TranscriptionJobStatus: 'IN_PROGRESS' },
        });
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        const result = await getTranscriptionJobResult(jobId, { tenantId: 'default' });
        expect(result).toEqual({ jobId, status: 'processing' });
    });

    it('answers NOT FOUND for another tenant\u2019s job, and never calls AWS', async () => {
        // Not found rather than forbidden: a 403 would confirm the job exists.
        transcribeMock.on(GetTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        const result = await getTranscriptionJobResult(jobId, { tenantId: 'other-tenant' });
        expect(result).toBeNull();
        expect(transcribeMock.commandCalls(GetTranscriptionJobCommand)).toHaveLength(0);
    });

    it('answers NOT FOUND for a job name this platform did not create', async () => {
        transcribeMock.on(GetTranscriptionJobCommand).resolves({});
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        expect(await getTranscriptionJobResult('someone-elses-job', { tenantId: 'default' })).toBeNull();
        expect(transcribeMock.commandCalls(GetTranscriptionJobCommand)).toHaveLength(0);
    });

    it('surfaces a completed job with no transcript URI as an error, not an empty result', async () => {
        transcribeMock.on(GetTranscriptionJobCommand).resolves({
            TranscriptionJob: { TranscriptionJobName: jobId, TranscriptionJobStatus: 'COMPLETED' },
        });
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        await expect(getTranscriptionJobResult(jobId, { tenantId: 'default' })).rejects.toThrow(
            /no TranscriptFileUri/,
        );
    });

    it('treats a transport failure fetching the transcript as retryable', async () => {
        transcribeMock.on(GetTranscriptionJobCommand).resolves({
            TranscriptionJob: {
                TranscriptionJobName: jobId,
                TranscriptionJobStatus: 'COMPLETED',
                Transcript: { TranscriptFileUri: 'https://transcribe-output/x.json' },
            },
        });
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);
        _setTranscriptFetchFn(
            vi.fn(async () => {
                throw new Error('socket hang up');
            }) as unknown as typeof globalThis.fetch,
        );

        await expect(getTranscriptionJobResult(jobId, { tenantId: 'default' })).rejects.toMatchObject({
            retryable: true,
        });
    });

    it('returns null when AWS does not know the job', async () => {
        const notFound = Object.assign(new Error('not found'), { name: 'NotFoundException' });
        transcribeMock.on(GetTranscriptionJobCommand).rejects(notFound);
        _setTranscribeClient(transcribeMock as unknown as TranscribeClient);

        expect(await getTranscriptionJobResult(jobId, { tenantId: 'default' })).toBeNull();
    });
});


/**
 * The client cache is keyed by region.
 *
 * A single cached instance returned whatever region it was first constructed with,
 * and Lambda reuses the module across invocations — so in a warm container the first
 * region seen won and every later call silently used it. That is invisible until a
 * job is submitted to one region and read from another, which answers NotFound for a
 * job that is running.
 *
 * These assert on the REAL client factory, so `_setTranscribeClient` (which short-
 * circuits it) is deliberately not used here.
 */
describe('the Transcribe client is cached per region, not once', () => {
    afterEach(() => {
        _resetTranscribeSeams();
        vi.unstubAllEnvs();
    });

    it('hands back the same instance for a repeated region', () => {
        _resetTranscribeSeams();
        const a = _clientForTest('eu-west-1');
        const b = _clientForTest('eu-west-1');
        expect(a).toBe(b);
    });

    it('does not hand back the first region for a different one', async () => {
        _resetTranscribeSeams();
        const first = _clientForTest('us-east-1');
        const second = _clientForTest('eu-west-1');
        expect(second).not.toBe(first);
        await expect(second.config.region()).resolves.toBe('eu-west-1');
        await expect(first.config.region()).resolves.toBe('us-east-1');
    });

    it('falls back to AWS_REGION when no region is given', async () => {
        _resetTranscribeSeams();
        vi.stubEnv('AWS_REGION', 'ap-southeast-2');
        const c = _clientForTest(undefined);
        await expect(c.config.region()).resolves.toBe('ap-southeast-2');
    });
});

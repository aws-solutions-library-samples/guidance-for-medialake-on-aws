/**
 * Tests for job deadlines and the stale-job sweeper's decision to close.
 *
 * The deadline is the sweeper's only input, so getting it wrong is dangerous in both
 * directions: too short kills work that is still running and still billing, too long
 * leaves a dead job open with nothing waiting on it ever being told.
 *
 */

import { afterEach, describe, it, expect, vi } from 'vitest';
import {
    AUDIO_MAX_POLL_ATTEMPTS,
    AUDIO_REQUEUE_DELAY_SECONDS,
    AUDIOSHAKE_ASYNC_TYPES,
    AUDIOSHAKE_MAX_POLL_ATTEMPTS,
    AUDIOSHAKE_REQUEUE_DELAY_SECONDS,
    deadlineMsFor,
    pickupDeadlineAt,
    queueAllowanceMs,
    VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS,
    VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS,
    heartbeatDeadlineMs,
    EMBED_MAX_POLL_ATTEMPTS,
    EMBED_REQUEUE_DELAY_SECONDS,
    WORKER_MAX_RUNTIME_MS,
} from '../../domain/job-deadlines.js';
import { isPastDeadline } from '../../workers/async-job-sweeper/index.js';
import type { JobRecord } from '../../infra/invocation-repository.js';

function job(overrides: Partial<JobRecord> = {}): JobRecord {
    return {
        tenantId: 't-1',
        jobId: 'j-1',
        userId: 'u-1',
        logicalModelId: 'm',
        aliasId: null,
        routeIndex: null,
        provider: 'bedrock',
        providerModelId: 'pm',
        invocationType: 'chat',
        status: 'processing',
        requestPayload: {},
        result: null,
        mediaOutputs: null,
        timing: { queuedAt: '', startedAt: null, completedAt: null },
        cost: null,
        ...overrides,
    } as JobRecord;
}

describe('deadlineMsFor', () => {
    it('derives the video_analysis bound from its own poll loop', () => {
        const loopMs = VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS * VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS * 1000;
        expect(deadlineMsFor('video_analysis')).toBeGreaterThan(loopMs);
        expect(deadlineMsFor('video_analysis')).toBeGreaterThan(WORKER_MAX_RUNTIME_MS);
    });

    it('gives a Bedrock video analysis the worker ceiling, not the TwelveLabs poll budget', () => {
        // One call inside the worker: a lost worker must be noticed in minutes, not
        // after the hour and a half a TwelveLabs task may legitimately run.
        const loopMs = VIDEO_ANALYSIS_MAX_POLL_ATTEMPTS * VIDEO_ANALYSIS_REQUEUE_DELAY_SECONDS * 1000;
        expect(deadlineMsFor('video_analysis', 'bedrock')).toBeGreaterThan(WORKER_MAX_RUNTIME_MS);
        expect(deadlineMsFor('video_analysis', 'bedrock')).toBeLessThan(loopMs);
        expect(deadlineMsFor('video_analysis', 'twelvelabs')).toBe(deadlineMsFor('video_analysis'));
    });

    it('gives a single-invocation job the worker ceiling plus slack', () => {
        for (const type of ['chat', 'image_generation', 'batch', 'video_analysis'] as const) {
            expect(deadlineMsFor(type)).toBeGreaterThan(WORKER_MAX_RUNTIME_MS);
        }
    });

    it('gives embedding room for its whole re-drive loop', () => {
        // This is the bug being fixed. A flat 15-minute ceiling applied the worker's
        // Lambda limit to a job type that re-drives itself for far longer, so a
        // healthy Marengo video embed read as failed while still running and billing.
        const loopMs = EMBED_MAX_POLL_ATTEMPTS * EMBED_REQUEUE_DELAY_SECONDS * 1000;
        expect(deadlineMsFor('embedding')).toBeGreaterThan(loopMs);
        expect(deadlineMsFor('embedding')).toBeGreaterThan(WORKER_MAX_RUNTIME_MS * 5);
    });

    it('derives the embedding deadline from the loop that bounds it', () => {
        // Derived rather than chosen: if someone raises MAX_POLL_ATTEMPTS the deadline
        // moves with it, instead of silently becoming too short again.
        const loopMs = EMBED_MAX_POLL_ATTEMPTS * EMBED_REQUEUE_DELAY_SECONDS * 1000;
        const slack = deadlineMsFor('embedding') - loopMs;
        expect(slack).toBeGreaterThan(0);
        expect(slack).toBeLessThan(loopMs);
    });

    it('derives an AudioShake separation deadline from the AudioShake poll loop', () => {
        // The SageMaker loop serves the same type; an AudioShake task is bounded by its
        // own 20-second loop instead. The slack is the one every derived deadline gets,
        // read off a single-invocation type so this does not restate its value.
        const slack = deadlineMsFor('chat') - WORKER_MAX_RUNTIME_MS;
        const loopMs = AUDIOSHAKE_MAX_POLL_ATTEMPTS * AUDIOSHAKE_REQUEUE_DELAY_SECONDS * 1000;
        expect(AUDIOSHAKE_REQUEUE_DELAY_SECONDS).toBe(20);
        expect(AUDIOSHAKE_MAX_POLL_ATTEMPTS).toBe(400);
        expect(deadlineMsFor('audio_separation', 'audioshake')).toBe(loopMs + slack);
        expect(deadlineMsFor('audio_separation', 'audioshake')).not.toBe(
            deadlineMsFor('audio_separation'),
        );
    });

    it('keeps the SageMaker bound for separation on any other provider, or none', () => {
        const sagemaker =
            AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000 +
            (deadlineMsFor('chat') - WORKER_MAX_RUNTIME_MS);
        expect(deadlineMsFor('audio_separation')).toBe(sagemaker);
        expect(deadlineMsFor('audio_separation', 'internal')).toBe(sagemaker);
    });

    it('gives AudioShake its bound only for the types an AudioShake task serves', () => {
        // Structure analysis has no AudioShake branch; it stays on the SageMaker bound,
        // and a type outside both sets stays on the worker ceiling.
        expect([...AUDIOSHAKE_ASYNC_TYPES]).toEqual([
            'audio_separation',
            'audio_diarization',
            'music_detection',
            'music_identification',
            'audio_transcription',
            'audio_alignment',
        ]);
        expect(deadlineMsFor('audio_structure', 'audioshake')).toBe(
            deadlineMsFor('audio_structure'),
        );
        expect(deadlineMsFor('chat', 'audioshake')).toBe(deadlineMsFor('chat'));
    });

    it.each(['audio_transcription', 'audio_alignment'] as const)(
        'gives an AudioShake %s the AudioShake bound and leaves the in-account one on its own',
        (type) => {
            // Checked by provider first: Amazon Transcribe keeps its poll-loop bound and
            // the in-account aligner, one synchronous call, keeps the worker ceiling.
            const slack = deadlineMsFor('chat') - WORKER_MAX_RUNTIME_MS;
            const loopMs = AUDIOSHAKE_MAX_POLL_ATTEMPTS * AUDIOSHAKE_REQUEUE_DELAY_SECONDS * 1000;
            expect(deadlineMsFor(type, 'audioshake')).toBe(loopMs + slack);
            expect(deadlineMsFor(type, 'aws-transcribe')).toBe(deadlineMsFor(type));
            expect(deadlineMsFor(type)).not.toBe(loopMs + slack);
        },
    );

    it('gives an internal (SageMaker) audio_transcription the AUDIO bound, not the Transcribe one', () => {
        // MOSS is served by a SageMaker async endpoint, so a self-hosted transcription
        // takes the two-hour AUDIO poll bound rather than the 30-minute Amazon Transcribe
        // one: a 90-minute window plus a scale-to-zero cold start would be declared dead
        // by the shorter budget while it was still running.
        const slack = deadlineMsFor('chat') - WORKER_MAX_RUNTIME_MS;
        const audioLoopMs = AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS * 1000;
        expect(deadlineMsFor('audio_transcription', 'internal')).toBe(audioLoopMs + slack);
        // and that is NOT the Amazon Transcribe default this type falls back to
        expect(deadlineMsFor('audio_transcription', 'internal')).not.toBe(
            deadlineMsFor('audio_transcription'),
        );
    });

    it('leaves an internal audio_alignment on the worker ceiling (one synchronous call)', () => {
        // The in-account aligner is one Lambda call, not a SageMaker endpoint, so it
        // keeps the worker bound — unlike transcription above.
        expect(deadlineMsFor('audio_alignment', 'internal')).toBe(deadlineMsFor('audio_alignment'));
    });

    it.each(['audio_diarization', 'music_detection', 'music_identification'] as const)(
        'derives an AudioShake %s deadline from the AudioShake poll loop',
        (type) => {
            const slack = deadlineMsFor('chat') - WORKER_MAX_RUNTIME_MS;
            const loopMs = AUDIOSHAKE_MAX_POLL_ATTEMPTS * AUDIOSHAKE_REQUEUE_DELAY_SECONDS * 1000;
            expect(deadlineMsFor(type, 'audioshake')).toBe(loopMs + slack);
        },
    );

    it.each(['audio_diarization', 'music_detection', 'music_identification'] as const)(
        'leaves %s on the worker ceiling for any other provider, whose processor refuses it at once',
        (type) => {
            // No in-account model serves these, so there is no long-running work to protect.
            expect(deadlineMsFor(type)).toBe(deadlineMsFor('chat'));
            expect(deadlineMsFor(type, 'internal')).toBe(deadlineMsFor('chat'));
        },
    );
});

describe('heartbeatDeadlineMs', () => {
    it('outlives one full poll cycle: the Lambda budget, the re-drive delay and slack', () => {
        // The embedding loop holds each pickup for the worker's whole budget before
        // re-driving, so the next pickup can be ~16 minutes away. A heartbeat that
        // did not cover that would let the sweeper close a job between pickups.
        const ms = heartbeatDeadlineMs(EMBED_REQUEUE_DELAY_SECONDS);
        expect(ms).toBeGreaterThan(WORKER_MAX_RUNTIME_MS + EMBED_REQUEUE_DELAY_SECONDS * 1000);
    });

    it('scales with the re-drive delay', () => {
        expect(heartbeatDeadlineMs(600) - heartbeatDeadlineMs(60)).toBe(540 * 1000);
    });

    it('covers an AudioShake pickup from its own delay, with no provider argument', () => {
        // The runner passes only the delay the processor returned, so the 20-second poll
        // and a zero-delay stem-copy step each get a deadline past their next pickup.
        expect(heartbeatDeadlineMs(AUDIOSHAKE_REQUEUE_DELAY_SECONDS)).toBeGreaterThan(
            WORKER_MAX_RUNTIME_MS + AUDIOSHAKE_REQUEUE_DELAY_SECONDS * 1000,
        );
        expect(heartbeatDeadlineMs(0)).toBeGreaterThan(WORKER_MAX_RUNTIME_MS);
    });

    it('is not the whole-loop deadline — the pickup ceiling bounds total runtime', () => {
        // Observed in a dev environment: submission-time deadline of 105 minutes, but three
        // pickups had taken 45 minutes, so an hour-long Marengo embed was closed as
        // "worker lost" while running. The heartbeat only has to cover the NEXT cycle.
        expect(heartbeatDeadlineMs(EMBED_REQUEUE_DELAY_SECONDS)).toBeLessThan(
            deadlineMsFor('embedding'),
        );
    });
});

describe('isPastDeadline', () => {
    const now = Date.parse('2026-01-01T12:00:00Z');

    it('closes a job whose deadline has passed', () => {
        expect(isPastDeadline(job({ deadlineAt: '2026-01-01T11:00:00Z' }), now)).toBe(true);
    });

    it('leaves a job inside its deadline alone', () => {
        expect(isPastDeadline(job({ deadlineAt: '2026-01-01T12:30:00Z' }), now)).toBe(false);
    });

    it('leaves a long-running embedding job alone at 20 minutes', () => {
        // The case a flat ceiling got wrong. Its provider work is running and being
        // billed; closing it would fail the pipeline and discard paid work.
        const queued = now - 20 * 60 * 1000;
        const deadlineAt = new Date(queued + deadlineMsFor('embedding')).toISOString();
        expect(
            isPastDeadline(job({ invocationType: 'embedding', deadlineAt }), now),
        ).toBe(false);
    });

    it('does close an embedding job past its own generous deadline', () => {
        // Bounded, not unbounded: MAX_POLL_ATTEMPTS ends the loop, so a job past even
        // that has genuinely lost its worker.
        const queued = now - 3 * 60 * 60 * 1000;
        const deadlineAt = new Date(queued + deadlineMsFor('embedding')).toISOString();
        expect(isPastDeadline(job({ invocationType: 'embedding', deadlineAt }), now)).toBe(true);
    });

    it('leaves a job with an unparseable deadline alone', () => {
        expect(isPastDeadline(job({ deadlineAt: 'not-a-date' }), now)).toBe(false);
    });
});

describe('queueAllowanceMs', () => {
    afterEach(() => {
        vi.unstubAllEnvs();
    });

    it('defaults to six hours', () => {
        vi.stubEnv('ASYNC_JOB_MAX_QUEUE_WAIT_MS', undefined);
        expect(queueAllowanceMs()).toBe(6 * 60 * 60 * 1000);
    });

    it('takes a positive integer override from the environment', () => {
        vi.stubEnv('ASYNC_JOB_MAX_QUEUE_WAIT_MS', '90000');
        expect(queueAllowanceMs()).toBe(90_000);
    });

    it('ignores an override that is not a positive integer', () => {
        for (const bad of ['0', '-5', 'abc', '1.5', '']) {
            vi.stubEnv('ASYNC_JOB_MAX_QUEUE_WAIT_MS', bad);
            expect(queueAllowanceMs()).toBe(6 * 60 * 60 * 1000);
        }
    });
});

describe('pickupDeadlineAt', () => {
    it('gives a chat job queued 32 minutes its full run bound from pickup', () => {
        // The observed case: queued 19:52:27, picked up 20:24:27. Against the old
        // submission-time bound it was already past its 20-minute deadline.
        const queued = Date.parse('2026-01-01T19:52:27Z');
        const picked = Date.parse('2026-01-01T20:24:27Z');
        const submissionRunBound = new Date(queued + deadlineMsFor('chat')).toISOString();

        const deadline = pickupDeadlineAt(submissionRunBound, 'chat', 'bedrock', picked);

        expect(deadlineMsFor('chat', 'bedrock')).toBe(20 * 60 * 1000);
        expect(deadline).toBe(new Date(picked + 20 * 60 * 1000).toISOString());
        expect(isPastDeadline(job({ deadlineAt: deadline }), picked + 60_000)).toBe(false);
    });

    it('never moves the deadline earlier', () => {
        const now = Date.parse('2026-01-01T12:00:00Z');
        const later = '2026-01-01T18:00:00.000Z';
        expect(pickupDeadlineAt(later, 'chat', 'bedrock', now)).toBe(later);
    });

    it('a later pickup extends the deadline from that pickup', () => {
        const first = Date.parse('2026-01-01T12:00:00Z');
        const d1 = pickupDeadlineAt(undefined, 'chat', 'bedrock', first);
        const d2 = pickupDeadlineAt(d1, 'chat', 'bedrock', first + 10 * 60 * 1000);
        expect(Date.parse(d2)).toBe(first + 10 * 60 * 1000 + deadlineMsFor('chat', 'bedrock'));
        expect(Date.parse(d2)).toBeGreaterThan(Date.parse(d1));
    });

    it('ignores an unparseable stored deadline', () => {
        const now = Date.parse('2026-01-01T12:00:00Z');
        expect(pickupDeadlineAt('not-a-date', 'embedding', undefined, now)).toBe(
            new Date(now + deadlineMsFor('embedding')).toISOString(),
        );
    });
});

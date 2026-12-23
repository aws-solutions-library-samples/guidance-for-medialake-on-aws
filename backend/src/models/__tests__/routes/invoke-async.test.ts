/**
 * Tests for `POST /models/invoke?async=true`.
 *
 * Kept separate from `invoke.test.ts`, which is the untouched parity gate for the
 * synchronous behaviour this refactor had to preserve.
 *
 * The point of the async path: API Gateway kills a connection at 29 seconds, so a
 * model that is synchronous but slower than that cannot be served inline at all.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

const mockEnqueueJob = vi.fn();
const mockExecuteInvocation = vi.fn();

vi.mock('../../application/enqueue-job.js', () => ({
    enqueueJob: (...args: unknown[]) => mockEnqueueJob(...args),
    JobEnqueueFailedError: class JobEnqueueFailedError extends Error {
        code = 'JOB_ENQUEUE_FAILED';
        statusCode = 503;
        constructor() {
            super('Could not queue the job. Retry the request.');
            this.name = 'JobEnqueueFailedError';
        }
    },
}));

vi.mock('../../application/execute-invocation.js', () => ({
    executeInvocation: (...args: unknown[]) => mockExecuteInvocation(...args),
    describeModelReference: () => ({ refLabel: 'my-model', reqAliasId: null }),
}));

vi.mock('../../application/invocation-events.js', () => ({
    publishInvocationFailed: vi.fn().mockResolvedValue(undefined),
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const { invoke, resolveAsyncFlag } = await import('../../api/routes/invoke.js');

const ctx: RequestContext = {
    tenantId: 't-1',
    userId: 'u-1',
    correlationId: 'c-1',
} as RequestContext;

function makeEvent(
    body?: unknown,
    query?: Record<string, string> | null,
    headers: Record<string, string> = {},
): APIGatewayProxyEvent {
    return {
        httpMethod: 'POST',
        path: '/v1/models/invoke',
        body: body ? JSON.stringify(body) : null,
        headers,
        multiValueHeaders: {},
        isBase64Encoded: false,
        pathParameters: null,
        queryStringParameters: query ?? null,
        multiValueQueryStringParameters: null,
        stageVariables: null,
        requestContext: {} as APIGatewayProxyEvent['requestContext'],
        resource: '',
    };
}

function validBody(overrides: Record<string, unknown> = {}) {
    return {
        model: 'my-model',
        mode: 'chat',
        input: { messages: [{ role: 'user', content: 'Hello' }] },
        metadata: {},
        ...overrides,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockEnqueueJob.mockResolvedValue({
        jobId: 'job-abc',
        status: 'queued',
        statusUrl: '/v1/models/jobs/job-abc',
        estimatedCompletionSeconds: 60,
        deduplicated: false,
    });
    mockExecuteInvocation.mockResolvedValue({
        invocationId: 'inv-1',
        invocationType: 'chat',
        response: { output: { messages: [] } },
        usage: { inputTokens: 1, outputTokens: 1 },
        cost: { totalCost: 0, currency: 'USD' },
        latencyMs: 5,
        resolvedModel: { modelId: 'm', providerId: 'p', providerModelId: 'pm', region: 'r' },
        aliasId: null,
        routeIndex: null,
    });
});

// ── The async path ────────────────────────────────────────────────────

describe('POST /models/invoke?async=true', () => {
    it('returns 202 with a job id and status URL', async () => {
        const result = await invoke(makeEvent(validBody(), { async: 'true' }), ctx, {});

        expect(result.statusCode).toBe(202);
        const body = JSON.parse(result.body);
        expect(body.data.jobId).toBe('job-abc');
        expect(body.data.status).toBe('queued');
        expect(body.data.statusUrl).toBe('/v1/models/jobs/job-abc');
    });

    it('does not invoke the model inline', async () => {
        await invoke(makeEvent(validBody(), { async: 'true' }), ctx, {});
        expect(mockExecuteInvocation).not.toHaveBeenCalled();
    });

    it('accepts the flag in the body, as /embed has always done', async () => {
        const result = await invoke(makeEvent(validBody({ async: true })), ctx, {});
        expect(result.statusCode).toBe(202);
    });

    it('stores the validated request and caller attribution for the worker', async () => {
        await invoke(
            makeEvent(validBody(), { async: 'true' }, { 'X-Source-Service': 'pipeline-node' }),
            ctx,
            {},
        );

        const args = mockEnqueueJob.mock.calls[0][0];
        expect(args.requestPayload.request.model).toBe('my-model');
        // Attribution comes off HTTP headers, which the worker will never see, so
        // it has to be captured here or per-caller spend becomes unattributable.
        expect(args.requestPayload.caller.sourceService).toBe('pipeline-node');
    });

    it('passes an explicit idempotency key through', async () => {
        await invoke(
            makeEvent(validBody(), { async: 'true' }, { 'Idempotency-Key': 'exec-1:node-1:0' }),
            ctx,
            {},
        );

        expect(mockEnqueueJob.mock.calls[0][0].idempotencyKey).toBe('exec-1:node-1:0');
    });

    it('derives a key when the caller sends none', async () => {
        // A caller that cannot send the header still must not pay twice for a
        // retry of a fifteen-minute invocation.
        await invoke(makeEvent(validBody(), { async: 'true' }), ctx, {});

        expect(mockEnqueueJob.mock.calls[0][0].idempotencyKey).toMatch(/^[0-9a-f]{64}$/);
    });

    it('pins the prompt by passing it to the enqueue path', async () => {
        await invoke(
            makeEvent(
                validBody({
                    input: {},
                    prompt: {
                        type: 'prompt_service',
                        promptRef: { promptId: 'p-1', label: 'live' },
                        variables: {},
                    },
                }),
                { async: 'true' },
            ),
            ctx,
            {},
        );

        expect(mockEnqueueJob.mock.calls[0][0].prompt).toMatchObject({
            promptRef: { promptId: 'p-1', label: 'live' },
        });
    });
});

// ── The synchronous path is unchanged ─────────────────────────────────

describe('the default remains synchronous', () => {
    it('runs inline when the flag is absent', async () => {
        const result = await invoke(makeEvent(validBody()), ctx, {});

        expect(result.statusCode).toBe(200);
        expect(mockExecuteInvocation).toHaveBeenCalledOnce();
        expect(mockEnqueueJob).not.toHaveBeenCalled();
    });

    it('runs inline for async=false', async () => {
        const result = await invoke(makeEvent(validBody(), { async: 'false' }), ctx, {});
        expect(result.statusCode).toBe(200);
        expect(mockEnqueueJob).not.toHaveBeenCalled();
    });

    it('marks the inline call as sync mode', async () => {
        await invoke(makeEvent(validBody()), ctx, {});
        expect(mockExecuteInvocation.mock.calls[0][0].mode).toBe('sync');
    });
});

// ── Conflicts and bad input ───────────────────────────────────────────

describe('flag validation', () => {
    it('rejects streaming combined with async', async () => {
        // There is no connection left to stream into after the 202.
        const result = await invoke(
            makeEvent(validBody({ stream: true }), { async: 'true' }),
            ctx,
            {},
        );

        expect(result.statusCode).toBe(422);
        expect(JSON.parse(result.body).error.message).toMatch(/stream/);
        expect(mockEnqueueJob).not.toHaveBeenCalled();
    });

    it('rejects a query/body disagreement instead of picking a winner', async () => {
        // One of the two choices silently costs fifteen minutes of wall clock, so
        // resolving by precedence would hide a caller bug behind whichever
        // behaviour happened to win.
        const result = await invoke(
            makeEvent(validBody({ async: false }), { async: 'true' }),
            ctx,
            {},
        );

        expect(result.statusCode).toBe(422);
        expect(JSON.parse(result.body).error.message).toMatch(/Conflicting/);
    });

    it('rejects a non-boolean query value', async () => {
        const result = await invoke(makeEvent(validBody(), { async: 'yes' }), ctx, {});
        expect(result.statusCode).toBe(422);
    });

    it('does not let the transport flag reach the invocation schema', async () => {
        // `async` selects the transport, not the invocation, and the schemas are
        // strict — leaving it on the body would be rejected as an unknown key.
        const result = await invoke(makeEvent(validBody({ async: true })), ctx, {});
        expect(result.statusCode).toBe(202);
    });

    it('still validates the body on the async path', async () => {
        const result = await invoke(makeEvent({ model: {} }, { async: 'true' }), ctx, {});
        expect(result.statusCode).toBe(422);
        expect(mockEnqueueJob).not.toHaveBeenCalled();
    });
});

// ── The flag resolver itself ──────────────────────────────────────────

describe('resolveAsyncFlag', () => {
    it('defaults to synchronous', () => {
        expect(resolveAsyncFlag(null, {})).toEqual({ async: false });
    });

    it('accepts agreement between query and body', () => {
        expect(resolveAsyncFlag({ async: 'true' }, { async: true })).toEqual({ async: true });
        expect(resolveAsyncFlag({ async: 'false' }, { async: false })).toEqual({ async: false });
    });

    it('names the conflict it found', () => {
        const result = resolveAsyncFlag({ async: 'true' }, { async: false });
        expect(result).toHaveProperty('error');
        expect((result as { error: string }).error).toContain('Conflicting');
    });

    it('rejects a non-boolean body value', () => {
        expect(resolveAsyncFlag(null, { async: 'true' })).toHaveProperty('error');
    });
});

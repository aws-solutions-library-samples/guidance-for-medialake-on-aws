/**
 * Integration tests for POST /models/rerank with a mocked provider.
 *
 * The two properties that give this route its point:
 *
 *  1. it refuses a model that does not DECLARE `rerank`. The capability cannot be inferred —
 *     a cross-encoder is text-in/text-out and shaped exactly like a chat model — so an alias
 *     can point at anything, and a chat model answers a rerank body with prose. No scores, no
 *     error, and a caller that trusted the resolution reports reranking as applied while
 *     nothing was reordered.
 *  2. it returns SCORES CARRYING THEIR INDEX, never a reordered list. Cohere's API returns
 *     results sorted by score, so an index-free response read positionally assigns the top
 *     score to whichever document was sent first.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

// ── Mocks ─────────────────────────────────────────────────────────────

const mockResolveTarget = vi.fn();
const mockValidateModelPolicy = vi.fn();
const mockCalculateCost = vi.fn();
const mockGetModelPolicy = vi.fn();
const mockWriteInvocationRecord = vi.fn();
const mockPublishEvent = vi.fn();
const mockNativeRerankAll = vi.fn();

vi.mock('../../domain/catalog-resolver.js', () => ({
    resolveModelReference: (...args: unknown[]) => mockResolveTarget(...args),
    coerceModelReference: (m: unknown) => m,
    modelReferenceLabel: (r: unknown) =>
        typeof r === 'string'
            ? r
            : ((r as Record<string, string>)?.aliasId ?? 'model'),
    NotFoundError: class NotFoundError extends Error {
        code = 'NOT_FOUND';
        constructor(id: string) {
            super(`Model or router '${id}' not found`);
            this.name = 'NotFoundError';
        }
    },
    AllRoutesFailedError: class AllRoutesFailedError extends Error {
        code = 'ALL_ROUTES_FAILED';
        constructor(routerId: string) {
            super(`All routes failed for router '${routerId}'`);
            this.name = 'AllRoutesFailedError';
        }
    },
}));

vi.mock('../../domain/policy-checker.js', () => ({
    validateModelPolicy: (...args: unknown[]) => mockValidateModelPolicy(...args),
    ForbiddenError: class ForbiddenError extends Error {
        code = 'MODEL_NOT_ALLOWED';
        constructor(code = 'MODEL_NOT_ALLOWED') {
            super(code);
            this.name = 'ForbiddenError';
        }
    },
}));

vi.mock('../../domain/cost-calculator.js', () => ({
    calculateCost: (...args: unknown[]) => mockCalculateCost(...args),
}));

vi.mock('../../infra/bedrock-native.js', () => ({
    nativeRerankAll: (...args: unknown[]) => mockNativeRerankAll(...args),
}));

vi.mock('../../infra/catalog-repository.js', () => ({
    getModelPolicy: (...args: unknown[]) => mockGetModelPolicy(...args),
}));

vi.mock('../../infra/invocation-repository.js', () => ({
    writeInvocationRecord: (...args: unknown[]) => mockWriteInvocationRecord(...args),
}));

vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...args: unknown[]) => mockPublishEvent(...args),
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

// ── Imports (after mocks) ─────────────────────────────────────────────

const { rerank } = await import('../../api/routes/rerank.js');
const { NotFoundError, AllRoutesFailedError } = await import('../../domain/catalog-resolver.js');
const { ForbiddenError } = await import('../../domain/policy-checker.js');

// ── Helpers ───────────────────────────────────────────────────────────

const ctx: RequestContext = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'test-corr-id',
} as RequestContext;

function makeEvent(body?: unknown): APIGatewayProxyEvent {
    return {
        httpMethod: 'POST',
        path: '/v1/models/rerank',
        headers: {},
        body: body === undefined ? null : JSON.stringify(body),
    } as unknown as APIGatewayProxyEvent;
}

function request(over: Record<string, unknown> = {}) {
    return {
        model: { aliasId: 'rerank-default' },
        query: 'dividend policy',
        documents: ['first document', 'second document', 'third document'],
        ...over,
    };
}

function model(over: Record<string, unknown> = {}) {
    return {
        modelId: 'cohere.rerank-v3-5:0',
        providerId: 'bedrock',
        providerModelId: 'cohere.rerank-v3-5:0',
        region: 'us-east-1',
        status: 'active',
        capabilities: ['rerank'],
        source: { kind: 'alias', aliasId: 'rerank-default', routeIndex: 0 },
        ...over,
    };
}

async function call(body: unknown = request()) {
    const response = await rerank(makeEvent(body), ctx, {});
    return { response, body: JSON.parse(response.body as string) };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockResolveTarget.mockResolvedValue(model());
    mockGetModelPolicy.mockResolvedValue(null);
    mockValidateModelPolicy.mockReturnValue(undefined);
    mockCalculateCost.mockReturnValue({
        totalCost: 0.002,
        currency: 'USD',
        appliedRates: {},
        unpricedUnits: [],
        reason: null,
    });
    mockNativeRerankAll.mockResolvedValue([
        { index: 2, relevanceScore: 0.9 },
        { index: 0, relevanceScore: 0.4 },
        { index: 1, relevanceScore: 0.1 },
    ]);
    mockWriteInvocationRecord.mockResolvedValue(undefined);
    mockPublishEvent.mockResolvedValue(undefined);
});

// ── Tests ─────────────────────────────────────────────────────────────

describe('POST /models/rerank', () => {
    describe('the capability is asserted, not assumed', () => {
        it('refuses a model that does not declare rerank', async () => {
            mockResolveTarget.mockResolvedValue(model({ capabilities: ['chat'] }));

            const { response, body } = await call();

            expect(response.statusCode).toBe(422);
            expect(body.error.code).toBe('CAPABILITY_NOT_DECLARED');
        });

        it('does not call the provider when the capability is missing', async () => {
            // Before any provider call, so a mispointed alias costs nothing.
            mockResolveTarget.mockResolvedValue(model({ capabilities: ['chat'] }));

            await call();

            expect(mockNativeRerankAll).not.toHaveBeenCalled();
        });

        it('explains that the capability cannot be inferred', async () => {
            // The message has to say WHY the model resolving is not enough, or an operator
            // reads a 422 about a model that plainly exists and concludes the route is broken.
            mockResolveTarget.mockResolvedValue(model({ capabilities: ['chat'] }));

            const { body } = await call();

            expect(body.error.message).toMatch(/declare/i);
            expect(body.error.message).toMatch(/prose/i);
        });

        it('accepts a model declaring rerank alongside other capabilities', async () => {
            mockResolveTarget.mockResolvedValue(model({ capabilities: ['chat', 'rerank'] }));
            const { response } = await call();
            expect(response.statusCode).toBe(200);
        });
    });

    describe('it returns scores, not an ordering', () => {
        it('returns every score with the index of the document it belongs to', async () => {
            const { response, body } = await call();

            expect(response.statusCode).toBe(200);
            expect(body.data.results).toEqual([
                { index: 2, relevanceScore: 0.9 },
                { index: 0, relevanceScore: 0.4 },
                { index: 1, relevanceScore: 0.1 },
            ]);
        });

        it('does not reorder the caller documents', async () => {
            // The caller owns the ordering, because it holds rows this service never sees: an
            // unscored row, a diversity cap, a page boundary. A sorted list would make every
            // caller reconstruct which of ITS rows each entry was.
            const { body } = await call();
            expect(body.data).not.toHaveProperty('documents');
            expect(body.data).not.toHaveProperty('rankedDocuments');
        });

        it('passes the query and documents through unchanged', async () => {
            await call();
            expect(mockNativeRerankAll).toHaveBeenCalledWith(
                expect.objectContaining({ providerModelId: 'cohere.rerank-v3-5:0' }),
                'dividend policy',
                ['first document', 'second document', 'third document'],
            );
        });

        it('reports how many documents were sent and how many came back scored', async () => {
            // The difference is invisible otherwise, and a caller reordering on a partial
            // response would leave the remainder where it was while believing every row was
            // judged.
            mockNativeRerankAll.mockResolvedValue([{ index: 0, relevanceScore: 0.5 }]);

            const { body } = await call();

            expect(body.data.diagnostics.documentsSent).toBe(3);
            expect(body.data.diagnostics.documentsScored).toBe(1);
        });
    });

    describe('cost is recorded per query, not per token', () => {
        it('records one request', async () => {
            // Cohere Rerank on Bedrock is published per 1,000 QUERIES and consumes no tokens,
            // so a token-shaped usage record prices every rerank at exactly zero.
            await call();
            expect(mockCalculateCost).toHaveBeenCalledWith(expect.anything(), { requests: 1 });
        });

        it('records one request however many documents it carried', async () => {
            await call(request({ documents: ['a', 'b', 'c', 'd', 'e'] }));
            expect(mockCalculateCost).toHaveBeenCalledWith(expect.anything(), { requests: 1 });
        });

        it('writes the invocation under its own type', async () => {
            // Not `chat`: usage and cost do not resemble a chat call at all.
            await call();
            expect(mockWriteInvocationRecord).toHaveBeenCalledWith(
                expect.objectContaining({ invocationType: 'rerank' }),
            );
        });

        it('publishes ModelInvoked with the rerank type', async () => {
            await call();
            expect(mockPublishEvent).toHaveBeenCalledWith(
                expect.objectContaining({ detailType: 'ModelInvoked', invocationType: 'rerank' }),
            );
        });

        it('a tracking failure does not fail the rerank', async () => {
            // The scores are already computed and the caller is owed them.
            mockWriteInvocationRecord.mockRejectedValue(new Error('dynamo down'));
            const { response } = await call();
            expect(response.statusCode).toBe(200);
        });
    });

    describe('request validation', () => {
        it('rejects an empty document list', async () => {
            const { response, body } = await call(request({ documents: [] }));
            expect(response.statusCode).toBe(422);
            expect(body.error.code).toBe('VALIDATION_ERROR');
        });

        it('rejects an empty query', async () => {
            const { response } = await call(request({ query: '' }));
            expect(response.statusCode).toBe(422);
        });

        it('caps the document count', async () => {
            // The cap is the caller's rerank depth from the other side. Cross-encoder cost
            // grows with the pair count, so an uncapped request is one client able to spend an
            // unbounded amount of a SHARED service's budget in a single call.
            const { response } = await call(
                request({ documents: Array.from({ length: 101 }, (_, i) => `doc ${i}`) }),
            );
            expect(response.statusCode).toBe(422);
        });

        it('accepts exactly the cap', async () => {
            mockNativeRerankAll.mockResolvedValue([{ index: 0, relevanceScore: 0.5 }]);
            const { response } = await call(
                request({ documents: Array.from({ length: 100 }, (_, i) => `doc ${i}`) }),
            );
            expect(response.statusCode).toBe(200);
        });
    });

    describe('failures are answered on their own terms', () => {
        it('a removed model is a 410', async () => {
            mockResolveTarget.mockResolvedValue(model({ status: 'removed' }));
            const { response, body } = await call();
            expect(response.statusCode).toBe(410);
            expect(body.error.code).toBe('MODEL_REMOVED');
        });

        it('a deprecated model still reranks', async () => {
            // Deprecated is a warning about the future, not a refusal now.
            mockResolveTarget.mockResolvedValue(model({ status: 'deprecated' }));
            const { response } = await call();
            expect(response.statusCode).toBe(200);
        });

        it('an unresolvable model is a 404', async () => {
            mockResolveTarget.mockRejectedValue(new NotFoundError('rerank-default'));
            const { response } = await call();
            expect(response.statusCode).toBe(404);
        });

        it('a policy violation is a 403', async () => {
            mockValidateModelPolicy.mockImplementation(() => {
                throw new ForbiddenError();
            });
            const { response } = await call();
            expect(response.statusCode).toBe(403);
        });

        it('every route failing is a 503', async () => {
            mockResolveTarget.mockRejectedValue(new AllRoutesFailedError('rerank-default', []));
            const { response } = await call();
            expect(response.statusCode).toBe(503);
        });

        it('a provider failure is a 502, not a 500', async () => {
            // The fault is upstream. A 500 would send an operator to this service's logs.
            mockNativeRerankAll.mockRejectedValue(new Error('bedrock throttled'));
            const { response, body } = await call();
            expect(response.statusCode).toBe(502);
            expect(body.error.code).toBe('PROVIDER_ERROR');
        });
    });
});

/**
 * Unit tests for the HTTP router dispatcher.
 *
 * Tests path prefix stripping, route matching, 404 handling,
 * and path parameter extraction.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

// ── Helpers ───────────────────────────────────────────────────────────

/** Build a minimal API Gateway event for testing. */
function makeEvent(method: string, path: string): APIGatewayProxyEvent {
    return {
        httpMethod: method,
        path,
        body: null,
        headers: {},
        multiValueHeaders: {},
        isBase64Encoded: false,
        pathParameters: null,
        queryStringParameters: null,
        multiValueQueryStringParameters: null,
        stageVariables: null,
        requestContext: {} as APIGatewayProxyEvent['requestContext'],
        resource: '',
    };
}

const ctx: RequestContext = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'test-corr-id',
} as RequestContext;

// ── Mock all route handlers ───────────────────────────────────────────

const mockHandler = vi.fn().mockResolvedValue({
    statusCode: 200,
    body: JSON.stringify({ ok: true }),
});

vi.mock('../../application/alias-fit-check.js', () => ({
    // The follower check calls the Prompt Service; the route tests assert the write.
    checkAliasFollowers: vi.fn(async () => ({
        checkedAt: '2026-01-01T00:00:00Z',
        followers: 0,
        checked: 0,
        unchecked: 0,
        cannotRun: 0,
        verdicts: [],
    })),
}));

vi.mock('../api/routes/invoke.js', () => ({
    invoke: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/embed.js', () => ({ embed: (...args: unknown[]) => mockHandler(...args) }));
vi.mock('../api/routes/search.js', () => ({
    searchModelsRoute: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/create-model.js', () => ({
    createModel: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/get-model.js', () => ({
    getModel: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/update-model.js', () => ({
    updateModel: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/delete-model.js', () => ({
    deleteModel: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/list-aliases.js', () => ({
    listAliasesRoute: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/create-alias.js', () => ({
    createAlias: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/get-alias.js', () => ({
    getAliasRoute: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/update-alias.js', () => ({
    updateAliasRoute: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/delete-alias.js', () => ({
    deleteAliasRoute: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/selectable.js', () => ({
    selectable: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/list-providers.js', () => ({
    listProviders: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/create-provider.js', () => ({
    createProvider: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/get-provider.js', () => ({
    getProvider: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/update-provider.js', () => ({
    updateProvider: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/delete-provider.js', () => ({
    deleteProvider: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/sync-provider.js', () => ({
    syncProvider: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/list-provider-models.js', () => ({
    listProviderModels: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/list-policies.js', () => ({
    listPolicies: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/create-policy.js', () => ({
    createPolicy: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/get-policy.js', () => ({
    getPolicy: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/update-policy.js', () => ({
    updatePolicy: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/generate-image.js', () => ({
    generateImage: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/batch.js', () => ({ batch: (...args: unknown[]) => mockHandler(...args) }));
vi.mock('../api/routes/list-jobs.js', () => ({
    listJobs: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/get-job.js', () => ({
    getJob: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/get-usage.js', () => ({
    getUsage: (...args: unknown[]) => mockHandler(...args),
}));
vi.mock('../api/routes/get-model-usage.js', () => ({
    getModelUsage: (...args: unknown[]) => mockHandler(...args),
}));

// ── Import after mocks ───────────────────────────────────────────────

const { routeRequest } = await import('../api/router.js');

// ── Tests ─────────────────────────────────────────────────────────────

describe('routeRequest', () => {
    beforeEach(() => {
        mockHandler.mockClear();
    });

    describe('path prefix stripping', () => {
        it('strips /v1/models prefix and routes /invoke correctly', async () => {
            await routeRequest(makeEvent('POST', '/v1/models/invoke'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
        });

        it('strips /v1/models to / for root list', async () => {
            await routeRequest(makeEvent('GET', '/v1/models'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
        });

        it('strips /v1/models/ to / for root list with trailing slash', async () => {
            await routeRequest(makeEvent('GET', '/v1/models/'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
        });
    });

    describe('route matching for key endpoints', () => {
        const cases: [string, string][] = [
            ['POST', '/v1/models/invoke'],
            ['POST', '/v1/models/embed'],
            ['GET', '/v1/models/search'],
            ['GET', '/v1/models'],
            ['GET', '/v1/models/aliases'],
            ['POST', '/v1/models/aliases'],
            ['GET', '/v1/models/selectable'],
            ['GET', '/v1/models/providers'],
            ['POST', '/v1/models/providers'],
            ['GET', '/v1/models/policies'],
            ['POST', '/v1/models/policies'],
            ['GET', '/v1/models/jobs'],
            ['GET', '/v1/models/usage'],
            ['POST', '/v1/models/generate/image'],
            ['POST', '/v1/models/batch'],
        ];

        it.each(cases)('%s %s matches a route handler', async (method, path) => {
            const result = await routeRequest(makeEvent(method, path), ctx);
            expect(result.statusCode).toBe(200);
            expect(mockHandler).toHaveBeenCalledOnce();
        });
    });

    describe('404 for unmatched routes', () => {
        it('returns 404 for unknown path', async () => {
            const result = await routeRequest(
                makeEvent('GET', '/v1/models/nonexistent/path/deep'),
                ctx,
            );
            expect(result.statusCode).toBe(404);
        });

        it('returns 404 for wrong method on existing path', async () => {
            // PUT is not used by any route in the router
            const result = await routeRequest(makeEvent('PUT', '/v1/models/invoke'), ctx);
            expect(result.statusCode).toBe(404);
        });

        // The alias-native migration deleted logical-model CRUD. Asserted as
        // absent rather than simply untested, because the frontend and the QA
        // notes both treat reintroducing it as a regression.
        it.each([
            ['POST', '/v1/models'],
            ['GET', '/v1/models/some-logical-model'],
            ['PATCH', '/v1/models/some-logical-model'],
            ['DELETE', '/v1/models/some-logical-model'],
        ])('no longer serves the removed logical-model route %s %s', async (method, path) => {
            const result = await routeRequest(makeEvent(method, path), ctx);
            expect(result.statusCode).toBe(404);
            expect(mockHandler).not.toHaveBeenCalled();
        });
    });

    describe('path parameter extraction', () => {
        it('extracts aliasId from GET /aliases/{aliasId}', async () => {
            await routeRequest(makeEvent('GET', '/v1/models/aliases/alias-abc'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
            const params = mockHandler.mock.calls[0][2] as Record<string, string>;
            expect(params.aliasId).toBe('alias-abc');
        });

        it('extracts providerId from GET /providers/{providerId}', async () => {
            await routeRequest(makeEvent('GET', '/v1/models/providers/bedrock'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
            const params = mockHandler.mock.calls[0][2] as Record<string, string>;
            expect(params.providerId).toBe('bedrock');
        });

        it('extracts jobId from GET /jobs/{jobId}', async () => {
            await routeRequest(makeEvent('GET', '/v1/models/jobs/job-xyz'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
            const params = mockHandler.mock.calls[0][2] as Record<string, string>;
            expect(params.jobId).toBe('job-xyz');
        });

        it('extracts policyId from GET /policies/{policyId}', async () => {
            await routeRequest(makeEvent('GET', '/v1/models/policies/pol-1'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
            const params = mockHandler.mock.calls[0][2] as Record<string, string>;
            expect(params.policyId).toBe('pol-1');
        });

        it('extracts modelId from GET /usage/models/{modelId}', async () => {
            await routeRequest(makeEvent('GET', '/v1/models/usage/models/my-model'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
            const params = mockHandler.mock.calls[0][2] as Record<string, string>;
            expect(params.modelId).toBe('my-model');
        });

        it('extracts providerId from POST /providers/{providerId}/sync', async () => {
            await routeRequest(makeEvent('POST', '/v1/models/providers/fireworks/sync'), ctx);
            expect(mockHandler).toHaveBeenCalledOnce();
            const params = mockHandler.mock.calls[0][2] as Record<string, string>;
            expect(params.providerId).toBe('fireworks');
        });
    });

    // ── Error handling ────────────────────────────────────────────────
    //
    // Dispatch wraps every handler, so a route can just throw. Before this, each
    // route repeated its own `instanceof` chain and several had none — a domain
    // error from one of those became an unhandled rejection and API Gateway
    // answered a bare 502 carrying no error code a caller could branch on.

    describe('error handling', () => {
        it('classifies a domain error thrown by a route', async () => {
            mockHandler.mockRejectedValueOnce(
                Object.assign(new Error("Model reference 'x' not found"), {
                    name: 'NotFoundError',
                    code: 'NOT_FOUND',
                }),
            );

            const result = await routeRequest(makeEvent('POST', '/v1/models/invoke'), ctx);

            expect(result.statusCode).toBe(404);
            expect(JSON.parse(result.body).error.code).toBe('NOT_FOUND');
        });

        it('reads the status off errors that carry their own', async () => {
            mockHandler.mockRejectedValueOnce(
                Object.assign(new Error('prompt incomplete'), {
                    name: 'GateError',
                    code: 'AWAITING_BINDINGS',
                    statusCode: 400,
                }),
            );

            const result = await routeRequest(makeEvent('POST', '/v1/models/invoke'), ctx);

            expect(result.statusCode).toBe(400);
            expect(JSON.parse(result.body).error.code).toBe('AWAITING_BINDINGS');
        });

        it('answers a generic 500 for an unrecognised error, leaking no detail', async () => {
            // The raw message can name internal hosts, table names or provider
            // payloads. It is logged, never returned.
            mockHandler.mockRejectedValueOnce(
                new Error('connect ECONNREFUSED 10.0.4.17:8182 vpce-abc123'),
            );

            const result = await routeRequest(makeEvent('POST', '/v1/models/invoke'), ctx);

            expect(result.statusCode).toBe(500);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('INTERNAL_ERROR');
            expect(body.error.message).toBe('Internal server error');
            expect(result.body).not.toContain('10.0.4.17');
            expect(result.body).not.toContain('vpce-abc123');
        });

        it('leaves a successful response untouched', async () => {
            const result = await routeRequest(makeEvent('POST', '/v1/models/invoke'), ctx);
            expect(result.statusCode).toBe(200);
        });
    });
});

describe('malformed request bodies', () => {
    beforeEach(() => mockHandler.mockClear());

    it('answers 400, not 500, and never reaches the route', async () => {
        const event = { ...makeEvent('POST', '/v1/models/invoke'), body: '{"model": "x"}}' };
        const res = await routeRequest(event, ctx);
        expect(res.statusCode).toBe(400);
        expect(JSON.parse(res.body).error.code).toBe('VALIDATION_ERROR');
        expect(mockHandler).not.toHaveBeenCalled();
    });

    it('lets a valid, empty or absent body through', async () => {
        for (const body of ['{"a":1}', '', null]) {
            mockHandler.mockClear();
            await routeRequest({ ...makeEvent('POST', '/v1/models/invoke'), body }, ctx);
            expect(mockHandler).toHaveBeenCalledTimes(1);
        }
    });
});

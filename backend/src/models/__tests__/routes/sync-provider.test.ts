/**
 * Unit tests for POST /models/providers/{providerId}/sync route.
 *
 * The route dispatches a REAL manual sync: an async invocation of the
 * catalog-sync worker Lambda (ManualSyncRequested). Tests: provider not
 * found (404), successful dispatch (202), dispatch failure (502), and that
 * manual sync deliberately does NOT gate on autoSyncModels (that flag only
 * controls the nightly schedule).
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import type { Provider } from '../../domain/models.js';

// ── Mocks ─────────────────────────────────────────────────────────────

const mockGetProvider = vi.fn();
const mockRequestManualSync = vi.fn();

vi.mock('../../infra/catalog-repository.js', () => ({
    getProvider: (...args: unknown[]) => mockGetProvider(...args),
}));

vi.mock('../../infra/sync-invoker.js', () => ({
    requestManualSync: (...args: unknown[]) => mockRequestManualSync(...args),
}));

// ── Imports (after mocks) ─────────────────────────────────────────────

const { syncProvider } = await import('../../api/routes/sync-provider.js');

// ── Helpers ───────────────────────────────────────────────────────────

const ctx: RequestContext = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'test-corr-id',
} as RequestContext;

function makeEvent(): APIGatewayProxyEvent {
    return {
        httpMethod: 'POST',
        path: '/v1/models/providers/bedrock/sync',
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

function makeProvider(overrides: Partial<Provider> = {}): Provider {
    return {
        providerId: 'bedrock',
        tenantId: 'test-tenant',
        displayName: 'AWS Bedrock',
        type: 'bedrock',
        status: 'active',
        credentialRef: '',
        config: { autoSyncModels: true },
        healthBand: 'healthy',
        lastHealthCheck: null,
        lastSyncedAt: null,
        modelCount: 5,
        autoPopulated: true,
        createdBy: 'system',
        createdAt: '2025-01-01T00:00:00.000Z',
        updatedAt: '2025-01-01T00:00:00.000Z',
        version: 1,
        ...overrides,
    };
}

// ── Tests ─────────────────────────────────────────────────────────────

describe('POST /providers/{providerId}/sync (syncProvider)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockRequestManualSync.mockResolvedValue(undefined);
    });

    it('returns 404 when provider does not exist', async () => {
        mockGetProvider.mockResolvedValue(null);

        const result = await syncProvider(makeEvent(), ctx, { providerId: 'nonexistent' });

        expect(result.statusCode).toBe(404);
        expect(JSON.parse(result.body).error.code).toBe('NOT_FOUND');
        expect(mockRequestManualSync).not.toHaveBeenCalled();
    });

    it('dispatches the catalog-sync worker and returns 202', async () => {
        mockGetProvider.mockResolvedValue(makeProvider());

        const result = await syncProvider(makeEvent(), ctx, { providerId: 'bedrock' });

        expect(result.statusCode).toBe(202);
        const body = JSON.parse(result.body);
        expect(body.data.providerId).toBe('bedrock');
        expect(body.data.status).toBe('sync_started');
        expect(mockRequestManualSync).toHaveBeenCalledWith('test-tenant', 'bedrock');
    });

    it('does NOT gate on autoSyncModels — manual sync is an explicit user action', async () => {
        mockGetProvider.mockResolvedValue(makeProvider({ config: { autoSyncModels: false } }));

        const result = await syncProvider(makeEvent(), ctx, { providerId: 'bedrock' });

        expect(result.statusCode).toBe(202);
        expect(mockRequestManualSync).toHaveBeenCalledWith('test-tenant', 'bedrock');
    });

    it('returns 502 SYNC_DISPATCH_FAILED when the worker invocation is rejected', async () => {
        mockGetProvider.mockResolvedValue(makeProvider());
        mockRequestManualSync.mockRejectedValue(new Error('AccessDeniedException'));

        const result = await syncProvider(makeEvent(), ctx, { providerId: 'bedrock' });

        expect(result.statusCode).toBe(502);
        expect(JSON.parse(result.body).error.code).toBe('SYNC_DISPATCH_FAILED');
    });

    it('passes correct tenantId to getProvider', async () => {
        mockGetProvider.mockResolvedValue(makeProvider());

        await syncProvider(makeEvent(), ctx, { providerId: 'bedrock' });

        expect(mockGetProvider).toHaveBeenCalledWith('test-tenant', 'bedrock');
    });
});

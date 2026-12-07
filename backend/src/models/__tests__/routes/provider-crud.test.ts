/**
 * Unit tests for provider CRUD routes.
 *
 * Tests: create, get, list, update, delete providers with
 * credential validation, system provider protection, in-use checks,
 * cascade model removal, and event publishing.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import type { Alias, Provider, ProviderModel } from '../../domain/models.js';

// ── Mocks ─────────────────────────────────────────────────────────────

const mockGetProvider = vi.fn();
const mockPutProvider = vi.fn();
const mockUpdateProvider = vi.fn();
const mockDeleteProvider = vi.fn();
const mockListProviders = vi.fn();
const mockListAliases = vi.fn();
const mockListProviderModels = vi.fn();
const mockUpdateProviderModelStatus = vi.fn();
const mockPublishEvent = vi.fn();
const mockGetIntegration = vi.fn();

vi.mock('../../infra/catalog-repository.js', () => ({
    getProvider: (...args: unknown[]) => mockGetProvider(...args),
    putProvider: (...args: unknown[]) => mockPutProvider(...args),
    updateProvider: (...args: unknown[]) => mockUpdateProvider(...args),
    deleteProvider: (...args: unknown[]) => mockDeleteProvider(...args),
    listProviders: (...args: unknown[]) => mockListProviders(...args),
    listAliases: (...args: unknown[]) => mockListAliases(...args),
    listProviderModels: (...args: unknown[]) => mockListProviderModels(...args),
    updateProviderModelStatus: (...args: unknown[]) => mockUpdateProviderModelStatus(...args),
}));

vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...args: unknown[]) => mockPublishEvent(...args),
}));

vi.mock('../../infra/integration-client.js', () => ({
    getIntegration: (...args: unknown[]) => mockGetIntegration(...args),
}));

// ── Imports (after mocks) ─────────────────────────────────────────────

const { createProvider } = await import('../../api/routes/create-provider.js');
const { getProvider: getProviderRoute } = await import('../../api/routes/get-provider.js');
const { listProviders: listProvidersRoute } = await import('../../api/routes/list-providers.js');
const { updateProvider: updateProviderRoute } = await import('../../api/routes/update-provider.js');
const { deleteProvider: deleteProviderRoute } = await import('../../api/routes/delete-provider.js');

// ── Helpers ───────────────────────────────────────────────────────────

const ctx: RequestContext = {
    tenantId: 'test-tenant',
    userId: 'test-user',
    correlationId: 'test-corr-id',
} as RequestContext;

function makeEvent(method: string, body?: unknown): APIGatewayProxyEvent {
    return {
        httpMethod: method,
        path: '/v1/models/providers',
        body: body ? JSON.stringify(body) : null,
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
        providerId: 'fireworks',
        tenantId: 'test-tenant',
        displayName: 'Fireworks AI',
        type: 'fireworks',
        status: 'active',
        credentialRef: 'integration/fireworks-key',
        config: { autoSyncModels: false },
        healthBand: 'healthy',
        lastHealthCheck: null,
        lastSyncedAt: null,
        modelCount: 0,
        autoPopulated: false,
        createdBy: 'test-user',
        createdAt: '2025-01-01T00:00:00.000Z',
        updatedAt: '2025-01-01T00:00:00.000Z',
        version: 1,
        ...overrides,
    };
}

function makeProviderModel(overrides: Partial<ProviderModel> = {}): ProviderModel {
    return {
        providerId: 'fireworks',
        tenantId: 'test-tenant',
        providerModelId: 'accounts/fireworks/models/llama-v3',
        modelName: 'Test Model',
        providerName: 'Fireworks',
        region: 'us-east-1',
        inputModalities: ['TEXT'],
        outputModalities: ['TEXT'],
        responseStreamingSupported: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: '2026-01-01T00:00:00Z',
        ...overrides,
    };
}

/** An alias whose single route targets a provider model. */
function makeAlias(providerId: string, providerModelId: string): Alias {
    return {
        aliasId: 'alias-1',
        tenantId: 'test-tenant',
        displayName: 'Chat Default',
        routes: [{ target: { providerId, providerModelId }, priority: 1 }],
    } as unknown as Alias;
}

// ── Tests ─────────────────────────────────────────────────────────────

describe('Provider CRUD Routes', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockPutProvider.mockResolvedValue(undefined);
        mockDeleteProvider.mockResolvedValue(undefined);
        mockPublishEvent.mockResolvedValue(undefined);
        mockUpdateProviderModelStatus.mockResolvedValue(undefined);
        // Default: integration validation succeeds for non-bedrock providers
        mockGetIntegration.mockResolvedValue({
            integrationId: 'integration/fireworks-key',
            name: 'fireworks-key',
            type: 'inference_provider',
            provider: 'fireworks',
            authMethod: 'api_key',
            secretArn: 'arn:aws:secretsmanager:us-east-1:123456789:secret:test',
            status: 'active',
        });
    });

    // ── CREATE ────────────────────────────────────────────────────

    describe('POST /providers (createProvider)', () => {
        it('creates a provider and publishes ProviderCreated event', async () => {
            mockGetProvider.mockResolvedValue(null);

            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'fireworks',
                    displayName: 'Fireworks AI',
                    type: 'fireworks',
                    credentialRef: 'integration/fireworks-key',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(201);
            const body = JSON.parse(result.body);
            expect(body.data.providerId).toBe('fireworks');
            expect(body.data.type).toBe('fireworks');
            expect(mockPutProvider).toHaveBeenCalledOnce();
            expect(mockPublishEvent).toHaveBeenCalledWith(
                expect.objectContaining({
                    detailType: 'ProviderCreated',
                    providerId: 'fireworks',
                    type: 'fireworks',
                }),
            );
        });

        it('returns 409 when provider already exists', async () => {
            mockGetProvider.mockResolvedValue(makeProvider());

            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'fireworks',
                    displayName: 'Fireworks AI',
                    type: 'fireworks',
                    credentialRef: 'integration/fireworks-key',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(409);
            expect(JSON.parse(result.body).error.code).toBe('PROVIDER_ID_CONFLICT');
        });

        it('returns 422 when credentialRef is empty for non-bedrock provider', async () => {
            mockGetProvider.mockResolvedValue(null);

            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'fireworks',
                    displayName: 'Fireworks AI',
                    type: 'fireworks',
                    credentialRef: '',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
        });

        it('refuses an AudioShake provider under any id but audioshake, writing nothing', async () => {
            // Every AudioShake path names the provider `audioshake` (synced rows, the
            // worker's credential lookup, job routing, stem resolution, template
            // defaults); under the dialog's old `my-audioshake` hint it would sync rows
            // it cannot reach and fail every job with a missing credential.
            mockGetProvider.mockResolvedValue(null);

            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'my-audioshake',
                    displayName: 'AudioShake',
                    type: 'audioshake',
                    credentialRef: 'integration/audioshake-key',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
            const body = JSON.parse(result.body);
            expect(JSON.stringify(body)).toContain("'audioshake'");
            expect(JSON.stringify(body)).toContain('providerId');
            expect(mockPutProvider).not.toHaveBeenCalled();
            expect(mockPublishEvent).not.toHaveBeenCalled();
            // Refused before the integration is even read.
            expect(mockGetIntegration).not.toHaveBeenCalled();
        });

        it('creates an AudioShake provider under the id audioshake', async () => {
            mockGetProvider.mockResolvedValue(null);
            mockGetIntegration.mockResolvedValue({
                integrationId: 'integration/audioshake-key',
                name: 'audioshake-key',
                type: 'inference_provider',
                provider: 'audioshake',
                authMethod: 'api_key',
                secretArn: 'arn:aws:secretsmanager:us-east-1:123456789:secret:test',
                status: 'active',
            });

            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'audioshake',
                    displayName: 'AudioShake',
                    type: 'audioshake',
                    credentialRef: 'integration/audioshake-key',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(201);
            expect(JSON.parse(result.body).data.providerId).toBe('audioshake');
        });

        it('allows empty credentialRef for bedrock provider', async () => {
            mockGetProvider.mockResolvedValue(null);

            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'bedrock',
                    displayName: 'AWS Bedrock',
                    type: 'bedrock',
                    credentialRef: '',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(201);
        });

        it('allows empty credentialRef for the aws-transcribe provider', async () => {
            // Amazon Transcribe authenticates with the service's own IAM identity,
            // exactly like Bedrock, so there is no credentialRef to supply. This
            // used to be spelled `type !== 'bedrock'` in four places, which meant a
            // second IAM-auth provider could not be created at all.
            mockGetProvider.mockResolvedValue(null);

            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'aws-transcribe',
                    displayName: 'Amazon Transcribe',
                    type: 'aws-transcribe',
                    credentialRef: '',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(201);
        });

        it('returns 422 for invalid request body', async () => {
            const result = await createProvider(
                makeEvent('POST', { displayName: 'Missing fields' }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
            expect(JSON.parse(result.body).error.code).toBe('VALIDATION_ERROR');
        });

        // The id IS the type: adapters, ModelReferenceSchema and the shipped
        // template bodies all address a provider by its type name, so a provider
        // under any other id could never be invoked or referenced.

        it('defaults the provider id to the type when none is sent', async () => {
            mockGetProvider.mockResolvedValue(null);

            const result = await createProvider(
                makeEvent('POST', {
                    displayName: 'Fireworks AI',
                    type: 'fireworks',
                    credentialRef: 'integration/fireworks-key',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(201);
            expect(JSON.parse(result.body).data.providerId).toBe('fireworks');
            expect(mockGetProvider).toHaveBeenCalledWith('test-tenant', 'fireworks');
            expect(mockPutProvider.mock.calls[0][0].providerId).toBe('fireworks');
        });

        it('treats a blank provider id as absent', async () => {
            mockGetProvider.mockResolvedValue(null);
            const result = await createProvider(
                makeEvent('POST', {
                    providerId: '',
                    displayName: 'Fireworks AI',
                    type: 'fireworks',
                    credentialRef: 'integration/fireworks-key',
                }),
                ctx,
                {},
            );
            expect(result.statusCode).toBe(201);
            expect(JSON.parse(result.body).data.providerId).toBe('fireworks');
        });

        it('rejects an explicit provider id that differs from the type', async () => {
            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'my-fireworks',
                    displayName: 'Fireworks AI',
                    type: 'fireworks',
                    credentialRef: 'integration/fireworks-key',
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
            const body = JSON.parse(result.body);
            expect(body.error.code).toBe('VALIDATION_ERROR');
            expect(JSON.stringify(body.error)).toMatch(/providerId must equal the provider type/);
            expect(mockPutProvider).not.toHaveBeenCalled();
        });
    });

    // ── GET ───────────────────────────────────────────────────────

    describe('GET /providers/{providerId} (getProvider)', () => {
        it('returns provider when found', async () => {
            const provider = makeProvider();
            mockGetProvider.mockResolvedValue(provider);

            const result = await getProviderRoute(
                makeEvent('GET'),
                ctx,
                { providerId: 'fireworks' },
            );

            expect(result.statusCode).toBe(200);
            expect(JSON.parse(result.body).data.providerId).toBe('fireworks');
        });

        it('returns 404 when provider not found', async () => {
            mockGetProvider.mockResolvedValue(null);

            const result = await getProviderRoute(
                makeEvent('GET'),
                ctx,
                { providerId: 'nonexistent' },
            );

            expect(result.statusCode).toBe(404);
        });
    });

    // ── LIST ──────────────────────────────────────────────────────

    describe('GET /providers (listProviders)', () => {
        it('returns list of providers', async () => {
            const providers = [makeProvider(), makeProvider({ providerId: 'bedrock', type: 'bedrock' })];
            mockListProviders.mockResolvedValue(providers);

            const result = await listProvidersRoute(makeEvent('GET'), ctx, {});

            expect(result.statusCode).toBe(200);
            const body = JSON.parse(result.body);
            expect(body.data.items).toHaveLength(2);
        });
    });

    // ── UPDATE ────────────────────────────────────────────────────

    describe('PATCH /providers/{providerId} (updateProvider)', () => {
        it('updates provider and publishes ProviderUpdated event', async () => {
            const existing = makeProvider();
            mockGetProvider.mockResolvedValue(existing);
            mockUpdateProvider.mockResolvedValue({ ...existing, displayName: 'Updated Name' });

            const result = await updateProviderRoute(
                makeEvent('PATCH', { displayName: 'Updated Name' }),
                ctx,
                { providerId: 'fireworks' },
            );

            expect(result.statusCode).toBe(200);
            expect(mockUpdateProvider).toHaveBeenCalledOnce();
            expect(mockPublishEvent).toHaveBeenCalledWith(
                expect.objectContaining({
                    detailType: 'ProviderUpdated',
                    providerId: 'fireworks',
                }),
            );
        });

        it('returns 404 when provider not found', async () => {
            mockGetProvider.mockResolvedValue(null);

            const result = await updateProviderRoute(
                makeEvent('PATCH', { displayName: 'Updated' }),
                ctx,
                { providerId: 'nonexistent' },
            );

            expect(result.statusCode).toBe(404);
        });

        it('returns 422 when credentialRef is empty for non-bedrock provider', async () => {
            const existing = makeProvider({ type: 'fireworks' });
            mockGetProvider.mockResolvedValue(existing);

            const result = await updateProviderRoute(
                makeEvent('PATCH', { credentialRef: '' }),
                ctx,
                { providerId: 'fireworks' },
            );

            expect(result.statusCode).toBe(422);
        });

        it('allows empty credentialRef update for bedrock provider', async () => {
            const existing = makeProvider({ providerId: 'bedrock', type: 'bedrock' });
            mockGetProvider.mockResolvedValue(existing);
            mockUpdateProvider.mockResolvedValue({ ...existing, credentialRef: '' });

            const result = await updateProviderRoute(
                makeEvent('PATCH', { credentialRef: '' }),
                ctx,
                { providerId: 'bedrock' },
            );

            expect(result.statusCode).toBe(200);
        });

        it('returns 422 for empty update body', async () => {
            const result = await updateProviderRoute(
                makeEvent('PATCH', {}),
                ctx,
                { providerId: 'fireworks' },
            );

            expect(result.statusCode).toBe(422);
        });

        it('validates a replacement credentialRef against the integration before writing', async () => {
            const existing = makeProvider();
            mockGetProvider.mockResolvedValue(existing);
            mockUpdateProvider.mockResolvedValue({ ...existing, credentialRef: 'integration/new-key' });

            const result = await updateProviderRoute(
                makeEvent('PATCH', { credentialRef: 'integration/new-key' }),
                ctx,
                { providerId: 'fireworks' },
            );

            expect(result.statusCode).toBe(200);
            expect(mockGetIntegration).toHaveBeenCalledWith('integration/new-key', 'test-tenant');
        });

        it('does not look up an integration when credentialRef is not being changed', async () => {
            const existing = makeProvider();
            mockGetProvider.mockResolvedValue(existing);
            mockUpdateProvider.mockResolvedValue(existing);

            await updateProviderRoute(makeEvent('PATCH', { displayName: 'Renamed' }), ctx, {
                providerId: 'fireworks',
            });

            expect(mockGetIntegration).not.toHaveBeenCalled();
        });
    });

    // ── Integration validation, shared by create and update ──────────

    describe('credentialRef integration validation (create and update agree)', () => {
        const refusals: [string, () => void, string][] = [
            [
                'an inactive integration',
                () =>
                    mockGetIntegration.mockResolvedValue({
                        type: 'inference_provider',
                        provider: 'fireworks',
                        status: 'disabled',
                    }),
                'INTEGRATION_NOT_ACTIVE',
            ],
            [
                'a non-inference integration',
                () =>
                    mockGetIntegration.mockResolvedValue({
                        type: 'storage',
                        provider: 'fireworks',
                        status: 'active',
                    }),
                'INTEGRATION_TYPE_MISMATCH',
            ],
            [
                "another provider's integration",
                () =>
                    mockGetIntegration.mockResolvedValue({
                        type: 'inference_provider',
                        provider: 'openai',
                        status: 'active',
                    }),
                'INTEGRATION_PROVIDER_MISMATCH',
            ],
            [
                'an integration that cannot be read',
                () => mockGetIntegration.mockRejectedValue(new Error('integration not found')),
                'INTEGRATION_VALIDATION_FAILED',
            ],
        ];

        it.each(refusals)('create refuses %s', async (_label, arrange, code) => {
            mockGetProvider.mockResolvedValue(null);
            arrange();

            const result = await createProvider(
                makeEvent('POST', {
                    providerId: 'fireworks',
                    displayName: 'Fireworks AI',
                    type: 'fireworks',
                    credentialRef: 'integration/bad',
                    config: {},
                }),
                ctx,
                {},
            );

            expect(result.statusCode).toBe(422);
            expect(JSON.parse(result.body).error.code).toBe(code);
            expect(mockPutProvider).not.toHaveBeenCalled();
        });

        it.each(refusals)('update refuses %s and writes nothing', async (_label, arrange, code) => {
            mockGetProvider.mockResolvedValue(makeProvider());
            arrange();

            const result = await updateProviderRoute(
                makeEvent('PATCH', { credentialRef: 'integration/bad' }),
                ctx,
                { providerId: 'fireworks' },
            );

            expect(result.statusCode).toBe(422);
            expect(JSON.parse(result.body).error.code).toBe(code);
            expect(mockUpdateProvider).not.toHaveBeenCalled();
            expect(mockPublishEvent).not.toHaveBeenCalled();
        });
    });

    // ── DELETE ─────────────────────────────────────────────────────

    describe('DELETE /providers/{providerId} (deleteProvider)', () => {
        it('deletes provider, cascades model removal, publishes event', async () => {
            const provider = makeProvider();
            mockGetProvider.mockResolvedValue(provider);
            mockListProviderModels.mockResolvedValue([makeProviderModel()]);
            mockListAliases.mockResolvedValue({ items: [], cursor: null });

            const result = await deleteProviderRoute(makeEvent('DELETE'), ctx, { providerId: 'fireworks' });

            expect(result.statusCode).toBe(200);
            const body = JSON.parse(result.body);
            expect(body.data.deleted).toBe(true);
            expect(body.data.modelsRemoved).toBe(1);

            // Cascade marks the catalog rows 'removed' rather than deleting
            // them, so a later re-sync can revive them.
            expect(mockUpdateProviderModelStatus).toHaveBeenCalledWith(
                'test-tenant',
                'fireworks',
                'accounts/fireworks/models/llama-v3',
                'removed',
            );
            expect(mockDeleteProvider).toHaveBeenCalledWith('test-tenant', 'fireworks');
            expect(mockPublishEvent).toHaveBeenCalledWith(
                expect.objectContaining({
                    detailType: 'ProviderDeleted',
                    providerId: 'fireworks',
                }),
            );
        });

        it('returns 404 when provider not found', async () => {
            mockGetProvider.mockResolvedValue(null);

            const result = await deleteProviderRoute(makeEvent('DELETE'), ctx, { providerId: 'nonexistent' });

            expect(result.statusCode).toBe(404);
        });

        it('returns 409 for system provider (autoPopulated)', async () => {
            const systemProvider = makeProvider({
                providerId: 'bedrock',
                type: 'bedrock',
                autoPopulated: true,
            });
            mockGetProvider.mockResolvedValue(systemProvider);

            const result = await deleteProviderRoute(makeEvent('DELETE'), ctx, { providerId: 'bedrock' });

            expect(result.statusCode).toBe(409);
            expect(JSON.parse(result.body).error.code).toBe('CANNOT_DELETE_SYSTEM_PROVIDER');
        });

        it('returns 409 when the provider models are referenced by an alias', async () => {
            // Aliases replaced routers as the thing that can pin a provider.
            const provider = makeProvider();
            mockGetProvider.mockResolvedValue(provider);
            mockListProviderModels.mockResolvedValue([makeProviderModel()]);
            mockListAliases.mockResolvedValue({
                items: [makeAlias('fireworks', 'accounts/fireworks/models/llama-v3')],
                cursor: null,
            });

            const result = await deleteProviderRoute(makeEvent('DELETE'), ctx, { providerId: 'fireworks' });

            expect(result.statusCode).toBe(409);
            expect(JSON.parse(result.body).error.code).toBe('PROVIDER_IN_USE');
            // Nothing is mutated when the delete is refused.
            expect(mockUpdateProviderModelStatus).not.toHaveBeenCalled();
            expect(mockDeleteProvider).not.toHaveBeenCalled();
        });

        it('ignores aliases that target a different provider', async () => {
            const provider = makeProvider();
            mockGetProvider.mockResolvedValue(provider);
            mockListProviderModels.mockResolvedValue([makeProviderModel()]);
            mockListAliases.mockResolvedValue({
                items: [makeAlias('bedrock', 'anthropic.claude-3-haiku')],
                cursor: null,
            });

            const result = await deleteProviderRoute(makeEvent('DELETE'), ctx, { providerId: 'fireworks' });

            expect(result.statusCode).toBe(200);
        });

        it('deletes provider with no models successfully', async () => {
            const provider = makeProvider();
            mockGetProvider.mockResolvedValue(provider);
            mockListProviderModels.mockResolvedValue([]);
            mockListAliases.mockResolvedValue({ items: [], cursor: null });

            const result = await deleteProviderRoute(makeEvent('DELETE'), ctx, { providerId: 'fireworks' });

            expect(result.statusCode).toBe(200);
            const body = JSON.parse(result.body);
            expect(body.data.modelsRemoved).toBe(0);
            expect(mockUpdateProviderModelStatus).not.toHaveBeenCalled();
        });
    });
});

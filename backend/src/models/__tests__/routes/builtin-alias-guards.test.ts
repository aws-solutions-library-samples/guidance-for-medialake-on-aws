/**
 * A built-in alias is re-pointable but never deletable or disableable.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import type { Alias } from '../../domain/models.js';

const mockGetAlias = vi.fn();
const mockDeleteAlias = vi.fn();
const mockUpdateAlias = vi.fn();
const mockGetProviderModel = vi.fn();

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

vi.mock('../../infra/catalog-repository.js', () => ({
    getAlias: (...a: unknown[]) => mockGetAlias(...a),
    deleteAlias: (...a: unknown[]) => mockDeleteAlias(...a),
    updateAlias: (...a: unknown[]) => mockUpdateAlias(...a),
    getProviderModel: (...a: unknown[]) => mockGetProviderModel(...a),
}));
vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: vi.fn(async () => undefined),
}));
vi.mock('../../domain/authorization.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../domain/authorization.js')>()),
    isAuthorized: () => true,
}));

const { deleteAliasRoute } = await import('../../api/routes/delete-alias.js');
const { updateAliasRoute: updateAlias } = await import('../../api/routes/update-alias.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1', permissions: ['*:*'] } as unknown as RequestContext;
const builtIn: Alias = {
    aliasId: 'default-text',
    type: 'alias',
    tenantId: 't-1',
    displayName: 'Default text model',
    description: '',
    capability: 'chat',
    routingStrategy: 'rule_based',
    routes: [{ target: { providerId: 'bedrock', providerModelId: 'old' }, enabled: true }],
    retryConfig: { maxRetries: 3, backoffMultiplier: 2, initialDelayMs: 1000 },
    status: 'active',
    enabled: true,
    teamId: null,
    tags: ['built-in'],
    createdBy: 'system',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    version: 1,
    builtIn: true,
    readiness: 'not_ready',
    readinessReason: 'bedrock/old is not in this tenant\'s catalog yet',
};
const event = (body?: unknown) => ({ body: body ? JSON.stringify(body) : null, headers: {} }) as unknown as APIGatewayProxyEvent;

beforeEach(() => {
    vi.clearAllMocks();
    mockGetAlias.mockResolvedValue(builtIn);
    mockGetProviderModel.mockResolvedValue({ providerModelId: 'new' });
    mockUpdateAlias.mockImplementation(async (_t: string, _id: string, u: Partial<Alias>) => ({ ...builtIn, ...u }));
});

describe('built-in alias guards', () => {
    it('refuses deletion', async () => {
        const res = await deleteAliasRoute(event(), ctx, { aliasId: 'default-text' });
        expect(res.statusCode).toBe(409);
        expect(JSON.parse(res.body).error.code).toBe('BUILT_IN_ALIAS');
        expect(mockDeleteAlias).not.toHaveBeenCalled();
    });

    it('refuses disabling or retiring', async () => {
        for (const body of [{ enabled: false }, { status: 'deprecated' }]) {
            const res = await updateAlias(event(body), ctx, { aliasId: 'default-text' });
            expect(res.statusCode).toBe(409);
        }
        expect(mockUpdateAlias).not.toHaveBeenCalled();
    });

    it('re-pointing readies a waiting alias', async () => {
        const res = await updateAlias(
            event({ routes: [{ target: { providerId: 'bedrock', providerModelId: 'new' } }] }),
            ctx,
            { aliasId: 'default-text' },
        );
        expect(res.statusCode).toBe(200);
        expect(mockUpdateAlias.mock.calls[0][2]).toMatchObject({ readiness: 'ready', readinessReason: '' });
    });
});

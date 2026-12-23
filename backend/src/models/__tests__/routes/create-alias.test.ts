/**
 * Tests for POST /models/aliases (createAlias) — unified router/alias creation.
 * Covers passthrough (1 route), routed (N routes), id conflict (409),
 * unknown provider-model target (400), and multi-route priority validation (422).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';

const mockGetAlias = vi.fn();
const mockPutAlias = vi.fn();
const mockGetProviderModel = vi.fn();
const mockPublishEvent = vi.fn();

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
    putAlias: (...a: unknown[]) => mockPutAlias(...a),
    getProviderModel: (...a: unknown[]) => mockGetProviderModel(...a),
}));
vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...a: unknown[]) => mockPublishEvent(...a),
}));

const { createAlias } = await import('../../api/routes/create-alias.js');

const ctx: RequestContext = {
    tenantId: 't-1',
    userId: 'u-1',
    correlationId: 'c-1',
    isAdmin: false,
    permissions: ['models.aliases:*'],
} as unknown as RequestContext;

function makeEvent(body?: unknown): APIGatewayProxyEvent {
    return {
        httpMethod: 'POST',
        path: '/v1/models/aliases',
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

const passthroughBody = {
    aliasId: 'default-chat',
    displayName: 'Default Chat',
    capability: 'chat',
    routes: [{ target: { providerId: 'bedrock', providerModelId: 'anthropic.claude-3' } }],
};

beforeEach(() => {
    vi.clearAllMocks();
    mockGetAlias.mockResolvedValue(null);
    mockGetProviderModel.mockResolvedValue({
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3',
        status: 'active',
        region: 'us-east-1',
    });
    mockPutAlias.mockResolvedValue(undefined);
    mockPublishEvent.mockResolvedValue(undefined);
});

describe('POST /models/aliases (createAlias)', () => {
    it('creates a passthrough alias (201) and publishes AliasCreated', async () => {
        const res = await createAlias(makeEvent(passthroughBody), ctx, {});

        expect(res.statusCode).toBe(201);
        const body = JSON.parse(res.body);
        expect(body.data.aliasId).toBe('default-chat');
        expect(body.data.type).toBe('alias');
        expect(body.data.routes).toHaveLength(1);
        expect(mockPutAlias).toHaveBeenCalledOnce();
        expect(mockPublishEvent).toHaveBeenCalledWith(
            expect.objectContaining({ detailType: 'AliasCreated', aliasId: 'default-chat' }),
        );
    });

    it('creates a routed alias (201) with unique route priorities', async () => {
        const body = {
            ...passthroughBody,
            routes: [
                { target: { providerId: 'bedrock', providerModelId: 'a' }, conditions: { priority: 10 } },
                { target: { providerId: 'bedrock', providerModelId: 'b' }, conditions: { priority: 5 } },
            ],
        };

        const res = await createAlias(makeEvent(body), ctx, {});

        expect(res.statusCode).toBe(201);
        expect(JSON.parse(res.body).data.routes).toHaveLength(2);
    });

    it('returns 409 when the alias id already exists', async () => {
        mockGetAlias.mockResolvedValue({ aliasId: 'default-chat' });

        const res = await createAlias(makeEvent(passthroughBody), ctx, {});

        expect(res.statusCode).toBe(409);
        expect(JSON.parse(res.body).error.code).toBe('ALIAS_ID_CONFLICT');
    });

    it('returns 400 when a route target is not in the provider catalog', async () => {
        mockGetProviderModel.mockResolvedValue(null);

        const res = await createAlias(makeEvent(passthroughBody), ctx, {});

        expect(res.statusCode).toBe(400);
        expect(JSON.parse(res.body).error.code).toBe('PROVIDER_MODEL_NOT_FOUND');
    });

    it('returns 422 for a multi-route alias missing route priorities', async () => {
        const body = {
            ...passthroughBody,
            routes: [
                { target: { providerId: 'bedrock', providerModelId: 'a' } },
                { target: { providerId: 'bedrock', providerModelId: 'b' } },
            ],
        };

        const res = await createAlias(makeEvent(body), ctx, {});

        expect(res.statusCode).toBe(422);
    });

    it('returns 403 when the caller lacks models.aliases:create and is not admin', async () => {
        const unauthorized = {
            tenantId: 't-1',
            userId: 'u-2',
            correlationId: 'c-2',
            isAdmin: false,
            permissions: ['assets:read'],
        } as unknown as RequestContext;

        const res = await createAlias(makeEvent(passthroughBody), unauthorized, {});

        expect(res.statusCode).toBe(403);
        expect(JSON.parse(res.body).error.code).toBe('FORBIDDEN');
        expect(mockPutAlias).not.toHaveBeenCalled();
    });

    // Derived ids. The id is what nodes, agents and templates reference, so it is
    // the slug of the display name — predictable by an author who knows the name —
    // and suffixed on collision rather than replaced by something unguessable.

    it('derives the alias id from the display name when none is sent', async () => {
        const { aliasId: _omitted, ...body } = passthroughBody;
        const res = await createAlias(makeEvent({ ...body, displayName: 'Fast Chat (EU)' }), ctx, {});

        expect(res.statusCode).toBe(201);
        expect(JSON.parse(res.body).data.aliasId).toBe('fast-chat-eu');
        expect(mockPutAlias.mock.calls[0][0].aliasId).toBe('fast-chat-eu');
        expect(mockPublishEvent).toHaveBeenCalledWith(expect.objectContaining({ aliasId: 'fast-chat-eu' }));
    });

    it('suffixes a derived id that is already taken instead of returning 409', async () => {
        mockGetAlias.mockImplementation(async (_tenant: string, id: string) =>
            id === 'fast-chat' ? { aliasId: 'fast-chat' } : null,
        );
        const { aliasId: _omitted, ...body } = passthroughBody;
        const res = await createAlias(makeEvent({ ...body, displayName: 'Fast Chat' }), ctx, {});

        expect(res.statusCode).toBe(201);
        expect(JSON.parse(res.body).data.aliasId).toBe('fast-chat-2');
    });

    it('treats a blank alias id as absent and derives one', async () => {
    const res = await createAlias(
      makeEvent({ ...passthroughBody, aliasId: '  ', displayName: 'Blank Id' }),
      ctx,
      {},
    );
    expect(res.statusCode).toBe(201);
    expect(JSON.parse(res.body).data.aliasId).toBe('blank-id');
  });

  it('keeps an explicit alias id verbatim', async () => {
        const res = await createAlias(
            makeEvent({ ...passthroughBody, aliasId: 'pinned-handle', displayName: 'Something Else' }),
            ctx,
            {},
        );

        expect(res.statusCode).toBe(201);
        expect(JSON.parse(res.body).data.aliasId).toBe('pinned-handle');
    });
});

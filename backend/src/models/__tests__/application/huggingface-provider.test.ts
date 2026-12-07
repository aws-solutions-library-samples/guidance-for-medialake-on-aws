/**
 * Hugging Face provider onboarding.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import type { Provider } from '../../domain/models.js';
import {
    billingHeaders,
    billToKind,
    evaluateWhoAmI,
    huggingFaceSettingsIssues,
    redactHuggingFaceTokens,
    type WhoAmI,
} from '../../domain/huggingface.js';
import { assertTokenHost, whoAmI, WHOAMI_URL } from '../../infra/huggingface-hub.js';
import { checkHuggingFaceToken } from '../../application/huggingface-token-check.js';

const TOKEN = 'hf_' + 'Ab12Cd34Ef'.repeat(3) + 'xyz';

const mockGetProvider = vi.fn();
const mockPutProvider = vi.fn();
const mockUpdateProvider = vi.fn();
const mockPublishEvent = vi.fn();
const mockGetIntegration = vi.fn();
const mockResolveCredentials = vi.fn();
const mockWhoAmI = vi.fn();

vi.mock('../../infra/catalog-repository.js', () => ({
    getProvider: (...a: unknown[]) => mockGetProvider(...a),
    putProvider: (...a: unknown[]) => mockPutProvider(...a),
    updateProvider: (...a: unknown[]) => mockUpdateProvider(...a),
}));
vi.mock('../../infra/event-publisher.js', () => ({
    publishEvent: (...a: unknown[]) => mockPublishEvent(...a),
}));
vi.mock('../../infra/integration-client.js', () => ({
    getIntegration: (...a: unknown[]) => mockGetIntegration(...a),
    resolveProviderCredentials: (...a: unknown[]) => mockResolveCredentials(...a),
}));
vi.mock('../../infra/huggingface-hub.js', async (importOriginal) => {
    const real = await importOriginal<typeof import('../../infra/huggingface-hub.js')>();
    return { ...real, whoAmI: (...a: unknown[]) => mockWhoAmI(...a) };
});

const { createProvider } = await import('../../api/routes/create-provider.js');
const { updateProvider } = await import('../../api/routes/update-provider.js');
const { getHuggingFaceSettings } = await import('../../api/routes/get-huggingface-settings.js');
const { HUGGINGFACE_CATALOG, recommendedDownstreams } = await import('../../domain/huggingface-catalog.js');

const ctx = { tenantId: 't1', userId: 'admin', correlationId: 'c' } as RequestContext;

function event(body: unknown): APIGatewayProxyEvent {
    return { body: JSON.stringify(body) } as APIGatewayProxyEvent;
}

function fineGrained(overrides: Partial<WhoAmI> = {}, global = ['inference.serverless.write']): WhoAmI {
    return {
        name: 'someone',
        orgs: [{ name: 'acme' }],
        auth: { accessToken: { role: 'fineGrained', fineGrained: { global, scoped: [] } } },
        ...overrides,
    };
}

function hfProvider(config: Provider['config']): Provider {
    return {
        providerId: 'huggingface',
        tenantId: 't1',
        displayName: 'Hugging Face',
        type: 'huggingface',
        status: 'active',
        credentialRef: 'integration/hf',
        config,
        healthBand: 'unknown',
        lastHealthCheck: null,
        lastSyncedAt: null,
        modelCount: 0,
        autoPopulated: false,
        createdBy: 'admin',
        createdAt: '2026-11-10T00:00:00.000Z',
        updatedAt: '2026-11-10T00:00:00.000Z',
        version: 1,
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    mockGetIntegration.mockResolvedValue({ status: 'active', type: 'inference_provider', provider: 'huggingface' });
    mockResolveCredentials.mockResolvedValue({ credentials: { apiKey: TOKEN } });
    mockWhoAmI.mockResolvedValue(fineGrained());
    mockGetProvider.mockResolvedValue(null);
    mockUpdateProvider.mockImplementation(async (_t, _p, u) => u);
});

// ── domain ────────────────────────────────────────────────────────────

describe('Hugging Face settings rules', () => {
    const base = { allowedDownstream: [], allowedModels: [], billingMode: 'personal' as const };

    it('accepts the defaults: nothing allowed, personal billing', () => {
        expect(huggingFaceSettingsIssues(base)).toEqual([]);
    });

    it('refuses a model id with a routing-policy suffix', () => {
        const issues = huggingFaceSettingsIssues({ ...base, allowedModels: ['black-forest-labs/FLUX.1-schnell:fastest'] });
        expect(issues.map((i) => i.field)).toEqual(['allowedModels.0']);
    });

    it('refuses malformed and duplicate downstreams', () => {
        const issues = huggingFaceSettingsIssues({ ...base, allowedDownstream: ['fal-ai', 'fal-ai', 'Fal AI'] });
        expect(issues.map((i) => i.field)).toEqual(['allowedDownstream.1', 'allowedDownstream.2']);
    });

    it('needs billTo in organization mode and forbids it otherwise', () => {
        expect(huggingFaceSettingsIssues({ ...base, billingMode: 'organization' })[0].field).toBe('billTo');
        expect(huggingFaceSettingsIssues({ ...base, billTo: 'acme' })[0].field).toBe('billTo');
        expect(huggingFaceSettingsIssues({ ...base, billingMode: 'organization', billTo: 'acme' })).toEqual([]);
    });

    it('tells an organization name from a resource-group id', () => {
        expect(billToKind('acme-labs')).toBe('organization');
        expect(billToKind('64f0c2d9e4b0a1b2c3d4e5f6')).toBe('resource-group');
        expect(billToKind('not ok!')).toBeNull();
    });

    it('sends X-HF-Bill-To only in organization mode', () => {
        expect(billingHeaders({ billingMode: 'personal' })).toEqual({});
        expect(billingHeaders({ billingMode: 'organization', billTo: 'acme' })).toEqual({ 'X-HF-Bill-To': 'acme' });
    });

    it('redacts tokens and leaves names like hf_inference', () => {
        expect(redactHuggingFaceTokens(`bad ${TOKEN} via hf_inference`)).toBe('bad hf_[REDACTED] via hf_inference');
    });
});

describe('whoami-v2 evaluation', () => {
    const personal = { billingMode: 'personal' as const };

    it('accepts a fine-grained token with the Inference Providers permission', () => {
        const check = evaluateWhoAmI(fineGrained(), personal);
        expect(check).toMatchObject({ ok: true, tokenRole: 'fineGrained', inferencePermission: true, orgMember: null });
    });

    it('refuses a classic write token even though it could call the router', () => {
        const check = evaluateWhoAmI({ auth: { accessToken: { role: 'write', fineGrained: null } } }, personal);
        expect(check.ok).toBe(false);
        expect(check.reason).toMatch(/fine-grained/);
    });

    it('refuses a fine-grained token without the permission', () => {
        expect(evaluateWhoAmI(fineGrained({}, ['repo.content.read']), personal).reason).toMatch(/Inference Providers/);
    });

    it('checks organization membership for an org name', () => {
        const org = { billingMode: 'organization' as const, billTo: 'other-org' };
        expect(evaluateWhoAmI(fineGrained(), org)).toMatchObject({ ok: false, orgMember: false });
        expect(evaluateWhoAmI(fineGrained(), { ...org, billTo: 'acme' })).toMatchObject({ ok: true, orgMember: true });
    });

    it('accepts the permission scoped to the billed organization', () => {
        const who = fineGrained({}, []);
        who.auth!.accessToken!.fineGrained!.scoped = [
            { entity: { type: 'org', name: 'acme' }, permissions: ['inference.serverless.write'] },
        ];
        expect(evaluateWhoAmI(who, { billingMode: 'organization', billTo: 'acme' }).ok).toBe(true);
        expect(evaluateWhoAmI(who, personal).ok).toBe(false);
    });

    it("accepts the permission scoped to the token's own user in personal mode (the Hub's shape)", () => {
        // The shape whoami-v2 returned for a real personal fine-grained token (2026-11-10).
        const who = {
            name: 'someone',
            orgs: [],
            auth: {
                accessToken: {
                    role: 'fineGrained',
                    fineGrained: {
                        global: ['discussion.write', 'post.write'],
                        scoped: [
                            {
                                entity: { type: 'user', name: 'someone' },
                                permissions: ['repo.content.read', 'inference.serverless.write'],
                            },
                        ],
                    },
                },
            },
        };
        expect(evaluateWhoAmI(who, personal)).toMatchObject({ ok: true, inferencePermission: true });
        // Another user's scope does not count, and a user scope does not pay for an org.
        const other = { ...who, name: 'someone-else' };
        expect(evaluateWhoAmI(other, personal).ok).toBe(false);
        expect(
            evaluateWhoAmI({ ...who, orgs: [{ name: 'acme' }] }, { billingMode: 'organization', billTo: 'acme' }).ok,
        ).toBe(false);
        // Not a member: the reason names membership, not the permission.
        expect(evaluateWhoAmI(who, { billingMode: 'organization', billTo: 'acme' }).reason).toMatch(/not a member/);
    });

    it('passes a resource-group id on format alone', () => {
        const check = evaluateWhoAmI(fineGrained(), { billingMode: 'organization', billTo: '64f0c2d9e4b0a1b2c3d4e5f6' });
        expect(check).toMatchObject({ ok: true, orgMember: null });
    });
});

describe('whoami-v2 client', () => {
    it('sends the token only to https://huggingface.co', () => {
        expect(() => assertTokenHost(WHOAMI_URL, 'huggingface.co')).not.toThrow();
        expect(() => assertTokenHost('http://huggingface.co/api/whoami-v2', 'huggingface.co')).toThrow();
        expect(() => assertTokenHost('https://huggingface.co.evil.test/x', 'huggingface.co')).toThrow();
        expect(() => assertTokenHost('https://huggingface.co:8443/x', 'huggingface.co')).toThrow();
    });

    it('answers a 401 as null and never puts the token in an error', async () => {
        const fake401 = vi.fn().mockResolvedValue(new Response('{}', { status: 401 }));
        const real = await vi.importActual<typeof import('../../infra/huggingface-hub.js')>('../../infra/huggingface-hub.js');
        await expect(real.whoAmI(TOKEN, fake401 as unknown as typeof fetch)).resolves.toBeNull();
        expect(fake401.mock.calls[0][0]).toBe('https://huggingface.co/api/whoami-v2');
        const failing = vi.fn().mockRejectedValue(new Error(`socket closed for ${TOKEN}`));
        await expect(real.whoAmI(TOKEN, failing as unknown as typeof fetch)).rejects.toThrow(/hf_\[REDACTED\]/);
        await expect(real.whoAmI(TOKEN, failing as unknown as typeof fetch)).rejects.not.toThrow(TOKEN);
    });

    it('does not follow redirects', async () => {
        const f = vi.fn().mockResolvedValue(new Response('{}', { status: 200 }));
        const real = await vi.importActual<typeof import('../../infra/huggingface-hub.js')>('../../infra/huggingface-hub.js');
        await real.whoAmI(TOKEN, f as unknown as typeof fetch);
        expect(f.mock.calls[0][1]).toMatchObject({ redirect: 'error' });
    });

    it('is the function the token check uses', () => {
        expect(typeof whoAmI).toBe('function');
    });
});

describe('token check', () => {
    const deps = (token: string | undefined, who: WhoAmI | null | Error) => ({
        resolveToken: async () => token,
        whoAmI: async () => {
            if (who instanceof Error) throw who;
            return who;
        },
        now: () => new Date('2026-11-10T12:00:00Z'),
    });

    it('refuses a stored credential that is not an HF token without calling the Hub', async () => {
        const out = await checkHuggingFaceToken('r', 't', { billingMode: 'personal' }, deps('sk-123', fineGrained()));
        expect(out).toMatchObject({ kind: 'checked', check: { ok: false } });
    });

    it('reports a Hub outage as unverified, not as a refusal', async () => {
        const out = await checkHuggingFaceToken('r', 't', { billingMode: 'personal' }, deps(TOKEN, new Error('down')));
        expect(out.kind).toBe('unverified');
    });

    it('stores no token in the outcome', async () => {
        const out = await checkHuggingFaceToken('r', 't', { billingMode: 'personal' }, deps(TOKEN, fineGrained()));
        expect(JSON.stringify(out)).not.toContain(TOKEN);
        expect(out).toMatchObject({ kind: 'checked', check: { ok: true, checkedAt: '2026-11-10T12:00:00.000Z' } });
    });
});

// ── routes ────────────────────────────────────────────────────────────

describe('create a Hugging Face provider', () => {
    const body = { providerId: 'huggingface', displayName: 'Hugging Face', type: 'huggingface', credentialRef: 'integration/hf' };

    it('stores empty allowlists, personal billing and the token check outcome', async () => {
        const res = await createProvider(event(body), ctx, {});
        expect(res.statusCode).toBe(201);
        const saved = mockPutProvider.mock.calls[0][0] as Provider;
        expect(saved.config.huggingface).toMatchObject({
            allowedDownstream: [],
            allowedModels: [],
            billingMode: 'personal',
            tokenCheck: { ok: true, tokenRole: 'fineGrained' },
        });
        expect(JSON.stringify(saved)).not.toContain(TOKEN);
    });

    it('refuses a token the Hub says lacks the permission, and saves nothing', async () => {
        mockWhoAmI.mockResolvedValue(fineGrained({}, []));
        const res = await createProvider(event(body), ctx, {});
        expect(res.statusCode).toBe(422);
        expect(JSON.parse(res.body).error.code).toBe('PROVIDER_AUTH_FAILED');
        expect(mockPutProvider).not.toHaveBeenCalled();
    });

    it('refuses with 503 when the Hub cannot be reached, and saves nothing', async () => {
        mockWhoAmI.mockRejectedValue(new Error('timeout'));
        const res = await createProvider(event(body), ctx, {});
        expect(res.statusCode).toBe(503);
        expect(mockPutProvider).not.toHaveBeenCalled();
    });

    it('refuses invalid settings before calling the Hub', async () => {
        const res = await createProvider(
            event({ ...body, config: { huggingface: { billingMode: 'organization' } } }),
            ctx,
            {},
        );
        expect(res.statusCode).toBe(422);
        expect(mockWhoAmI).not.toHaveBeenCalled();
    });

    it('refuses Hugging Face settings on another provider type', async () => {
        mockGetIntegration.mockResolvedValue({ status: 'active', type: 'inference_provider', provider: 'fal' });
        const res = await createProvider(
            event({ providerId: 'fal', displayName: 'Fal', type: 'fal', credentialRef: 'integration/fal', config: { huggingface: {} } }),
            ctx,
            {},
        );
        expect(res.statusCode).toBe(422);
    });
});

describe('update a Hugging Face provider', () => {
    const stored = hfProvider({
        autoSyncModels: true,
        region: 'eu-west-1',
        huggingface: {
            allowedDownstream: ['fal-ai'],
            allowedModels: [],
            billingMode: 'personal',
            tokenCheck: {
                checkedAt: '2026-11-10T00:00:00.000Z',
                ok: true,
                tokenRole: 'fineGrained',
                inferencePermission: true,
                orgMember: null,
                reason: null,
            },
        },
    });

    beforeEach(() => mockGetProvider.mockResolvedValue(stored));

    it('changes the downstream allowlist without a token check and audits both sides', async () => {
        const res = await updateProvider(
            event({ config: { huggingface: { allowedDownstream: ['fal-ai', 'deepinfra'] } } }),
            ctx,
            { providerId: 'huggingface' },
        );
        expect(res.statusCode).toBe(200);
        expect(mockWhoAmI).not.toHaveBeenCalled();
        const updates = mockUpdateProvider.mock.calls[0][2];
        expect(updates.config).toMatchObject({
            autoSyncModels: true,
            region: 'eu-west-1',
            huggingface: { allowedDownstream: ['fal-ai', 'deepinfra'], billingMode: 'personal' },
        });
        const changes = mockPublishEvent.mock.calls[0][0].changes;
        expect(changes.huggingface.before.allowedDownstream).toEqual(['fal-ai']);
        expect(changes.huggingface.after.allowedDownstream).toEqual(['fal-ai', 'deepinfra']);
        expect(changes.huggingface.after).not.toHaveProperty('tokenCheck');
    });

    it('re-checks the token when billing changes, and refuses a non-member organization', async () => {
        const res = await updateProvider(
            event({ config: { huggingface: { billingMode: 'organization', billTo: 'not-mine' } } }),
            ctx,
            { providerId: 'huggingface' },
        );
        expect(mockWhoAmI).toHaveBeenCalledTimes(1);
        expect(res.statusCode).toBe(422);
        expect(mockUpdateProvider).not.toHaveBeenCalled();
    });

    it('drops billTo when switching back to personal billing', async () => {
        mockGetProvider.mockResolvedValue(
            hfProvider({
                autoSyncModels: false,
                huggingface: { allowedDownstream: [], allowedModels: [], billingMode: 'organization', billTo: 'acme' },
            }),
        );
        const res = await updateProvider(event({ config: { huggingface: { billingMode: 'personal' } } }), ctx, {
            providerId: 'huggingface',
        });
        expect(res.statusCode).toBe(200);
        expect(mockUpdateProvider.mock.calls[0][2].config.huggingface).not.toHaveProperty('billTo');
    });

    it('re-checks the token when the credential changes and keeps the settings', async () => {
        const res = await updateProvider(event({ credentialRef: 'integration/hf-2' }), ctx, { providerId: 'huggingface' });
        expect(res.statusCode).toBe(200);
        expect(mockWhoAmI).toHaveBeenCalledTimes(1);
        expect(mockUpdateProvider.mock.calls[0][2].config.huggingface.allowedDownstream).toEqual(['fal-ai']);
    });
});


// ── data posture and the recommendation ──

describe('data posture', () => {
    const stored = hfProvider({
        autoSyncModels: false,
        huggingface: { allowedDownstream: [], allowedModels: [], billingMode: 'personal' },
    });
    beforeEach(() => mockGetProvider.mockResolvedValue(stored));
    const patch = (huggingface: Record<string, unknown>) =>
        updateProvider(event({ config: { huggingface } }), ctx, { providerId: 'huggingface' });

    it('refuses a downstream whose posture is unknown until it is accepted', async () => {
        const refused = await patch({ allowedDownstream: ['replicate'] });
        expect(refused.statusCode).toBe(422);
        expect(JSON.stringify(JSON.parse(refused.body))).toMatch(/Replicate, LLC.*trainsOnInput: unknown/);

        const accepted = await patch({ allowedDownstream: ['replicate'], acceptPosture: ['replicate'] });
        expect(accepted.statusCode).toBe(200);
        const saved = mockUpdateProvider.mock.calls[0][2].config.huggingface;
        expect(saved.postureAcceptances.replicate).toMatchObject({ acceptedBy: 'admin', trainsOnInput: 'unknown' });
        // The acceptance is audited with the rest of the settings.
        expect(mockPublishEvent.mock.calls[0][0].changes.huggingface.after.postureAcceptances).toHaveProperty('replicate');
    });

    it('refuses a downstream the catalog does not list unless accepted', async () => {
        expect((await patch({ allowedDownstream: ['nscale'] })).statusCode).toBe(422);
    });

    it('allows a trainsOnInput: false downstream without an acceptance', async () => {
        expect((await patch({ allowedDownstream: ['deepinfra', 'hf-inference'] })).statusCode).toBe(200);
    });

    it('an acceptance of an older posture no longer counts', async () => {
        mockGetProvider.mockResolvedValue(
            hfProvider({
                autoSyncModels: false,
                huggingface: {
                    allowedDownstream: [],
                    allowedModels: [],
                    billingMode: 'personal',
                    postureAcceptances: {
                        wavespeed: { acceptedBy: 'x', acceptedAt: '2026-01-01T00:00:00Z', trainsOnInput: 'true' },
                    },
                },
            }),
        );
        expect((await patch({ allowedDownstream: ['wavespeed'] })).statusCode).toBe(422);
    });
});

describe('Use recommended', () => {
    const stored = hfProvider({
        autoSyncModels: false,
        huggingface: { allowedDownstream: ['hf-inference'], allowedModels: [], billingMode: 'personal' },
    });
    beforeEach(() => mockGetProvider.mockResolvedValue(stored));
    const version = HUGGINGFACE_CATALOG.recommendedDownstream.version;

    it('adds the recommended downstreams, keeps the existing ones and records the version', async () => {
        const res = await updateProvider(
            event({ config: { huggingface: { useRecommended: version, acceptPosture: ['replicate'] } } }),
            ctx,
            { providerId: 'huggingface' },
        );
        expect(res.statusCode).toBe(200);
        const saved = mockUpdateProvider.mock.calls[0][2].config.huggingface;
        expect(saved.allowedDownstream).toEqual(['hf-inference', ...recommendedDownstreams()]);
        expect(saved.recommendationVersion).toBe(version);
    });

    it('needs the unknown-posture recommended downstream accepted explicitly', async () => {
        const res = await updateProvider(event({ config: { huggingface: { useRecommended: version } } }), ctx, {
            providerId: 'huggingface',
        });
        expect(res.statusCode).toBe(422);
    });

    it('refuses a recommendation version that is not current', async () => {
        const res = await updateProvider(
            event({ config: { huggingface: { useRecommended: version + 1, acceptPosture: ['replicate'] } } }),
            ctx,
            { providerId: 'huggingface' },
        );
        expect(res.statusCode).toBe(409);
        expect(JSON.parse(res.body).error.code).toBe('RECOMMENDATION_CHANGED');
    });
});

describe('GET /providers/{id}/huggingface', () => {
    it('shows every catalog downstream with its posture and the recommendation', async () => {
        mockGetProvider.mockResolvedValue(
            hfProvider({
                autoSyncModels: false,
                huggingface: {
                    allowedDownstream: ['fal-ai'],
                    allowedModels: [],
                    billingMode: 'personal',
                    recommendationVersion: 0,
                },
            }),
        );
        const res = await getHuggingFaceSettings(event({}), ctx, { providerId: 'huggingface' });
        expect(res.statusCode).toBe(200);
        const body = JSON.parse(res.body).data;
        const fal = body.downstreams.find((d: { id: string }) => d.id === 'fal-ai');
        expect(fal).toMatchObject({ allowed: true, needsAcceptance: false, trainsOnInput: 'false' });
        const replicate = body.downstreams.find((d: { id: string }) => d.id === 'replicate');
        expect(replicate).toMatchObject({ allowed: false, needsAcceptance: true });
        expect(body.recommendation).toMatchObject({ appliedVersion: 0, changedSinceApplied: true });
        expect(body.billingByDownstream).toBe('unknown');
        expect(res.body).not.toContain(TOKEN);
    });

    it('refuses a provider of another type', async () => {
        mockGetProvider.mockResolvedValue({ ...hfProvider({ autoSyncModels: false }), type: 'fal' });
        const res = await getHuggingFaceSettings(event({}), ctx, { providerId: 'fal' });
        expect(res.statusCode).toBe(422);
    });
});

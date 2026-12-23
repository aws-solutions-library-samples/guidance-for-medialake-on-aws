/**
 * POST /models/jobs/{jobId}/save — declare the stamp, then copy.
 *
 * Every declaration happens before any byte lands, so a refusal saves nothing
 * rather than leaving some outputs registered with provenance and others not.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { RequestContext } from '@medialake/utilities';

const calls: string[] = [];
const mockGetJob = vi.fn();
const mockDeclare = vi.fn();
const mockSend = vi.fn();
const mockLoadPayload = vi.fn();

process.env.UPLOADS_BUCKET = 'intake-bucket';

vi.mock('../../infra/invocation-repository.js', () => ({
    getJob: (...args: unknown[]) => mockGetJob(...args),
}));
vi.mock('../../infra/job-payload-store.js', () => ({
    loadPayload: (...args: unknown[]) => mockLoadPayload(...args),
}));
vi.mock('../../infra/catalog-repository.js', () => ({
    getProviderModel: vi.fn(async () => ({
        modelName: 'Higgsfield SOUL V2',
        // The model's vendor — NOT what the provider snapshot should say.
        providerName: 'Higgsfield AI Inc.',
    })),
    getProvider: vi.fn(async () => ({ providerId: 'higgsfield', displayName: 'Higgsfield' })),
}));
vi.mock('../../infra/assets-client.js', () => {
    class ProvenanceDeclarationError extends Error {
        constructor(
            message: string,
            readonly status: number,
        ) {
            super(message);
        }
    }
    return {
        ProvenanceDeclarationError,
        declareProvenance: (...args: unknown[]) => mockDeclare(...args),
    };
});
vi.mock('@aws-sdk/client-s3', () => ({
    S3Client: class {
        send = (...args: unknown[]) => mockSend(...args);
    },
    CopyObjectCommand: class {
        constructor(readonly input: Record<string, unknown>) {}
    },
}));
vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        warn = vi.fn();
        error = vi.fn();
        info = vi.fn();
    },
}));

const { saveGeneratedMedia } = await import('../../api/routes/save-generated-media.js');
const { managedIntakeRootId } = await import('../../domain/intake-root.js');
const { ProvenanceDeclarationError } = await import('../../infra/assets-client.js');

const ctx = {
    tenantId: 't-1',
    userId: 'u-1',
    correlationId: 'c-1',
} as RequestContext;

function job(extra: Record<string, unknown> = {}) {
    return {
        tenantId: 't-1',
        jobId: 'j-1',
        status: 'succeeded',
        invocationType: 'image_generation',
        logicalModelId: 'higgsfield-soul-v2',
        provider: 'higgsfield',
        providerModelId: 'higgsfield-ai/soul/v2/standard',
        requestPayload: {
            prompt: 'a lighthouse keeper',
            config: { size: '768x1024' },
        },
        timing: {
            queuedAt: 't0',
            startedAt: 't1',
            completedAt: '2026-10-03T20:30:00Z',
        },
        mediaOutputs: [
            { s3Bucket: 'gen', s3Key: 'out/0-image-0.png', contentType: 'image/png' },
            { s3Bucket: 'gen', s3Key: 'out/0-image-1.png', contentType: 'image/png' },
        ],
        ...extra,
    };
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
const event = (body: Record<string, unknown>): any => ({
    body: JSON.stringify(body),
});

beforeEach(() => {
    calls.length = 0;
    mockGetJob.mockReset();
    mockDeclare.mockReset().mockImplementation(async (p: { storageUri: string }) => {
        calls.push(`declare ${p.storageUri}`);
    });
    mockSend.mockReset().mockImplementation(async (cmd: { input: { Key: string } }) => {
        calls.push(`copy ${cmd.input.Key}`);
    });
    mockLoadPayload.mockReset();
});

describe('save declares provenance before copying', () => {
    it('declares every output, then copies them, with the full stamp', async () => {
        mockGetJob.mockResolvedValue(job());
        const res = await saveGeneratedMedia(event({ intent: 'new_asset', owner: 'shared' }), ctx, {
            jobId: 'j-1',
        });
        expect(res.statusCode).toBeLessThan(300);
        expect(calls.map((c) => c.split(' ')[0])).toEqual(['declare', 'declare', 'copy', 'copy']);
        const [first] = mockDeclare.mock.calls[0] as [Record<string, any>];
        expect(first.tenantId).toBe('t-1');
        expect(first.storageUri.startsWith('s3://intake-bucket/')).toBe(true);
        const contribution = first.producedBy.contributions[0];
        expect(contribution.model.nameAtWrite).toBe('Higgsfield SOUL V2');
        expect(contribution.provider).toEqual({
            kind: 'provider',
            id: 'higgsfield',
            nameAtWrite: 'Higgsfield',
        });
        expect(contribution.inlinePrompt.text).toBe('a lighthouse keeper');
        expect(contribution.parameters).toEqual({ size: '768x1024' });
        expect(first.producedBy.savedBy).toBe('u-1');
    });

    it('reports each saved object with the storage root the asset service knows it by', async () => {
        mockGetJob.mockResolvedValue(job());
        const res = await saveGeneratedMedia(event({ intent: 'new_asset', owner: 'shared' }), ctx, {
            jobId: 'j-1',
        });
        const { saved } = JSON.parse(res.body as string).data as {
            saved: Array<{ bucket: string; key: string; rootId: string }>;
        };
        expect(saved).toHaveLength(2);
        for (const location of saved) {
            expect(location.bucket).toBe('intake-bucket');
            expect(location.rootId).toBe(managedIntakeRootId('t-1', 'intake-bucket'));
        }
    });

    it('copies nothing when the owner refuses the declaration', async () => {
        mockGetJob.mockResolvedValue(job());
        mockDeclare.mockImplementationOnce(async () => {
            throw new ProvenanceDeclarationError('refused', 403);
        });
        const res = await saveGeneratedMedia(event({ intent: 'new_asset', owner: 'shared' }), ctx, {
            jobId: 'j-1',
        });
        expect(res.statusCode).toBe(502);
        expect(JSON.parse(res.body ?? '{}').error.code).toBe('PROVENANCE_DECLARATION_FAILED');
        expect(mockSend).not.toHaveBeenCalled();
    });

    it('reads an offloaded request payload so the prompt is not lost', async () => {
        mockGetJob.mockResolvedValue(
            job({ requestPayload: {}, requestRef: { bucket: 'p', key: 'r' } }),
        );
        mockLoadPayload.mockResolvedValue({ prompt: 'from the payload store' });
        await saveGeneratedMedia(event({ intent: 'new_asset', owner: 'shared' }), ctx, {
            jobId: 'j-1',
        });
        const [first] = mockDeclare.mock.calls[0] as [Record<string, any>];
        expect(first.producedBy.contributions[0].inlinePrompt.text).toBe('from the payload store');
    });
});

describe('a save the agent asked for', () => {
    // Decided 2026-11-07 (B): the custom authorizer bound this gateway call to an
    // open run and named its agent; the save forwards those facts as they are.
    const gatewayClaims = {
        principalType: 'service',
        principalId: 'agents-gateway',
        actingService: 'agents-gateway',
        runId: 'run_01JTURN',
        agentId: 'm2_dev_interface_agent',
        agentVersion: '3',
        agentSessionId: 'sess-1',
        runKind: 'chat',
    };

    it('forwards the run its authorizer context verified', async () => {
        mockGetJob.mockResolvedValue(job());
        const gatewayCtx = { ...ctx, rawClaims: gatewayClaims } as unknown as RequestContext;
        await saveGeneratedMedia(
            { body: JSON.stringify({ intent: 'new_asset', owner: 'shared' }) } as never,
            gatewayCtx,
            { jobId: 'j-1' },
        );
        const [first] = mockDeclare.mock.calls[0] as [Record<string, any>];
        expect(first.producedBy.agentRun).toEqual({
            verified: true,
            invocationId: 'run_01JTURN',
            agent: { kind: 'agent', id: 'm2_dev_interface_agent', nameAtWrite: '', version: '3' },
            kind: 'chat',
            principalId: ctx.userId,
            sessionId: 'sess-1',
        });
        expect(first.producedBy.agentInvocationId).toBeUndefined();
    });

    it('names no run for a call that did not come through the gateway', async () => {
        mockGetJob.mockResolvedValue(job());
        await saveGeneratedMedia(
            {
                body: JSON.stringify({ intent: 'new_asset', owner: 'shared' }),
                headers: { 'x-agent-invocation-id': 'inv_forged' },
            } as never,
            { ...ctx, rawClaims: { ...gatewayClaims, actingService: '' } } as never,
            { jobId: 'j-1' },
        );
        const [first] = mockDeclare.mock.calls[0] as [Record<string, any>];
        expect(first.producedBy.agentRun).toBeUndefined();
    });

    it('names no run when the run has no agent', async () => {
        mockGetJob.mockResolvedValue(job());
        await saveGeneratedMedia(
            { body: JSON.stringify({ intent: 'new_asset', owner: 'shared' }) } as never,
            { ...ctx, rawClaims: { ...gatewayClaims, agentId: '' } } as never,
            { jobId: 'j-1' },
        );
        const [first] = mockDeclare.mock.calls[0] as [Record<string, any>];
        expect(first.producedBy.agentRun).toBeUndefined();
    });
});

describe('save sources', () => {
    it('reads only `sourceAssetIds`: a singular `sourceAssetId` names no source', async () => {
        mockGetJob.mockResolvedValue(job());
        const res = await saveGeneratedMedia(
            event({ intent: 'derivative_of', owner: 'shared', sourceAssetId: 'a-1' }),
            ctx,
            { jobId: 'j-1' },
        );
        expect(res.statusCode).toBe(422);
        expect(mockDeclare).not.toHaveBeenCalled();
        expect(mockSend).not.toHaveBeenCalled();
    });

    it('declares a version save as the write\'s intent, and no intent otherwise', async () => {
        mockGetJob.mockResolvedValue(job());
        await saveGeneratedMedia(
            event({
                intent: 'version_of',
                owner: 'shared',
                sourceAssetIds: ['a-1'],
                representationId: 'rep-9',
            }),
            ctx,
            { jobId: 'j-1' },
        );
        const [declared] = mockDeclare.mock.calls[0] as [Record<string, any>];
        expect(declared.intent).toEqual({
            intent: 'version_of',
            assetId: 'a-1',
            representationId: 'rep-9',
        });

        mockDeclare.mockClear();
        await saveGeneratedMedia(event({ intent: 'new_asset', owner: 'shared' }), ctx, {
            jobId: 'j-1',
        });
        const [plain] = mockDeclare.mock.calls[0] as [Record<string, any>];
        expect('intent' in plain).toBe(false);
    });

    it('accepts the plural field for a single-target intent', async () => {
        mockGetJob.mockResolvedValue(job());
        const res = await saveGeneratedMedia(
            event({ intent: 'derivative_of', owner: 'shared', sourceAssetIds: ['a-1'] }),
            ctx,
            { jobId: 'j-1' },
        );
        expect(res.statusCode).toBeLessThan(300);
    });
});

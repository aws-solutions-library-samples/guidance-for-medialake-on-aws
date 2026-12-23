/**
 * Unit tests for GET /models/selectable — the capability-filtered model picker.
 *
 * The behaviour under test is completeness. `capability` is DERIVED from a
 * model's modalities rather than stored, so it cannot be pushed into the
 * DynamoDB query; the route therefore has to consider the whole catalog. It
 * previously read one 500-item page, which silently made every model past the
 * cut unselectable — observed live against a dev environment with 1,394 fal endpoints
 * synced: `capability=transcribe` returned 3 of 12 speech-to-text models and
 * omitted `fal-ai/wizper`, the default model of the transcribe-audio node.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import type { APIGatewayProxyEvent } from 'aws-lambda';
import type { RequestContext } from '@medialake/utilities';
import type { ProviderModel } from '../../domain/models.js';

const mockListAliases = vi.fn();
const mockListAllProviderModels = vi.fn();
const mockGetModelPolicy = vi.fn();

vi.mock('../../infra/catalog-repository.js', () => ({
    listAliases: (...args: unknown[]) => mockListAliases(...args),
    listAllProviderModels: (...args: unknown[]) => mockListAllProviderModels(...args),
    getModelPolicy: (...args: unknown[]) => mockGetModelPolicy(...args),
}));

const { selectable } = await import('../../api/routes/selectable.js');

const ctx = { tenantId: 'default', userId: 'u-1' } as unknown as RequestContext;

function event(query: Record<string, string> = {}): APIGatewayProxyEvent {
    return { queryStringParameters: query } as unknown as APIGatewayProxyEvent;
}

/** A speech-to-text provider model as catalog sync stores it. */
function sttModel(providerModelId: string, modelName: string): ProviderModel {
    return {
        providerId: 'fal',
        tenantId: 'default',
        providerModelId,
        modelName,
        providerName: 'fal.ai',
        region: 'us-east-1',
        inputModalities: ['audio'],
        outputModalities: ['text'],
        responseStreamingSupported: true,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: '2026-07-27T02:55:56.140Z',
    } as ProviderModel;
}

/** A text-to-image model — must NOT match capability=transcribe. */
function imageModel(providerModelId: string): ProviderModel {
    return {
        ...sttModel(providerModelId, providerModelId),
        inputModalities: ['text'],
        outputModalities: ['image'],
    } as ProviderModel;
}

function parse(response: { body?: string }) {
    return JSON.parse(response.body ?? '{}') as {
        data?: { items?: Array<Record<string, unknown>> };
    };
}

beforeEach(() => {
    mockListAliases.mockReset();
    mockListAllProviderModels.mockReset();
    mockGetModelPolicy.mockReset();
    mockListAliases.mockResolvedValue({ items: [], cursor: null });
    mockGetModelPolicy.mockResolvedValue(null);
});

describe('GET /models/selectable', () => {
    it('serves syncModalities on embedding models only', async () => {
        const embed = (id: string, extra: Partial<ProviderModel> = {}) =>
            ({
                ...sttModel(id, id),
                providerId: 'bedrock',
                inputModalities: ['text', 'image'],
                outputModalities: ['embedding'],
                ...extra,
            }) as ProviderModel;
        mockListAllProviderModels.mockResolvedValue([
            embed('twelvelabs.marengo-embed-3-0-v1:0'),
            embed('internal-onnx', {
                mediaEmbedding: { kind: 'image' },
            } as unknown as Partial<ProviderModel>),
            sttModel('fal-ai/wizper', 'Wizper'),
        ]);

        const items = parse(await selectable(event(), ctx, {})).data?.items ?? [];
        const byId = Object.fromEntries(items.map((i) => [i.providerModelId as string, i]));

        expect(byId['twelvelabs.marengo-embed-3-0-v1:0']?.syncModalities).toEqual(['text']);
        expect(byId['internal-onnx']?.syncModalities).toEqual(['text', 'image']);
        expect(byId['fal-ai/wizper']).not.toHaveProperty('syncModalities');
    });

    it('reads the WHOLE catalog, not a bounded page', async () => {
        // The regression: any per-call cap makes models past it unselectable
        // with nothing to signal they exist.
        mockListAllProviderModels.mockResolvedValue([sttModel('fal-ai/wizper', 'Wizper')]);

        await selectable(event({ capability: 'transcribe' }), ctx, {});

        expect(mockListAllProviderModels).toHaveBeenCalledWith('default');
        // No numeric limit argument may be passed — that was the bug.
        expect(mockListAllProviderModels.mock.calls[0]).toHaveLength(1);
    });

    it('surfaces a transcribe model that sorts past the old 500-item page', async () => {
        // 600 image models sort ahead of `fal-ai/wizper` in SK order, exactly the
        // shape that hid it live.
        const catalog = [
            ...Array.from({ length: 600 }, (_, i) => imageModel(`fal-ai/aaa-image-${i}`)),
            sttModel('fal-ai/wizper', 'Wizper (Whisper v3 -- fal.ai edition)'),
        ];
        mockListAllProviderModels.mockResolvedValue(catalog);

        const items = parse(await selectable(event({ capability: 'transcribe' }), ctx, {})).data
            ?.items;

        expect(items).toHaveLength(1);
        expect(items?.[0]).toMatchObject({
            kind: 'providerModel',
            providerId: 'fal',
            providerModelId: 'fal-ai/wizper',
            displayName: 'Wizper (Whisper v3 -- fal.ai edition)',
        });
    });

    it('returns every speech-to-text model, not just the first few', async () => {
        const ids = [
            'fal-ai/cohere-transcribe',
            'fal-ai/elevenlabs/speech-to-text',
            'fal-ai/elevenlabs/speech-to-text/scribe-v2',
            'fal-ai/speech-to-text',
            'fal-ai/wizper',
            'nvidia/nemotron-asr-multilingual/asr',
        ];
        mockListAllProviderModels.mockResolvedValue(ids.map((id) => sttModel(id, id)));

        const items = parse(await selectable(event({ capability: 'transcribe' }), ctx, {})).data
            ?.items;

        expect(items?.map((i) => i.providerModelId)).toEqual(ids);
    });

    it('reports the derived capabilities on each item', async () => {
        mockListAllProviderModels.mockResolvedValue([sttModel('fal-ai/wizper', 'Wizper')]);

        const items = parse(await selectable(event({ capability: 'transcribe' }), ctx, {})).data
            ?.items;

        // audio-in/text-out earns `transcribe` and NOT `chat`: a Whisper variant
        // cannot accept a prompt, and claiming otherwise put all 14 speech-in
        // models into the chat picker alongside the real LLMs.
        expect(items?.[0].capabilities).toEqual(['transcribe']);
    });

    it('excludes models whose modalities do not match the capability', async () => {
        mockListAllProviderModels.mockResolvedValue([
            sttModel('fal-ai/wizper', 'Wizper'),
            imageModel('fal-ai/flux'),
        ]);

        const items = parse(await selectable(event({ capability: 'transcribe' }), ctx, {})).data
            ?.items;

        expect(items?.map((i) => i.providerModelId)).toEqual(['fal-ai/wizper']);
    });

    it('returns the full union when no capability is given', async () => {
        mockListAllProviderModels.mockResolvedValue([
            sttModel('fal-ai/wizper', 'Wizper'),
            imageModel('fal-ai/flux'),
        ]);

        const items = parse(await selectable(event(), ctx, {})).data?.items;

        expect(items).toHaveLength(2);
    });

    it('includes capability-matching aliases alongside provider models', async () => {
        mockListAliases.mockResolvedValue({
            items: [
                {
                    aliasId: 'default-transcribe',
                    displayName: 'Default transcription',
                    capability: 'transcribe',
                    routes: [{}],
                    enabled: true,
                },
                {
                    aliasId: 'default-chat',
                    displayName: 'Default chat',
                    capability: 'chat',
                    routes: [{}],
                    enabled: true,
                },
            ],
            cursor: null,
        });
        mockListAllProviderModels.mockResolvedValue([sttModel('fal-ai/wizper', 'Wizper')]);

        const items = parse(await selectable(event({ capability: 'transcribe' }), ctx, {})).data
            ?.items;

        expect(items?.map((i) => i.aliasId ?? i.providerModelId)).toEqual([
            'default-transcribe',
            'fal-ai/wizper',
        ]);
    });

    it('rejects an unknown capability rather than silently returning everything', async () => {
        const response = await selectable(event({ capability: 'not-a-capability' }), ctx, {});
        expect(response.statusCode).toBe(422);
    });
    describe('policy annotation', () => {
        it('marks every model allowed when the tenant has no policy', async () => {
            mockListAllProviderModels.mockResolvedValue([sttModel('fal-ai/wizper', 'Wizper')]);

            const items = parse(await selectable(event(), ctx, {})).data?.items;

            expect(items?.[0].allowedByPolicy).toBe(true);
        });

        it('keeps a disallowed model in the list but flags it, rather than hiding it', async () => {
            mockGetModelPolicy.mockResolvedValue({
                tenantId: 'default',
                mode: 'allowlist',
                allowedModels: ['fal/fal-ai/wizper'],
                blockedModels: [],
                allowCustomModels: true,
                updatedBy: 'u-1',
                updatedAt: '2026-09-01T00:00:00.000Z',
            });
            mockListAllProviderModels.mockResolvedValue([
                sttModel('fal-ai/wizper', 'Wizper'),
                sttModel('fal-ai/speech-to-text', 'Generic STT'),
            ]);

            const items = parse(await selectable(event({ capability: 'transcribe' }), ctx, {}))
                .data?.items;

            // Both present — a policy refusal must be visible, not indistinguishable
            // from a model that was never synced.
            expect(items?.map((i) => [i.providerModelId, i.allowedByPolicy])).toEqual([
                ['fal-ai/wizper', true],
                ['fal-ai/speech-to-text', false],
            ]);
        });

        it('flags training-eligible models as disallowed under the default policy', async () => {
            mockListAllProviderModels.mockResolvedValue([
                { ...sttModel('fal-ai/wizper', 'Wizper'), trainsOnInput: true } as ProviderModel,
            ]);

            const items = parse(await selectable(event(), ctx, {})).data?.items;

            expect(items?.[0].allowedByPolicy).toBe(false);
        });
        it('flags every direct provider model when requireNamedAlias is set, but not aliases', async () => {
            mockGetModelPolicy.mockResolvedValue({
                tenantId: 'default',
                mode: 'open',
                allowedModels: [],
                blockedModels: [],
                allowCustomModels: true,
                requireNamedAlias: true,
                updatedBy: 'u-1',
                updatedAt: '2026-09-01T00:00:00.000Z',
            });
            mockListAliases.mockResolvedValue({
                items: [{ aliasId: 'default-transcribe', displayName: 'D', capability: 'transcribe', routes: [{}], enabled: true }],
                cursor: null,
            });
            mockListAllProviderModels.mockResolvedValue([sttModel('fal-ai/wizper', 'Wizper')]);

            const items = parse(await selectable(event({ capability: 'transcribe' }), ctx, {})).data?.items ?? [];

            const alias = items.find((i) => i.kind === 'alias');
            const pm = items.find((i) => i.kind === 'providerModel');
            expect(alias).toBeDefined();
            expect(alias?.allowedByPolicy).toBeUndefined();
            expect(pm?.allowedByPolicy).toBe(false);
        });
    });

    it('keeps a not-invocable model visible with its reason, and leaves others unflagged', async () => {
        mockListAllProviderModels.mockResolvedValue([
            sttModel('scribe_v2', 'Scribe v2'),
            {
                ...sttModel('scribe_v2_realtime', 'Scribe v2 Realtime'),
                unsupportedReason: 'realtime model served only over a WebSocket',
            } as ProviderModel,
        ]);

        const items = parse(await selectable(event({ capability: 'transcribe' }), ctx, {})).data?.items ?? [];
        const byId = new Map(items.map((i) => [i.providerModelId, i]));

        expect(byId.get('scribe_v2_realtime')?.unsupportedReason).toMatch(/WebSocket/);
        expect('unsupportedReason' in (byId.get('scribe_v2') ?? {})).toBe(false);
    });

    it('flags a model the provider account is not entitled to as accessRequired, and only that one', async () => {
        // A third reason a picker disables a model, kept apart from the other two: the
        // fix is a request to the provider and a sync, not a Media Lake release or a
        // policy edit.
        const stem = (providerModelId: string, access?: 'enabled' | 'request_access') =>
            ({
                ...sttModel(providerModelId, providerModelId),
                providerId: 'audioshake',
                inputModalities: ['audio', 'video'],
                outputModalities: ['audio'],
                ...(access ? { access } : {}),
            }) as ProviderModel;
        mockListAllProviderModels.mockResolvedValue([
            stem('music', 'request_access'),
            stem('vocals', 'enabled'),
            stem('bass'),
        ]);

        const items = parse(await selectable(event(), ctx, {})).data?.items ?? [];
        const byId = new Map(items.map((i) => [i.providerModelId, i]));

        expect(byId.get('music')?.accessRequired).toBe(true);
        expect('accessRequired' in (byId.get('vocals') ?? {})).toBe(false);
        expect('accessRequired' in (byId.get('bass') ?? {})).toBe(false);
    });
});

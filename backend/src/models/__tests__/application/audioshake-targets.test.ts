/**
 * Unit tests for application/audioshake-targets.ts.
 *
 * Run over the REAL resolver and policy checker, with only the catalog read stubbed,
 * because the property that matters is that every stem is refused exactly as the
 * referenced model would be: read as its own `audioshake/<id>` row through the same
 * hydration, and judged by the same rules — before a job exists. A stem that slipped
 * through would surface minutes later as a failed AudioShake target, after the task's
 * other targets had been billed.
 *
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ModelPolicy, ProviderModel, ResolvedModel } from '../../domain/models.js';

const getProviderModel = vi.fn();
const getAlias = vi.fn();
vi.mock('../../infra/catalog-repository.js', () => ({
    getProviderModel: (...a: unknown[]) => getProviderModel(...a),
    getAlias: (...a: unknown[]) => getAlias(...a),
}));

const { prepareAudioShakeRequest } = await import('../../application/audioshake-targets.js');
const { resolveModelReference } = await import('../../domain/catalog-resolver.js');
const { ForbiddenError } = await import('../../domain/policy-checker.js');
const {
    InvocationInputError,
    ModelAccessRequiredError,
    ModelNotInvocableError,
    ModelRemovedError,
} = await import('../../application/errors.js');

const ctx = { tenantId: 't-1', userId: 'u-1', correlationId: 'c-1' };
const SEPARATE = { modelVersion: 'unversioned', mode: 'audio-separate' };

function row(id: string, overrides: Partial<ProviderModel> = {}): ProviderModel {
    return {
        providerId: 'audioshake',
        tenantId: 't-1',
        providerModelId: id,
        modelName: id,
        providerName: 'AudioShake',
        region: '',
        inputModalities: ['audio', 'video'],
        outputModalities: ['audio'],
        responseStreamingSupported: false,
        inferenceTypesSupported: ['ASYNC'],
        status: 'active',
        lastSyncedAt: '2026-10-14T00:00:00Z',
        access: 'enabled',
        audioAnalysis: SEPARATE,
        ...overrides,
    };
}

/** The tenant's AudioShake catalog, keyed by model id. */
let catalog: Map<string, ProviderModel>;

function stock(...extra: ProviderModel[]): void {
    const rows = ['vocals', 'drums', 'bass', 'residual', 'multi_voice'].map((id) => row(id));
    catalog = new Map([...rows, ...extra].map((r) => [r.providerModelId, r]));
}

const TRANSCRIPTION = { modelVersion: 'unversioned', mode: 'audio-transcribe' };

beforeEach(() => {
    getProviderModel.mockReset();
    getAlias.mockReset();
    stock();
    getProviderModel.mockImplementation(async (tenantId: string, providerId: string, id: string) =>
        tenantId === 't-1' && providerId === 'audioshake' ? (catalog.get(id) ?? null) : null,
    );
});

/** The referenced model, resolved as the enqueue path resolves it. */
async function referenced(id = 'vocals'): Promise<ResolvedModel> {
    return resolveModelReference(`audioshake/${id}`, ctx);
}

function payload(input: Record<string, unknown>, mode = 'audio-separate') {
    return {
        request: {
            mode,
            input: { audioUri: 's3://bucket/t-1/asset/master.wav', ...input } as {
                audioUri: string;
            } & Record<string, unknown>,
        },
        caller: { sourceService: 'pipeline-node' },
    };
}

async function prepare(
    requestPayload: Record<string, unknown>,
    options: { model?: ResolvedModel; label?: string; policy?: ModelPolicy | null } = {},
) {
    const model = options.model ?? (await referenced());
    getProviderModel.mockClear();
    return prepareAudioShakeRequest({
        ctx,
        model,
        modelLabel: options.label ?? `audioshake/${model.providerModelId}`,
        policy: options.policy ?? null,
        requestPayload,
    });
}

function stemsOf(result: Record<string, unknown>): unknown {
    return (result as { request: { input: { stems: unknown } } }).request.input.stems;
}

function policy(overrides: Partial<ModelPolicy>): ModelPolicy {
    return {
        tenantId: 't-1',
        mode: 'open',
        allowedModels: [],
        blockedModels: [],
        allowCustomModels: false,
        ...overrides,
    } as ModelPolicy;
}

describe('the mode', () => {
    it('must be the catalog row’s, named with both modes', async () => {
        const error = await prepare(payload({}, 'chat')).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(InvocationInputError);
        expect((error as Error).message).toBe(
            "AudioShake model 'audioshake/vocals' is invoked with mode 'audio-separate', " +
                "but the request sent mode 'chat'.",
        );
    });

    it('names the concrete model when the request came through an alias', async () => {
        await expect(
            prepare(payload({}, 'audio-transcribe'), { label: 'audio-separation-default' }),
        ).rejects.toThrow(
            "'audioshake/vocals' (referenced as 'audio-separation-default') is invoked with mode " +
                "'audio-separate', but the request sent mode 'audio-transcribe'",
        );
    });

    it('is refused when the request carries no mode at all', async () => {
        await expect(prepare({ request: { input: {} } })).rejects.toThrow(
            'but the request sent no mode',
        );
    });

    it('is refused whatever was sent when the row names no mode', async () => {
        // A row with no known result contract; equal `undefined`s must not match.
        stock(row('mystery', { audioAnalysis: { modelVersion: 'unversioned' } }));
        const model = await referenced('mystery');
        await expect(prepare({ request: { input: {} } }, { model })).rejects.toThrow(
            /has no Media Lake mode in the catalog/,
        );
    });

    it('leaves a non-separation payload exactly as it was, with no catalog read', async () => {
        stock(row('transcription', { audioAnalysis: TRANSCRIPTION }));
        const model = await referenced('transcription');
        const requestPayload = payload({ language: 'en' }, 'audio-transcribe');

        expect(await prepare(requestPayload, { model })).toBe(requestPayload);
        expect(getProviderModel).not.toHaveBeenCalled();
    });
});

describe('stems on any mode but audio-separate', () => {
    it.each([
        ['diarization', 'audio-diarize'],
        ['music_detection', 'audio-detect-music'],
        ['music_identification', 'audio-identify-music'],
        ['transcription', 'audio-transcribe'],
    ])('are refused for %s (%s), whose task has exactly one target, before any catalog read', async (id, mode) => {
        stock(row(id, { outputModalities: ['metadata'], audioAnalysis: { modelVersion: 'unversioned', mode } }));
        const model = await referenced(id);

        const error = await prepare(payload({ stems: ['vocals'] }, mode), { model }).catch((e: unknown) => e);

        expect(error).toBeInstanceOf(InvocationInputError);
        expect((error as Error).message).toBe(
            `input.stems is an 'audio-separate' option: AudioShake model 'audioshake/${id}' runs ` +
                `mode '${mode}' with exactly one target, the referenced model. Send the request without stems.`,
        );
        expect(getProviderModel).not.toHaveBeenCalled();
    });

    it('pass an analysis payload with no stems, or an empty list, through untouched', async () => {
        stock(row('diarization', { audioAnalysis: { modelVersion: 'unversioned', mode: 'audio-diarize' } }));
        const model = await referenced('diarization');

        for (const requestPayload of [payload({}, 'audio-diarize'), payload({ stems: [] }, 'audio-diarize')]) {
            expect(await prepare(requestPayload, { model })).toBe(requestPayload);
        }
    });

    it('are still judged against the mode first, so a mismatched mode names the mode', async () => {
        stock(row('diarization', { audioAnalysis: { modelVersion: 'unversioned', mode: 'audio-diarize' } }));
        const model = await referenced('diarization');

        await expect(prepare(payload({ stems: ['vocals'] }, 'audio-detect-music'), { model })).rejects.toThrow(
            "is invoked with mode 'audio-diarize', but the request sent mode 'audio-detect-music'",
        );
    });
});

describe('the targets stored on the request', () => {
    it('default to the referenced model alone, with no second read of its row', async () => {
        const result = await prepare(payload({}));
        expect(stemsOf(result)).toEqual([{ id: 'vocals' }]);
        expect(getProviderModel).not.toHaveBeenCalled();
    });

    it('are the stems in object form, options only where given, the rest untouched', async () => {
        const requestPayload = payload({
            stems: [
                'vocals',
                { id: 'drums', residual: true },
                { id: 'multi_voice', numSpeakers: 2 },
                { id: 'bass', residual: false },
            ],
            outputFormat: 'wav',
        });

        const result = await prepare(requestPayload);

        expect(result).toEqual({
            request: {
                mode: 'audio-separate',
                input: {
                    audioUri: 's3://bucket/t-1/asset/master.wav',
                    outputFormat: 'wav',
                    stems: [
                        { id: 'vocals' },
                        { id: 'drums', residual: true },
                        { id: 'multi_voice', numSpeakers: 2 },
                        { id: 'bass', residual: false },
                    ],
                },
            },
            caller: { sourceService: 'pipeline-node' },
        });
        // A copy: the caller's payload is not rewritten in place.
        expect(requestPayload.request.input.stems).toEqual([
            'vocals',
            { id: 'drums', residual: true },
            { id: 'multi_voice', numSpeakers: 2 },
            { id: 'bass', residual: false },
        ]);
    });

    it('read every other stem as its own tenant row, through the resolver', async () => {
        await prepare(payload({ stems: ['vocals', 'drums', 'bass'] }));
        expect(getProviderModel.mock.calls).toEqual([
            ['t-1', 'audioshake', 'drums'],
            ['t-1', 'audioshake', 'bass'],
        ]);
    });

    it('are written onto a bare stored request too', async () => {
        const result = await prepare({ mode: 'audio-separate', input: { stems: ['drums'] } });
        expect(result).toEqual({ mode: 'audio-separate', input: { stems: [{ id: 'drums' }] } });
    });
});

describe('a stem is refused before anything is queued', () => {
    it('when it is not in the tenant’s catalog, naming the first one listed', async () => {
        const error = await prepare(payload({ stems: ['cowbell', 'theremin'] })).catch((e) => e);
        expect(error).toBeInstanceOf(InvocationInputError);
        expect(error.message).toContain(
            "Stem 'cowbell' is not an AudioShake model in this tenant's catalog",
        );
        expect(error.message).toContain("'audioshake/cowbell'");
    });

    it('when its row is removed', async () => {
        stock(row('guitar', { status: 'removed' }));
        await expect(prepare(payload({ stems: ['guitar'] }))).rejects.toThrow(ModelRemovedError);
        await expect(prepare(payload({ stems: ['guitar'] }))).rejects.toThrow(
            "Model 'audioshake/guitar' has been removed",
        );
    });

    it('when Media Lake cannot invoke it', async () => {
        stock(row('smart_mute', { unsupportedReason: 'no documented request contract' }));
        const error = await prepare(payload({ stems: ['vocals', 'smart_mute'] })).catch((e) => e);
        expect(error).toBeInstanceOf(ModelNotInvocableError);
        expect(error.message).toBe(
            "Model 'audioshake/smart_mute' cannot be invoked by this service: " +
                'no documented request contract',
        );
    });

    it('when AudioShake has not entitled the account to it', async () => {
        stock(row('music', { access: 'request_access' }));
        const error = await prepare(payload({ stems: ['vocals', 'music'] })).catch((e) => e);
        expect(error).toBeInstanceOf(ModelAccessRequiredError);
        expect(error).toMatchObject({ code: 'MODEL_ACCESS_REQUIRED', statusCode: 422 });
        expect(error.message).toContain("'audioshake/music' is listed by provider 'audioshake'");
    });

    it('when it is not a separation model', async () => {
        stock(row('transcription', { audioAnalysis: TRANSCRIPTION }));
        await expect(prepare(payload({ stems: ['vocals', 'transcription'] }))).rejects.toThrow(
            "Stem 'transcription' is not a separation model: 'audioshake/transcription' is invoked " +
                "with mode 'audio-transcribe', not 'audio-separate'.",
        );
    });

    it('when the tenant’s policy refuses it, naming the stem and keeping the code', async () => {
        const error = await prepare(payload({ stems: ['vocals', 'drums'] }), {
            policy: policy({ mode: 'blocklist', blockedModels: ['audioshake/drums'] }),
        }).catch((e) => e);
        expect(error).toBeInstanceOf(ForbiddenError);
        expect(error).toMatchObject({ code: 'MODEL_NOT_ALLOWED', statusCode: 403 });
        expect(error.message).toBe(
            "Stem 'drums' is refused by this tenant's model policy: MODEL_NOT_ALLOWED",
        );
    });

    it('when it may train on input and the tenant has not allowed that', async () => {
        stock(row('drums', { trainsOnInput: true }));
        await expect(prepare(payload({ stems: ['drums'] }))).rejects.toMatchObject({
            code: 'MODEL_TRAINS_ON_INPUT',
        });
    });
});

describe('the tenant’s policy on a stem', () => {
    const viaAlias = async () => ({
        ...(await referenced()),
        source: { kind: 'alias' as const, aliasId: 'audio-separation-default', routeIndex: 0 },
    });

    it('judges a stem by the request’s own reference, so alias-only tenants can name stems', async () => {
        // A stem id is not an alias and has none. Judged as a direct reference, every
        // stem would be refused for a tenant that requires aliases.
        const result = await prepare(payload({ stems: ['vocals', 'drums'] }), {
            model: await viaAlias(),
            policy: policy({ requireNamedAlias: true }),
        });
        expect(stemsOf(result)).toEqual([{ id: 'vocals' }, { id: 'drums' }]);
    });

    it('still applies its allowlist to each stem, however the request chose its model', async () => {
        await expect(
            prepare(payload({ stems: ['vocals', 'drums'] }), {
                model: await viaAlias(),
                policy: policy({ mode: 'allowlist', allowedModels: ['audioshake/vocals'] }),
            }),
        ).rejects.toThrow("Stem 'drums' is refused by this tenant's model policy");
    });
});

describe('AudioShake’s own target rules', () => {
    it('refuse numSpeakers on anything but multi_voice, before any catalog read', async () => {
        await expect(
            prepare(payload({ stems: [{ id: 'drums', numSpeakers: 2 }] })),
        ).rejects.toThrow("Stem 'drums' does not take numSpeakers");
        expect(getProviderModel).not.toHaveBeenCalled();

        const result = await prepare(payload({ stems: [{ id: 'multi_voice', numSpeakers: 3 }] }));
        expect(stemsOf(result)).toEqual([{ id: 'multi_voice', numSpeakers: 3 }]);
    });

    it('refuse the residual stem alone — asked for, or as the referenced model', async () => {
        await expect(prepare(payload({ stems: ['residual'] }))).rejects.toThrow(
            /'residual' stem .* needs at least one other stem/,
        );
        await expect(prepare(payload({}), { model: await referenced('residual') })).rejects.toThrow(
            InvocationInputError,
        );

        const result = await prepare(payload({ stems: ['vocals', 'residual'] }));
        expect(stemsOf(result)).toEqual([{ id: 'vocals' }, { id: 'residual' }]);
    });

    it('refuse the residual stem beside a target’s own residual: true', async () => {
        await expect(
            prepare(payload({ stems: [{ id: 'vocals', residual: true }, 'residual'] })),
        ).rejects.toThrow("cannot be combined with residual: true on stem 'vocals'");

        // residual: false is not the flag.
        const unflagged = [{ id: 'vocals', residual: false }, 'residual'];
        const result = await prepare(payload({ stems: unflagged }));
        expect(stemsOf(result)).toEqual([{ id: 'vocals', residual: false }, { id: 'residual' }]);
    });
});

describe('a failed catalog read', () => {
    it('propagates rather than being reported as a stem missing from the catalog', async () => {
        const model = await referenced();
        getProviderModel.mockRejectedValueOnce(new Error('ProvisionedThroughputExceededException'));
        await expect(
            prepareAudioShakeRequest({
                ctx,
                model,
                modelLabel: 'audioshake/vocals',
                policy: null,
                requestPayload: payload({ stems: ['drums'] }),
            }),
        ).rejects.toThrow('ProvisionedThroughputExceededException');
    });
});

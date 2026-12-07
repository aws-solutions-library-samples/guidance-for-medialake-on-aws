/**
 * AudioShake model discovery — the live `GET /models` catalog.
 *
 * Unlike TwelveLabs and ElevenLabs, AudioShake publishes a real list-models API, and
 * an authenticated call answers with THIS account's view of it: each model's
 * `access` (enabled, or gated behind a request to AudioShake) and the account's own
 * `creditsPerMinute`. So the sync trusts the response over the documentation, which
 * disagrees with it in places, and registers EVERY model the
 * account sees, gated ones included: visibility is complete, and each row says why it
 * cannot be invoked when it cannot.
 *
 * A row can be unusable for two reasons, kept apart because each sends an admin to a
 * different fix:
 *
 *   - `access: 'request_access'` — AudioShake has not entitled the account. Fixed in
 *     AudioShake's dashboard, then by re-syncing. An `access` value this parser does
 *     not recognise is read the same way (fail closed).
 *   - `unsupportedReason` — Media Lake cannot call the model yet. Each model reaches
 *     Media Lake through an invocation mode ({@link AUDIOSHAKE_MODEL_MODES}), and the
 *     modes land one phase at a time ({@link AUDIOSHAKE_WIRED_MODES}). A row whose
 *     mode is not wired stays listed and refused, and becomes selectable on the sync
 *     after its mode ships, with no catalog migration.
 *
 * `GET /models` is NOT a credential check. AudioShake documents it as public, and
 * verified live (2026-10-14) it answers an invalid key with HTTP 200 and the
 * default public catalog, exactly as it answers no key. So a revoked or mistyped
 * key would sync "successfully": every row would carry the public defaults instead
 * of this account's access and rates, and every task would then fail with a 401.
 * The sync therefore first makes one free, authenticated read (`GET /tasks`, one
 * record), which answers 401 "Invalid API key" for a bad key, and lists the models
 * only once that succeeds. A rejected key or an unreadable response throws rather
 * than returning an empty list, so the sync reports the problem instead of
 * reconciling every AudioShake row to `removed`.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { z } from 'zod';
import type { ModelAccess, ProviderModel } from '../../domain/models.js';
import { AudioShakeApiError, audioShakeRequest } from '../../infra/audioshake-client.js';

const logger = new Logger({ serviceName: 'catalog-sync-audioshake' });

/** The Media Lake invocation modes AudioShake models are reached through. */
export type AudioShakeMode =
    | 'audio-separate'
    | 'audio-transcribe'
    | 'audio-align'
    | 'audio-diarize'
    | 'audio-detect-music'
    | 'audio-identify-music';

/**
 * Which mode reaches each documented AudioShake model.
 *
 * A table rather than a rule because the result contract — not the output format — is
 * what decides the mode: `diarization` and `music_detection` both answer in JSON, but
 * one is speaker turns and the other music regions. `drum_kit` is listed although the
 * public catalog omits it, so an account that is shown it maps without a release.
 *
 * `smart_mute` is deliberately absent. AudioShake lists it but documents no request
 * contract for it, so there is no mode it could honestly be said to serve.
 */
export const AUDIOSHAKE_MODEL_MODES: Readonly<Record<string, AudioShakeMode>> = Object.freeze({
    vocals: 'audio-separate',
    vocals_lead: 'audio-separate',
    vocals_backing: 'audio-separate',
    instrumental: 'audio-separate',
    drums: 'audio-separate',
    drum_kit: 'audio-separate',
    bass: 'audio-separate',
    guitar: 'audio-separate',
    guitar_electric: 'audio-separate',
    guitar_acoustic: 'audio-separate',
    piano: 'audio-separate',
    keys: 'audio-separate',
    strings: 'audio-separate',
    wind: 'audio-separate',
    other: 'audio-separate',
    'other-x-guitar': 'audio-separate',
    residual: 'audio-separate',
    music: 'audio-separate',
    multi_voice: 'audio-separate',
    speech_denoise: 'audio-separate',
    speech_dereverb: 'audio-separate',
    dialogue: 'audio-separate',
    music_fx: 'audio-separate',
    effects: 'audio-separate',
    music_removal: 'audio-separate',
    transcription: 'audio-transcribe',
    alignment: 'audio-align',
    diarization: 'audio-diarize',
    music_detection: 'audio-detect-music',
    music_identification: 'audio-identify-music',
});

/**
 * The modes whose AudioShake invocation path exists. Separation is
 * invocable: every `audio-separate` row (the stem, speech and post-production models).
 * So are the three analysis modes — diarization, music detection and music
 * identification — whose JSON results the worker normalises into documented blocks.
 * and lyric transcription and alignment, whose output shapes AudioShake does
 * not document but answered with live (2026-10-15); the normalisers read those shapes
 * and refuse anything else. A mode clears the phase gate on the sync after it is added
 * here.
 */
export const AUDIOSHAKE_WIRED_MODES: ReadonlySet<AudioShakeMode> = new Set<AudioShakeMode>([
    'audio-separate',
    'audio-diarize',
    'audio-detect-music',
    'audio-identify-music',
    'audio-transcribe',
    'audio-align',
]);

/** Models AudioShake lists without a documented request contract. */
const UNDOCUMENTED_CONTRACT: ReadonlySet<string> = new Set(['smart_mute']);

/** Output formats that are audio (or carry an audio stream: `mp4`). */
const AUDIO_FORMATS: ReadonlySet<string> = new Set(['wav', 'mp3', 'flac', 'aiff', 'aif', 'mp4']);

/** Output formats that are human-readable text: transcripts and captions. */
const TEXT_FORMATS: ReadonlySet<string> = new Set(['txt', 'srt']);

/** The `inputs[].formats` keys that name a Media Lake modality, in display order. */
const INPUT_MODALITIES = ['audio', 'video', 'text'] as const;

// Every optional field is `.nullish()`: a provider may send `null` where it means "not
// stated", and an entry that fails the schema is skipped — which is not free, because
// its row is then reconciled to `removed`.
const InputSchema = z
    .object({
        formats: z
            .object({
                audio: z.array(z.string()).nullish(),
                video: z.array(z.string()).nullish(),
                text: z.array(z.string()).nullish(),
            })
            .passthrough()
            .nullish(),
    })
    .passthrough();

/**
 * One catalog entry. Unknown fields are tolerated: AudioShake adds fields without
 * notice, and a stricter schema would drop a model over a field nothing reads.
 *
 * Only the fields the row is BUILT from are type-checked — the id, and the inputs and
 * formats its modalities and mode are derived from. Everything else is read loosely
 * and judged by the mapping, so a surprising value narrows what the row claims instead
 * of deleting the row: an unknown access fails closed, and a display field, rate or
 * limit of the wrong type is left out.
 */
const ModelEntrySchema = z
    .object({
        id: z.string().regex(/\S/),
        name: z.unknown().optional(),
        category: z.unknown().optional(),
        description: z.unknown().optional(),
        access: z.unknown().optional(),
        creditsPerMinute: z.unknown().optional(),
        limits: z.object({ maxInputDurationSeconds: z.unknown().optional() }).passthrough().nullish(),
        inputs: z.array(InputSchema).nullish(),
        outputFormats: z.array(z.string()).nullish(),
        supportedLanguages: z.array(z.string()).nullish(),
    })
    .passthrough();

type ModelEntry = z.infer<typeof ModelEntrySchema>;

/** The response envelope. Entries are validated one by one, below. */
const CatalogSchema = z.object({ models: z.array(z.unknown()) }).passthrough();

/** The documented gated spellings: `requestAccess` (live API) and `request_access` (guide). */
const GATED_ACCESS = /^request_?access$/i;

/**
 * The row's entitlement. Only the documented `enabled` makes a model invocable; the
 * two gated spellings and ANY other value — including a missing one — read as
 * `request_access`. Failing open would list a model as callable that AudioShake then
 * refuses, after the job has been queued and the admin has stopped looking.
 */
function accessOf(raw: unknown, providerModelId: string): ModelAccess {
    if (raw === 'enabled') return 'enabled';
    if (typeof raw === 'string' && GATED_ACCESS.test(raw)) return 'request_access';
    logger.warn('Unrecognised AudioShake access state; listing the model as access required', {
        providerModelId,
        // A provider value, not a secret; bounded so a malformed body cannot flood the log.
        access: typeof raw === 'string' ? raw.slice(0, 64) : raw === undefined ? 'missing' : typeof raw,
    });
    return 'request_access';
}

/** Every Media Lake modality the entry's inputs accept; audio and video when it says none. */
function inputModalitiesOf(entry: ModelEntry): string[] {
    const declared = new Set<string>();
    for (const input of entry.inputs ?? []) {
        for (const modality of INPUT_MODALITIES) {
            if ((input.formats?.[modality] ?? []).length > 0) declared.add(modality);
        }
    }
    // Every documented AudioShake model reads audio, or the audio stream of a video.
    return declared.size > 0 ? INPUT_MODALITIES.filter((m) => declared.has(m)) : ['audio', 'video'];
}

/**
 * The output modality, from what the model can return.
 *
 * Audio wins over text: a model that can return a WAV is a separation, whatever else
 * it offers. A JSON-only model (diarization, music detection) returns `metadata` —
 * structured results, not media and not prose.
 */
function outputModalitiesOf(formats: readonly string[]): string[] {
    const lower = formats.map((f) => f.toLowerCase());
    if (lower.some((f) => AUDIO_FORMATS.has(f))) return ['audio'];
    if (lower.some((f) => TEXT_FORMATS.has(f))) return ['text'];
    return ['metadata'];
}

/**
 * The mode that reaches the model: the table's, else `audio-separate` for an unknown
 * model that returns audio (every audio-out model AudioShake documents is a
 * separation). An unknown model that returns text or JSON gets none: its result
 * contract is unknown, and guessing one would hand a consumer a shape it cannot parse.
 */
function modeOf(providerModelId: string, outputModalities: readonly string[]): AudioShakeMode | undefined {
    // Own keys only: a provider id such as `constructor` must not resolve through the
    // object prototype to a "mode".
    if (Object.prototype.hasOwnProperty.call(AUDIOSHAKE_MODEL_MODES, providerModelId)) {
        return AUDIOSHAKE_MODEL_MODES[providerModelId];
    }
    if (UNDOCUMENTED_CONTRACT.has(providerModelId)) return undefined;
    return outputModalities.includes('audio') ? 'audio-separate' : undefined;
}

/** Why Media Lake cannot invoke the model yet, or undefined when it can. */
function unsupportedReasonOf(
    providerModelId: string,
    mode: AudioShakeMode | undefined,
    wiredModes: ReadonlySet<AudioShakeMode>,
): string | undefined {
    if (UNDOCUMENTED_CONTRACT.has(providerModelId)) {
        return "AudioShake has not documented this model's request contract, so Media Lake cannot call it yet.";
    }
    if (!mode) return 'AudioShake lists this model, but Media Lake does not know its result contract yet.';
    if (!wiredModes.has(mode)) return `Media Lake does not invoke AudioShake ${mode} models yet.`;
    return undefined;
}

/** A positive, finite number, else undefined. */
function positiveNumber(value: unknown): number | undefined {
    return typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : undefined;
}

/** A non-empty string, else undefined. */
function text(value: unknown): string | undefined {
    return typeof value === 'string' && value.trim() ? value : undefined;
}

function toProviderModel(
    entry: ModelEntry,
    tenantId: string,
    lastSyncedAt: string,
    wiredModes: ReadonlySet<AudioShakeMode>,
): ProviderModel {
    const providerModelId = entry.id;
    const outputFormats = entry.outputFormats ?? undefined;
    const outputModalities = outputModalitiesOf(outputFormats ?? []);
    const mode = modeOf(providerModelId, outputModalities);
    const unsupportedReason = unsupportedReasonOf(providerModelId, mode, wiredModes);
    const maxDurationSeconds = positiveNumber(entry.limits?.maxInputDurationSeconds);
    const category = text(entry.category);
    const description = text(entry.description);
    const credits = entry.creditsPerMinute;
    return {
        providerId: 'audioshake',
        tenantId,
        providerModelId,
        modelName: text(entry.name) ?? providerModelId,
        providerName: 'AudioShake',
        // One global endpoint with no region selection. Empty rather than invented:
        // a region on the row would read as a fact about where media is processed,
        // which AudioShake does not document (spec Q3).
        region: '',
        inputModalities: inputModalitiesOf(entry),
        outputModalities,
        responseStreamingSupported: false,
        // Every AudioShake model is a submitted task, never a request/response call.
        inferenceTypesSupported: ['ASYNC'],
        status: 'active',
        lastSyncedAt,
        access: accessOf(entry.access, providerModelId),
        ...(category ? { category } : {}),
        ...(description ? { description } : {}),
        // Absent for a gated model AudioShake prices on request; never defaulted,
        // because a missing rate shown as 0 would read as free.
        ...(typeof credits === 'number' && Number.isFinite(credits) && credits >= 0
            ? { creditsPerMinute: credits }
            : {}),
        audioAnalysis: {
            // AudioShake publishes no model versions — the id is the only pin there
            // is — so a result cannot be attributed to a reviewed artifact the way an
            // internal registry pin can. Said explicitly rather than left blank.
            modelVersion: 'unversioned',
            ...(maxDurationSeconds !== undefined ? { maxDurationSeconds } : {}),
            ...(outputFormats ? { outputFormats } : {}),
            ...(entry.supportedLanguages ? { supportedLanguages: entry.supportedLanguages } : {}),
            ...(mode ? { mode } : {}),
        },
        ...(unsupportedReason ? { unsupportedReason } : {}),
    };
}

/**
 * Map a `GET /models` response body to catalog rows.
 *
 * Pure, and exported separately from the fetch, so the mapping can be exercised
 * against the captured catalog fixture without a network stub.
 *
 * @param wiredModes The modes with an invocation path; defaults to
 *   {@link AUDIOSHAKE_WIRED_MODES}. Injectable so a test can prove a wired mode clears
 *   the phase gate without editing the shipped set.
 * @throws {AudioShakeApiError} when the body is not `{ models: [...] }`, or when not
 *   one entry in it is usable — reconciling to that would remove every row.
 */
export function toAudioShakeModels(
    body: unknown,
    tenantId: string,
    options: { wiredModes?: ReadonlySet<AudioShakeMode>; now?: string } = {},
): ProviderModel[] {
    const catalog = CatalogSchema.safeParse(body);
    if (!catalog.success) {
        // Issue paths only: the body is the provider's, and its values have no place
        // in a stored error.
        const paths = catalog.error.issues.map((issue) => issue.path.join('.') || '(root)');
        throw new AudioShakeApiError(
            `AudioShake list models returned a body that is not { models: [...] } (${paths.join(', ')})`,
            { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_RESPONSE_UNREADABLE' },
        );
    }

    const wiredModes = options.wiredModes ?? AUDIOSHAKE_WIRED_MODES;
    const lastSyncedAt = options.now ?? new Date().toISOString();
    const models: ProviderModel[] = [];
    let skipped = 0;
    catalog.data.models.forEach((raw, index) => {
        const entry = ModelEntrySchema.safeParse(raw);
        if (!entry.success) {
            skipped += 1;
            const id = (raw as { id?: unknown } | null)?.id;
            logger.warn('Skipping an AudioShake catalog entry this sync cannot read', {
                index,
                providerModelId: typeof id === 'string' ? id.slice(0, 128) : undefined,
                // Paths and codes only, never the values.
                issues: entry.error.issues.map((issue) => `${issue.path.join('.')}: ${issue.code}`),
            });
            return;
        }
        models.push(toProviderModel(entry.data, tenantId, lastSyncedAt, wiredModes));
    });

    if (models.length === 0) {
        throw new AudioShakeApiError(
            `AudioShake list models returned no usable model (${catalog.data.models.length} listed, ` +
                `${skipped} unreadable); refusing to reconcile the AudioShake catalog to empty`,
            { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_RESPONSE_UNREADABLE' },
        );
    }

    logger.info('AudioShake models registered', {
        count: models.length,
        skipped,
        accessRequired: models.filter((m) => m.access === 'request_access').length,
        notInvocable: models.filter((m) => m.unsupportedReason).length,
    });
    return models;
}

/**
 * Return the AudioShake catalog for a tenant, as this account sees it.
 *
 * @param endpoint The integration's endpoint override, if any. The transport refuses
 *   one that is not `https://` before the key is sent anywhere.
 * @param wiredModes See {@link toAudioShakeModels}.
 * @throws {AudioShakeApiError} on a rejected key (`AUDIOSHAKE_UNAUTHORIZED`, from the
 *   credential check — `/models` itself never rejects one), a transport failure, or an
 *   unreadable catalog — never an empty list in their place.
 */
export async function syncAudioShakeModels(
    tenantId: string,
    apiKey: string,
    endpoint?: string,
    wiredModes: ReadonlySet<AudioShakeMode> = AUDIOSHAKE_WIRED_MODES,
): Promise<ProviderModel[]> {
    const credentials = { apiKey, ...(endpoint ? { endpoint } : {}) };

    // The credential check: one free, authenticated read. `/models` cannot be it — it
    // serves the public catalog to an invalid key with a 200 (see the module note).
    // The client maps a 401/403 to a non-retryable AUDIOSHAKE_UNAUTHORIZED, so a bad
    // key fails the sync here, before any row is written.
    await audioShakeRequest<unknown>({
        credentials,
        method: 'GET',
        path: '/tasks',
        query: { skip: 0, take: 1 },
        operation: 'AudioShake credential check',
    });

    logger.info('Listing AudioShake models');
    const body = await audioShakeRequest<unknown>({
        credentials,
        method: 'GET',
        path: '/models',
        operation: 'AudioShake list models',
    });
    return toAudioShakeModels(body, tenantId, { wiredModes });
}

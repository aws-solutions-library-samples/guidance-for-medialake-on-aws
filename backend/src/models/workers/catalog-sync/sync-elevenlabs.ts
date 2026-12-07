/**
 * ElevenLabs model discovery.
 *
 * Discovery registers EVERYTHING ElevenLabs lists, as the Bedrock, fal, Fireworks and
 * Meta syncs do: visibility is complete, and tenant policy decides access. Two
 * limits shape how:
 *
 * 1. `GET /v1/models` requires the `models_read` permission, which a scoped,
 *    least-privilege key — the kind an operator SHOULD issue — may lack. When the
 *    listing is refused for permissions only, the sync falls back to the
 *    documented catalog below rather than reporting "no models".
 * 2. `/v1/models` lists the speech models (text-to-speech and voice changer). It does
 *    not list Scribe, music or sound effects, so the documented entries for those are
 *    always merged in.
 *
 * Every listed model is registered. One this service cannot call over HTTP — a
 * speech-to-speech voice changer, a voice-design model, a realtime (WebSocket-only)
 * model — carries `unsupportedReason`: it stays visible and governed by policy, is
 * shown disabled in the pickers, and is refused at resolution with that reason
 * instead of failing at the provider.
 *
 * The same `GET /v1/models` call verifies the key, and is not billable. ElevenLabs
 * authenticates a key before checking its permissions, so a scoped key refused with
 * `missing_permissions` / `insufficient_permissions` is proven real; `invalid_api_key`,
 * `missing_api_key` or a server error fails the sync, so a broken key is reported
 * instead of silently leaving a catalog nobody can invoke.
 *
 * Documented entries come from https://elevenlabs.io/docs/overview/models.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ModelStatus, ProviderModel } from '../../domain/models.js';
import { ELEVENLABS_BASE_URL } from '../../infra/elevenlabs-adapter.js';

const logger = new Logger({ serviceName: 'catalog-sync-elevenlabs' });

/** Injectable for tests. */
let fetchFn: typeof globalThis.fetch = globalThis.fetch;

export function _setFetchFn(fn: typeof globalThis.fetch): void {
    fetchFn = fn;
}

export function _resetFetchFn(): void {
    fetchFn = globalThis.fetch;
}

/**
 * One catalog entry before it becomes a {@link ProviderModel}.
 *
 * `inputModalities` / `outputModalities` drive capability derivation downstream:
 * text-to-speech, music and sound effects produce `audio` from `text`, and Scribe
 * produces `text` from `audio` (the `transcribe` capability).
 */
export interface ElevenLabsModelSpec {
    id: string;
    name: string;
    inputModalities: string[];
    outputModalities: string[];
    deprecated?: boolean;
    unsupportedReason?: string;
}

const TTS = { inputModalities: ['text'], outputModalities: ['audio'] };
const STT = { inputModalities: ['audio'], outputModalities: ['text'] };

const REALTIME_REASON =
    'realtime model served only over a WebSocket; this service invokes over HTTP';
const VOICE_CHANGER_REASON =
    'speech-to-speech voice changer; this service has no voice-changer invocation mode';
const VOICE_DESIGN_REASON =
    'voice design (text-to-voice) model; this service has no voice-design invocation mode';

/**
 * The documented models. Used as the whole catalog when a key cannot list models,
 * and always merged in for the families `/v1/models` does not list (Scribe, music,
 * sound effects).
 *
 * The documented ids also carry lifecycle this sync would otherwise not know:
 * `music_v1` and the Turbo / Scribe v1 generations are superseded but still
 * invocable, so they are `deprecated` rather than dropped (which would break an
 * alias that names them).
 */
export const ELEVENLABS_DOCUMENTED_MODELS: readonly ElevenLabsModelSpec[] = [
    // ── Text to Speech ──
    { id: 'eleven_v4', name: 'Eleven v4', ...TTS },
    { id: 'eleven_v4_turbo', name: 'Eleven v4 Turbo', ...TTS },
    { id: 'eleven_v3', name: 'Eleven v3', ...TTS },
    { id: 'eleven_multilingual_v2', name: 'Eleven Multilingual v2', ...TTS },
    { id: 'eleven_flash_v2_5', name: 'Eleven Flash v2.5', ...TTS },
    { id: 'eleven_flash_v2', name: 'Eleven Flash v2', ...TTS },
    { id: 'eleven_turbo_v2_5', name: 'Eleven Turbo v2.5', ...TTS, deprecated: true },
    { id: 'eleven_turbo_v2', name: 'Eleven Turbo v2', ...TTS, deprecated: true },
    // ── Sound effects ──
    { id: 'eleven_text_to_sound_v2', name: 'Eleven Text to Sound v2', ...TTS },
    // ── Music ──
    { id: 'music_v2_5', name: 'Eleven Music v2.5', ...TTS },
    { id: 'music_v2', name: 'Eleven Music v2', ...TTS },
    { id: 'music_v1', name: 'Eleven Music v1', ...TTS, deprecated: true },
    // ── Speech to Text (Scribe) ──
    { id: 'scribe_v2', name: 'Scribe v2', ...STT },
    { id: 'scribe_v2_medical', name: 'Scribe v2 Medical', ...STT },
    { id: 'scribe_v1', name: 'Scribe v1', ...STT, deprecated: true },
    {
        id: 'scribe_v2_realtime',
        name: 'Scribe v2 Realtime',
        ...STT,
        unsupportedReason: REALTIME_REASON,
    },
    // ── Voice changer / voice design (listed, not invocable here) ──
    {
        id: 'eleven_multilingual_sts_v2',
        name: 'Eleven Multilingual v2 (Speech to Speech)',
        inputModalities: ['audio'],
        outputModalities: ['audio'],
        unsupportedReason: VOICE_CHANGER_REASON,
    },
    {
        id: 'eleven_english_sts_v2',
        name: 'Eleven English v2 (Speech to Speech)',
        inputModalities: ['audio'],
        outputModalities: ['audio'],
        unsupportedReason: VOICE_CHANGER_REASON,
    },
    {
        id: 'eleven_ttv_v3',
        name: 'Eleven v3 (Text to Voice)',
        ...TTS,
        unsupportedReason: VOICE_DESIGN_REASON,
    },
    {
        id: 'eleven_multilingual_ttv_v2',
        name: 'Eleven Multilingual v2 (Text to Voice)',
        ...TTS,
        unsupportedReason: VOICE_DESIGN_REASON,
    },
];

/** One entry of `GET /v1/models`. Only the fields the classification reads. */
interface ListedModel {
    model_id?: unknown;
    name?: unknown;
    can_do_text_to_speech?: unknown;
    can_do_voice_conversion?: unknown;
}

/**
 * Classify a model `/v1/models` listed that the documented table does not name.
 *
 * Read from the provider's own capability flags first, then the id family, so a new
 * text-to-speech engine is usable the day it appears, and anything this service
 * cannot call is registered with a reason rather than dropped or mislabelled.
 */
export function classifyListedModel(entry: {
    id: string;
    name: string;
    canTts: boolean;
    canVoiceConversion: boolean;
}): ElevenLabsModelSpec {
    const id = entry.id.toLowerCase();
    const base = { id: entry.id, name: entry.name };
    if (/realtime|conversational/.test(id)) {
        return { ...base, ...(entry.canTts ? TTS : STT), unsupportedReason: REALTIME_REASON };
    }
    if (/(^|_)ttv(_|$)/.test(id)) return { ...base, ...TTS, unsupportedReason: VOICE_DESIGN_REASON };
    if (id.startsWith('scribe')) return { ...base, ...STT };
    if (id.startsWith('music_') || id.startsWith('eleven_text_to_sound')) return { ...base, ...TTS };
    if (entry.canTts && !/(^|_)sts(_|$)/.test(id)) return { ...base, ...TTS };
    if (entry.canVoiceConversion || /(^|_)sts(_|$)/.test(id)) {
        return {
            ...base,
            inputModalities: ['audio'],
            outputModalities: ['audio'],
            unsupportedReason: VOICE_CHANGER_REASON,
        };
    }
    return {
        ...base,
        ...TTS,
        unsupportedReason: 'model type is not recognised by this integration',
    };
}

/** Parse the listing, dropping malformed entries (no id). */
function parseListing(raw: string): ElevenLabsModelSpec[] {
    let parsed: unknown;
    try {
        parsed = JSON.parse(raw);
    } catch {
        return [];
    }
    if (!Array.isArray(parsed)) return [];
    const out: ElevenLabsModelSpec[] = [];
    for (const item of parsed as ListedModel[]) {
        if (typeof item?.model_id !== 'string' || !item.model_id.trim()) continue;
        const id = item.model_id.trim();
        out.push(
            classifyListedModel({
                id,
                name: typeof item.name === 'string' && item.name.trim() ? item.name.trim() : id,
                canTts: item.can_do_text_to_speech === true,
                canVoiceConversion: item.can_do_voice_conversion === true,
            }),
        );
    }
    return out;
}

/**
 * Merge the live listing into the documented table.
 *
 * A documented entry wins for a model both name: its modalities and lifecycle are
 * curated, and the listing carries neither. The listing contributes every model the
 * table does not name, and its display name for those it does.
 */
export function mergeCatalog(listed: readonly ElevenLabsModelSpec[]): ElevenLabsModelSpec[] {
    const byId = new Map<string, ElevenLabsModelSpec>(
        ELEVENLABS_DOCUMENTED_MODELS.map((m) => [m.id, m]),
    );
    for (const entry of listed) {
        const documented = byId.get(entry.id);
        byId.set(entry.id, documented ? { ...documented, name: entry.name || documented.name } : entry);
    }
    return [...byId.values()];
}

/** Bound on the listing call, matching the pricing fetchers: a stall must fail the sync. */
const VERIFY_TIMEOUT_MS = 15_000;

/**
 * Codes that mean "this key authenticated, it just may not call this endpoint".
 *
 * Observed live: a generation-only key calling `GET /v1/models` answers 401 with
 * `detail.status: "missing_permissions"`. The documented 403 equivalent is
 * `insufficient_permissions`. Either proves the key itself is valid.
 */
const PERMISSION_ONLY_CODES: ReadonlySet<string> = new Set([
    'missing_permissions',
    'insufficient_permissions',
]);

/** Every machine-readable code the refusal carries (`code`, `status`, `type`). */
function refusalCodes(raw: string): string[] {
    try {
        const detail = (JSON.parse(raw) as { detail?: Record<string, unknown> }).detail;
        if (!detail || typeof detail !== 'object') return [];
        return [detail.code, detail.status, detail.type].filter(
            (v): v is string => typeof v === 'string',
        );
    } catch {
        return [];
    }
}

/**
 * List models, which also verifies the key, without spending credits.
 *
 * Returns the parsed listing on 2xx, or `null` when the key is valid but may not
 * list models (the scoped-key case). Throws for anything that means the key or the
 * provider is broken. What this cannot prove is that the key holds the GENERATION
 * permissions; that surfaces on the first invocation as a classified
 * PROVIDER_AUTH_FAILED — checking it here is exactly what cost money.
 */
async function listModels(base: string, apiKey: string): Promise<ElevenLabsModelSpec[] | null> {
    const response = await fetchFn(`${base}/v1/models`, {
        method: 'GET',
        headers: { 'xi-api-key': apiKey },
        signal: AbortSignal.timeout(VERIFY_TIMEOUT_MS),
    });
    const raw = await response.text().catch(() => '');
    if (response.ok) return parseListing(raw);

    const codes = refusalCodes(raw);
    if (
        (response.status === 401 || response.status === 403) &&
        codes.some((c) => PERMISSION_ONLY_CODES.has(c))
    ) {
        logger.info('ElevenLabs key is valid but cannot list models; using the documented catalog', {
            status: response.status,
        });
        return null;
    }
    // Status and the identifier-shaped code only — never the body.
    const code = codes.find((c) => /^[a-z0-9_]{1,64}$/i.test(c));
    throw new Error(`ElevenLabs API returned ${response.status}${code ? ` (${code})` : ''}`);
}

/**
 * Return the ElevenLabs catalog for a tenant.
 *
 * A key failure throws rather than returning an empty list, so the sync reports a
 * credential problem instead of silently removing every ElevenLabs model on the next
 * reconcile.
 */
export async function syncElevenLabsModels(
    tenantId: string,
    apiKey: string,
    endpoint?: string,
): Promise<ProviderModel[]> {
    const base = (endpoint || ELEVENLABS_BASE_URL).replace(/\/+$/, '');
    logger.info('Listing ElevenLabs models');
    const listed = await listModels(base, apiKey);
    const specs = listed === null ? [...ELEVENLABS_DOCUMENTED_MODELS] : mergeCatalog(listed);

    const lastSyncedAt = new Date().toISOString();
    const models = specs.map(
        (model): ProviderModel => ({
            providerId: 'elevenlabs',
            tenantId,
            providerModelId: model.id,
            modelName: model.name,
            providerName: 'ElevenLabs',
            // ElevenLabs is a single global endpoint with no region selection
            // (data-residency hosts share the same catalog); recorded as the
            // deployment default so cost keys stay uniform.
            region: 'us-east-1',
            inputModalities: model.inputModalities,
            outputModalities: model.outputModalities,
            responseStreamingSupported: false,
            inferenceTypesSupported: ['ON_DEMAND'],
            status: (model.deprecated ? 'deprecated' : 'active') satisfies ModelStatus,
            lastSyncedAt,
            ...(model.unsupportedReason ? { unsupportedReason: model.unsupportedReason } : {}),
        }),
    );

    logger.info('ElevenLabs models registered', {
        count: models.length,
        source: listed === null ? 'documented' : 'listed+documented',
        listed: listed?.length ?? 0,
        notInvocable: models.filter((m) => m.unsupportedReason).length,
    });
    return models;
}

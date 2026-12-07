/**
 * Higgsfield model discovery — a CURATED catalog, not a live list.
 *
 * Higgsfield publishes no list-models API. Its own docs say to discover models at
 * https://console.higgsfield.ai and treat `/docs/openapi.json` as supplementary
 * rather than authoritative (Higgsfield's llms.txt, "Model discovery and source
 * priority"). So there is nothing to `GET` — the catalog is declared here, the
 * same choice `sync-meta.ts` makes for Meta's thin discovery payload and
 * `sync-internal-*.ts` make for in-account models, and for the same reason:
 * guessing capabilities from a model id would mislabel the one case that matters,
 * routing an image endpoint to a video path or vice versa.
 *
 * Each entry's `providerModelId` is the endpoint PATH exactly as the model's API
 * reference documents it (e.g. `higgsfield-ai/soul/v2/standard`,
 * `bytedance/seedance-2.5/text-to-video`), because that path is what
 * `higgsfield-media-adapter.ts` appends to the base URL to submit. A typo here is
 * a 404 at submit time, which is why the ids are transcribed from the docs rather
 * than derived from the display name.
 *
 * This list is intentionally a representative subset of the ~82 documented
 * entries, covering the SOUL image family and the main video families. Adding an
 * endpoint is a one-line entry below; there is deliberately no second list to keep
 * in step.
 *
 * Requirements: 11.2 (catalog sync per provider).
 */

import { Logger } from '@aws-lambda-powertools/logger';
import type { ModelStatus, ProviderModel } from '../../domain/models.js';

const logger = new Logger({ serviceName: 'catalog-sync-higgsfield' });

/**
 * What a curated Higgsfield endpoint is, in catalog terms.
 *
 * There is no `capabilities` field: `deriveCapabilities` computes those from the
 * modality pair downstream (text→image is `image`, text/image→video is `video`),
 * so declaring them here would state twice what one place decides. Getting the
 * endpoint path and the modalities right is the whole job.
 */
export interface HiggsfieldModelDef {
    /** Endpoint path after the base URL — the submit target and the model id. */
    endpoint: string;
    /** Human-facing name for pickers. */
    displayName: string;
    /** `metadata.family`, so a picker can group related workflows. */
    family: string;
    inputModalities: string[];
    outputModalities: string[];
    /** Lifecycle. `preview` for endpoints the docs mark preview-only. */
    status?: ModelStatus;
    /**
     * The endpoint's documented `aspect_ratio` enum (image endpoints only).
     *
     * Higgsfield image endpoints take no pixel size, only one of these ratios, and
     * each endpoint has its own list. Declared here — beside the endpoint path —
     * so a requested `config.size` can be mapped to a value the endpoint accepts
     * instead of being silently dropped or rejected with a 422.
     */
    aspectRatios?: readonly string[];
}

/**
 * The curated catalog.
 *
 * Endpoint paths and families are transcribed from the model API references under
 * https://docs.higgsfield.ai/docs/models. Image endpoints take a text prompt and
 * return `images[]`; image-to-video endpoints additionally accept a source image.
 */
export const HIGGSFIELD_MODELS: readonly HiggsfieldModelDef[] = [
    // ── Image generation ────────────────────────────────────────────
    // Endpoint paths transcribed verbatim from each model's API reference under
    // https://docs.higgsfield.ai/docs/models (the "Endpoint: POST ..." line).
    {
        endpoint: 'higgsfield-ai/soul/v2/standard',
        displayName: 'SOUL V2 (Standard)',
        family: 'soul',
        inputModalities: ['text'],
        outputModalities: ['image'],
        aspectRatios: ['9:16', '16:9', '4:3', '3:4', '1:1', '2:3', '3:2'],
    },
    {
        endpoint: 'higgsfield-ai/soul/standard',
        displayName: 'SOUL (Standard)',
        family: 'soul',
        inputModalities: ['text'],
        outputModalities: ['image'],
        aspectRatios: ['9:16', '16:9', '4:3', '3:4', '1:1', '2:3', '3:2'],
    },
    {
        endpoint: 'higgsfield-ai/soul/cinema',
        displayName: 'SOUL Cinema',
        family: 'soul',
        inputModalities: ['text'],
        outputModalities: ['image'],
        aspectRatios: ['9:16', '16:9', '4:3', '3:4', '1:1', '2:3', '3:2'],
    },
    {
        endpoint: 'ideogram/v4.0',
        displayName: 'Ideogram 4.0',
        family: 'ideogram',
        inputModalities: ['text'],
        outputModalities: ['image'],
        aspectRatios: ['1:1', '1:2', '2:1', '2:3', '3:2', '4:5', '5:4', '9:16', '16:9', '5:8', '8:5', '3:4', '4:3', '9:22', '22:9', '9:23', '23:9', '3:8', '8:3', '5:12', '12:5', '1:3', '3:1'],
    },
    {
        endpoint: 'alibaba/qwen-image-3/text-to-image',
        displayName: 'Qwen Image 3',
        family: 'qwen-image',
        inputModalities: ['text'],
        outputModalities: ['image'],
        aspectRatios: ['1:1', '2:3', '3:2', '3:4', '4:3', '7:9', '9:7', '9:16', '16:9', '21:9'],
    },
    {
        endpoint: 'recraft/v4.1/text-to-image',
        displayName: 'Recraft V4.1',
        family: 'recraft',
        inputModalities: ['text'],
        outputModalities: ['image'],
        aspectRatios: ['1:1', '2:1', '1:2', '3:2', '2:3', '4:3', '3:4', '5:4', '4:5', '6:10', '14:10', '10:14', '16:9', '9:16'],
    },
    {
        endpoint: 'z-image/turbo',
        displayName: 'Z-Image Turbo',
        family: 'z-image',
        inputModalities: ['text'],
        outputModalities: ['image'],
        aspectRatios: ['1:1', '2:3', '3:2', '3:4', '4:3', '7:9', '9:7', '9:16', '16:9', '21:9'],
    },

    // ── Video generation: text-to-video ──────────────────────────────
    {
        endpoint: 'bytedance/seedance-2.5/text-to-video',
        displayName: 'Seedance 2.5 (Text to Video)',
        family: 'seedance',
        inputModalities: ['text'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'bytedance/seedance-2.0/text-to-video',
        displayName: 'Seedance 2.0 (Text to Video)',
        family: 'seedance',
        inputModalities: ['text'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'kling-video/v3.0/std/text-to-video',
        displayName: 'Kling 3 (Standard, Text to Video)',
        family: 'kling',
        inputModalities: ['text'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'kling-video/v2.6/pro/text-to-video',
        displayName: 'Kling 2.6 (Pro, Text to Video)',
        family: 'kling',
        inputModalities: ['text'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'alibaba/wan-3.0/text-to-video',
        displayName: 'Wan 3.0 (Text to Video)',
        family: 'wan',
        inputModalities: ['text'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'minimax/h3/text-to-video',
        displayName: 'MiniMax H3 (Text to Video)',
        family: 'minimax',
        inputModalities: ['text'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'lightricks/ltx-2.5/text-to-video/pro',
        displayName: 'LTX 2.5 (Pro, Text to Video)',
        family: 'ltx',
        inputModalities: ['text'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'pixverse/v6/text-to-video',
        displayName: 'PixVerse V6 (Text to Video)',
        family: 'pixverse',
        inputModalities: ['text'],
        outputModalities: ['video'],
    },

    // ── Video generation: image-to-video ─────────────────────────────
    {
        endpoint: 'bytedance/seedance-2.5/image-to-video',
        displayName: 'Seedance 2.5 (Image to Video)',
        family: 'seedance',
        inputModalities: ['text', 'image'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'wan/v2.6/image-to-video',
        displayName: 'Wan 2.6 (Image to Video)',
        family: 'wan',
        inputModalities: ['text', 'image'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'kling-video/v2.6/pro/image-to-video',
        displayName: 'Kling 2.6 (Pro, Image to Video)',
        family: 'kling',
        inputModalities: ['text', 'image'],
        outputModalities: ['video'],
    },
    // Genjutsu publishes no text-to-video route; its workflows are image-driven
    // (motion transfer, object swap), so they are registered as image-to-video.
    {
        endpoint: 'higgsfield/genjutsu/motion-transfer/v1.0',
        displayName: 'Genjutsu (Motion Transfer)',
        family: 'genjutsu',
        inputModalities: ['text', 'image'],
        outputModalities: ['video'],
    },
    {
        endpoint: 'higgsfield/genjutsu/object-swap/v1.0',
        displayName: 'Genjutsu (Object Swap)',
        family: 'genjutsu',
        inputModalities: ['text', 'image'],
        outputModalities: ['video'],
    },
];

/** Map one curated definition onto a catalog row. */
function mapHiggsfieldModel(def: HiggsfieldModelDef, tenantId: string): ProviderModel {
    return {
        providerId: 'higgsfield',
        tenantId,
        providerModelId: def.endpoint,
        modelName: def.displayName,
        providerName: 'Higgsfield',
        // Higgsfield is a single global endpoint with no regional selection, so there
        // is no region to record. Empty rather than invented — writing a region here
        // would imply a placement choice the caller does not have, the same stance
        // sync-meta takes.
        region: '',
        inputModalities: def.inputModalities,
        outputModalities: def.outputModalities,
        // Generation is asynchronous with no token stream; there is nothing to stream.
        responseStreamingSupported: false,
        // Every Higgsfield endpoint is on-demand; there is no provisioned tier.
        inferenceTypesSupported: ['ON_DEMAND'],
        status: def.status ?? 'active',
        lastSyncedAt: new Date().toISOString(),
        metadata: {
            family: def.family,
        },
    };
}

/**
 * Discover Higgsfield models.
 *
 * Takes the API key for signature-parity with the other `sync-*` functions and so
 * a future switch to a live discovery endpoint needs no call-site change, but does
 * not use it: the catalog is curated, not fetched. Marked with `void` so the unused
 * parameter is deliberate rather than an oversight the linter would flag.
 */
export async function syncHiggsfieldModels(
    tenantId: string,
    apiKey?: string,
): Promise<ProviderModel[]> {
    void apiKey;
    const models = HIGGSFIELD_MODELS.map((def) => mapHiggsfieldModel(def, tenantId));
    logger.info('Higgsfield models discovered (curated catalog)', {
        count: models.length,
        image: models.filter((m) => m.outputModalities.includes('image')).length,
        video: models.filter((m) => m.outputModalities.includes('video')).length,
    });
    // async for signature parity with the other sync functions; the work is
    // synchronous because the source is a declared list.
    return Promise.resolve(models);
}

/** The declared `aspect_ratio` enum for an endpoint, or an empty list. */
export function aspectRatiosFor(endpoint: string): readonly string[] {
    return HIGGSFIELD_MODELS.find((m) => m.endpoint === endpoint)?.aspectRatios ?? [];
}

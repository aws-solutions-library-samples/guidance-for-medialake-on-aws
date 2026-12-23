/**
 * A generation job's request with its compiled prompt translated for the provider.
 * The route stored the prompt's neutral `promptSettings` and
 * the media parts it did not place as `promptMedia`; only here, at dequeue, is the
 * provider known. Caller values win over both.
 *
 * Asset references are resolved to signed URLs with the worker's own role, as the
 * generators already do for `input.image`; a part that cannot be resolved is dropped
 * and named rather than failing a job the caller is already waiting on.
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { applyGenerationSettings, type GenerationKind } from '../../domain/generation-settings.js';
import {
    applyGenerationMedia,
    isPlacedByRoute,
    mapGenerationMedia,
    type TranslatableMedia,
} from '../../domain/generation-translator.js';
import { resolveAssetUrl } from '../../infra/asset-resolver.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';

const logger = new Logger({ serviceName: 'models-async-job-worker' });

/** `promptMedia` as the route stored it (`application/generation-prompt.ts`). */
interface StoredPromptMedia {
    purpose: string;
    name?: string;
    mediaClass: string;
    ref?: { kind: 'url' | 'asset'; url?: string; assetId?: string; accepts?: string[] };
    strength?: number | null;
    resourceId?: string | null;
}

export interface TranslatedJob {
    payload: HydratedJobPayload;
    /** Neutral prompt settings the provider had no field for. */
    droppedSettings: string[];
    /** Media parts the provider had no field for, or that could not be resolved. */
    droppedMedia: string[];
}

export async function translatePromptForProvider(
    payload: HydratedJobPayload,
    kind: GenerationKind,
): Promise<TranslatedJob> {
    const request = payload.requestPayload;
    if (!request || typeof request !== 'object') {
        return { payload, droppedSettings: [], droppedMedia: [] };
    }
    let next = request as Record<string, unknown>;
    let droppedSettings: string[] = [];
    let droppedMedia: string[] = [];

    if ('promptSettings' in next) {
        const applied = applyGenerationSettings(next, payload.provider, kind);
        next = applied.requestPayload;
        droppedSettings = applied.droppedSettings;
    }

    const stored = next.promptMedia;
    if (Array.isArray(stored) && stored.length) {
        const resolved: TranslatableMedia[] = [];
        for (const part of stored as StoredPromptMedia[]) {
            // The route placed these already; resolving them again would be a second
            // Assets call for a URL nothing reads.
            if (isPlacedByRoute(part.purpose)) continue;
            const url = await urlOf(part, payload.tenantId);
            if (url === 'unresolved') {
                droppedMedia.push(`${part.name ?? part.mediaClass} (${part.purpose}): asset could not be resolved`);
                continue;
            }
            resolved.push({
                purpose: part.purpose,
                name: part.name,
                mediaClass: part.mediaClass,
                url,
                strength: part.strength ?? null,
                resourceId: part.resourceId ?? null,
            });
        }
        const mapped = mapGenerationMedia(payload.provider, kind, resolved);
        next = applyGenerationMedia(next, mapped);
        droppedMedia = [...droppedMedia, ...mapped.droppedMedia];
    }

    if (droppedSettings.length || droppedMedia.length) {
        logger.info('Prompt translated for the provider', {
            jobId: payload.jobId,
            provider: payload.provider,
            droppedSettings,
            droppedMedia,
        });
    }

    return {
        payload: next === request ? payload : ({ ...payload, requestPayload: next } as HydratedJobPayload),
        droppedSettings,
        droppedMedia,
    };
}

/** The part's URL: as given, resolved from its asset, or `null` for a library part. */
async function urlOf(part: StoredPromptMedia, tenantId: string): Promise<string | null | 'unresolved'> {
    const ref = part.ref;
    if (!ref) return null;
    if (ref.kind === 'url' && ref.url) return ref.url;
    if (ref.kind === 'asset' && ref.assetId) {
        try {
            return await resolveAssetUrl({
                assetId: ref.assetId,
                mediaType: part.mediaClass === 'voice' ? 'audio' : part.mediaClass,
                accepts: ref.accepts,
                tenantId,
            });
        } catch (error) {
            logger.warn('Prompt media asset could not be resolved', {
                assetId: ref.assetId,
                error: error instanceof Error ? error.message : String(error),
            });
            return 'unresolved';
        }
    }
    return 'unresolved';
}

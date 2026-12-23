/**
 * Reference libraries: prepare, re-prepare, stale, delete.
 *
 * A **Prepare** is asynchronous. The route writes the row as `preparing` and publishes
 * `LibraryPrepareRequested`; the catalog-sync worker (which already holds every
 * provider's credentials path) runs `runPrepare`, which reads the collection's items,
 * resolves each asset to a signed URL, creates the provider resource, registers it
 * with the runtime registry (so the DeprovisionStack sweeper deletes it at teardown)
 * and writes `ready`. Re-preparing creates the NEW resource first, switches the row,
 * then deletes and deregisters the old one, so a run never sees a gap.
 *
 * Collection item changes mark the row `stale` (runs keep using it); the
 * collection's PURGE (`CollectionPurged`) deletes and
 * deregisters every provider resource. A hand-attached resource is never
 * registered and never deleted: the row is removed, the resource stays.
 */

import { createHash } from 'node:crypto';
import { Logger } from '@aws-lambda-powertools/logger';
import type { RequestContext } from '../domain/models.js';
import { getProvider } from '../infra/catalog-repository.js';
import { getIntegration, getSecretValue } from '../infra/integration-client.js';
import type { ProviderCredentials } from '../domain/models.js';
import { getLibraryCollection, listLibraryItems, type LibraryCollection } from '../infra/collections-client.js';
import { resolveAssetUrl } from '../infra/asset-resolver.js';
import {
    LIBRARY_PROVIDERS,
    createLibraryResource,
    deleteLibraryResource,
    LibraryResourceError,
    type LibraryProvider,
} from '../infra/library-resource-adapter.js';
import {
    deletePreparedResource,
    getPreparedResource,
    listPreparedResources,
    putPreparedResource,
    type LibraryKind,
    type PreparedResource,
} from '../infra/prepared-resource-repository.js';
import {
    deregisterRuntimeResource,
    registerRuntimeResource,
    type RuntimeResourceType,
} from '../infra/runtime-registry.js';
import { publishEvent } from '../infra/event-publisher.js';
import { InvocationInputError } from './errors.js';

const logger = new Logger({ serviceName: 'models-libraries' });

export const LIBRARY_KINDS: readonly LibraryKind[] = ['voice', 'character', 'style'];

export interface LibraryPrepareRequestedEvent {
    source: 'media-lake.models';
    detailType: 'LibraryPrepareRequested';
    schemaVersion: '1.0';
    tenantId: string;
    timestamp: string;
    collectionId: string;
    providerId: string;
    requestedBy: string;
}

const RESOURCE_TYPE: Record<LibraryProvider, RuntimeResourceType> = {
    higgsfield: 'higgsfield_custom_reference',
    elevenlabs: 'elevenlabs_voice',
};

const MEDIA_TYPE: Record<LibraryKind, string> = { voice: 'audio', character: 'image', style: 'image' };

type Ctx = Pick<RequestContext, 'tenantId' | 'onBehalfOf'>;

/** The collection must be a reference library of a kind the provider can hold. */
export function libraryKindOf(collection: LibraryCollection): LibraryKind {
    const kind = collection.collectionTypeId as LibraryKind;
    if (!LIBRARY_KINDS.includes(kind)) {
        throw new InvocationInputError(
            `Collection '${collection.collectionId}' is a '${collection.collectionTypeId}' collection, not a voice, character or style library`,
        );
    }
    return kind;
}

export function providerFor(kind: LibraryKind, providerId: string): LibraryProvider {
    const providers = LIBRARY_PROVIDERS[kind];
    if (!providers.includes(providerId as LibraryProvider)) {
        throw new InvocationInputError(
            `A ${kind} library can be prepared for ${providers.join(', ')}, not '${providerId}'`,
        );
    }
    return providerId as LibraryProvider;
}

export function assetsDigest(assetIds: readonly string[]): string {
    return `sha256:${createHash('sha256').update([...assetIds].sort().join('\n')).digest('hex')}`;
}

async function providerCredentials(
    tenantId: string,
    providerId: string,
): Promise<{ credentials: ProviderCredentials; secretArn: string }> {
    const provider = await getProvider(tenantId, providerId);
    if (!provider?.credentialRef) {
        throw new InvocationInputError(`Provider '${providerId}' is not onboarded for this tenant (no credentialRef)`);
    }
    const integration = await getIntegration(provider.credentialRef, tenantId);
    const values = await getSecretValue(integration.secretArn);
    const apiKey = values.apiKey ?? values.api_key;
    if (!apiKey) throw new InvocationInputError(`Integration '${provider.credentialRef}' holds no API key`);
    return {
        credentials: { apiKey, endpoint: values.endpoint ?? values.baseUrl },
        secretArn: integration.secretArn,
    };
}

/**
 * Accept a prepare: validate the collection and provider, write `preparing`, publish.
 * The caller must be able to edit the collection (checked by Collections on the
 * signed read with their identity) and invoke the provider (the route's permission).
 */
export async function requestPrepare(args: {
    collectionId: string;
    providerId: string;
    ctx: Ctx;
    requestedBy: string;
}): Promise<PreparedResource> {
    const collection = await getLibraryCollection(args.collectionId, args.ctx);
    if (collection.deleted) {
        throw new InvocationInputError(`Collection '${args.collectionId}' is deleted`);
    }
    const kind = libraryKindOf(collection);
    providerFor(kind, args.providerId);
    // Refuse before writing when the provider cannot be used at all.
    await providerCredentials(args.ctx.tenantId, args.providerId);

    const now = new Date().toISOString();
    const existing = await getPreparedResource(args.ctx.tenantId, args.collectionId, args.providerId);
    const row: PreparedResource = {
        tenantId: args.ctx.tenantId,
        collectionId: args.collectionId,
        providerId: args.providerId,
        kind,
        status: 'preparing',
        // The previous resource stays readable until the new one is ready (switch, then delete).
        resourceId: existing?.resourceId ?? null,
        assetsDigest: existing?.assetsDigest ?? null,
        attached: false,
        secretArn: existing?.secretArn ?? null,
        error: null,
        requestedBy: args.requestedBy,
        createdAt: existing?.createdAt ?? now,
        updatedAt: now,
    };
    await putPreparedResource(row);
    const event: LibraryPrepareRequestedEvent = {
        source: 'media-lake.models',
        detailType: 'LibraryPrepareRequested',
        schemaVersion: '1.0',
        tenantId: args.ctx.tenantId,
        timestamp: now,
        collectionId: args.collectionId,
        providerId: args.providerId,
        requestedBy: args.requestedBy,
    };
    await publishEvent(event as never);
    return row;
}

/** The worker side of a prepare: create, register, switch, delete the old. */
export async function runPrepare(args: { tenantId: string; collectionId: string; providerId: string }): Promise<PreparedResource> {
    const ctx: Ctx = { tenantId: args.tenantId };
    const row = await getPreparedResource(args.tenantId, args.collectionId, args.providerId);
    if (!row) throw new Error(`No prepare row for ${args.collectionId}/${args.providerId}`);
    const previous = row.attached ? null : row.resourceId;

    try {
        const collection = await getLibraryCollection(args.collectionId, ctx);
        const kind = libraryKindOf(collection);
        const provider = providerFor(kind, args.providerId);
        const { credentials, secretArn } = await providerCredentials(args.tenantId, args.providerId);
        const items = await listLibraryItems(args.collectionId, ctx);
        const samples = [];
        for (const item of items) {
            samples.push({
                assetId: item.assetId,
                url: await resolveAssetUrl({ assetId: item.assetId, mediaType: MEDIA_TYPE[kind], tenantId: args.tenantId }),
            });
        }

        const resourceId = await createLibraryResource({
            provider,
            kind,
            name: collection.name || args.collectionId,
            samples,
            credentials,
        });
        await registerRuntimeResource({
            tenantId: args.tenantId,
            resourceType: RESOURCE_TYPE[provider],
            physicalId: resourceId,
            parentEntityId: args.collectionId,
            createdBy: row.requestedBy ?? undefined,
            extra: { secret_arn: secretArn, ...(credentials.endpoint ? { endpoint: credentials.endpoint } : {}) },
        });

        const ready: PreparedResource = {
            ...row,
            status: 'ready',
            resourceId,
            assetsDigest: assetsDigest(items.map((i) => i.assetId)),
            attached: false,
            secretArn,
            error: null,
            updatedAt: new Date().toISOString(),
        };
        await putPreparedResource(ready);

        // Switched; now the old resource has no reader.
        if (previous && previous !== resourceId) {
            await removeProviderResource(args.tenantId, provider, previous, credentials);
        }
        return ready;
    } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        logger.error('Library prepare failed', { ...args, error: message });
        const failed: PreparedResource = {
            ...row,
            status: 'failed',
            // A failed re-prepare keeps the previous resource usable.
            resourceId: previous,
            error: message,
            updatedAt: new Date().toISOString(),
        };
        await putPreparedResource(failed);
        return failed;
    }
}

async function removeProviderResource(
    tenantId: string,
    provider: LibraryProvider,
    resourceId: string,
    credentials: ProviderCredentials,
): Promise<void> {
    try {
        await deleteLibraryResource(provider, resourceId, credentials);
    } catch (error) {
        // Left registered: the sweeper retries it at teardown and reports the failure.
        logger.error('Could not delete the previous provider resource; it stays registered', {
            provider,
            resourceId,
            error: error instanceof Error ? error.message : String(error),
        });
        return;
    }
    await deregisterRuntimeResource(tenantId, RESOURCE_TYPE[provider], resourceId);
}

/** A person attaches an existing provider resource: recorded, never registered, never deleted. */
export async function attachResource(args: {
    collectionId: string;
    providerId: string;
    resourceId: string;
    ctx: Ctx;
    requestedBy: string;
}): Promise<PreparedResource> {
    const collection = await getLibraryCollection(args.collectionId, args.ctx);
    const kind = libraryKindOf(collection);
    providerFor(kind, args.providerId);
    const now = new Date().toISOString();
    const existing = await getPreparedResource(args.ctx.tenantId, args.collectionId, args.providerId);
    const row: PreparedResource = {
        tenantId: args.ctx.tenantId,
        collectionId: args.collectionId,
        providerId: args.providerId,
        kind,
        status: 'ready',
        resourceId: args.resourceId,
        assetsDigest: null,
        attached: true,
        secretArn: null,
        error: null,
        requestedBy: args.requestedBy,
        createdAt: existing?.createdAt ?? now,
        updatedAt: now,
    };
    await putPreparedResource(row);
    // A prepared resource that is being replaced by a hand-attached one is ours to delete.
    if (existing && !existing.attached && existing.resourceId && existing.resourceId !== args.resourceId) {
        try {
            const { credentials } = await providerCredentials(args.ctx.tenantId, args.providerId);
            await removeProviderResource(args.ctx.tenantId, args.providerId as LibraryProvider, existing.resourceId, credentials);
        } catch (error) {
            logger.warn('Previous prepared resource left in place', {
                error: error instanceof Error ? error.message : String(error),
            });
        }
    }
    return row;
}

/** Items changed: every prepared (not attached) resource of the collection is now stale. */
export async function markStale(tenantId: string, collectionId: string): Promise<number> {
    const rows = await listPreparedResources(tenantId, collectionId);
    let marked = 0;
    for (const row of rows) {
        if (row.attached || row.status !== 'ready') continue;
        await putPreparedResource({ ...row, status: 'stale', updatedAt: new Date().toISOString() });
        marked += 1;
    }
    return marked;
}

/** The collection was purged: delete and deregister every prepared resource; drop attached rows. */
export async function deleteCollectionResources(tenantId: string, collectionId: string): Promise<{ deleted: number; failed: number }> {
    const rows = await listPreparedResources(tenantId, collectionId);
    let deleted = 0;
    let failed = 0;
    for (const row of rows) {
        if (!row.attached && row.resourceId) {
            try {
                const provider = row.providerId as LibraryProvider;
                const { credentials } = await providerCredentials(tenantId, row.providerId);
                await deleteLibraryResource(provider, row.resourceId, credentials);
                await deregisterRuntimeResource(tenantId, RESOURCE_TYPE[provider], row.resourceId);
                deleted += 1;
            } catch (error) {
                // Stays registered for the teardown sweeper; the row is kept so a retry can find it.
                failed += 1;
                logger.error('Purged collection resource could not be deleted; left registered', {
                    collectionId,
                    providerId: row.providerId,
                    error: error instanceof Error ? error.message : String(error),
                });
                continue;
            }
        }
        await deletePreparedResource(tenantId, row.collectionId, row.providerId);
    }
    return { deleted, failed };
}

/**
 * What a run needs for a library part on `providerId`: the prepared
 * resource id, or the reason there is none. `missing` is reported by the fit check
 * and fails the run with "prepare this {kind} for {provider} first".
 */
export async function resolveLibraryResource(args: {
    collectionId: string;
    providerId: string;
    ctx: Ctx;
}): Promise<{ resourceId: string } | { missing: string }> {
    let collection: LibraryCollection;
    try {
        collection = await getLibraryCollection(args.collectionId, args.ctx);
    } catch (error) {
        if (error instanceof Error && 'statusCode' in error) {
            return { missing: error.message };
        }
        throw error;
    }
    if (collection.deleted) {
        return { missing: `Reference library '${collection.name || args.collectionId}' has been deleted` };
    }
    const kind = libraryKindOf(collection);
    if (!LIBRARY_PROVIDERS[kind].includes(args.providerId as LibraryProvider)) {
        // No provider resource exists for this destination: the samples are the media.
        return { missing: '' };
    }
    const row = await getPreparedResource(args.ctx.tenantId, args.collectionId, args.providerId);
    if (!row || !row.resourceId || row.status === 'failed' || row.status === 'preparing') {
        return {
            missing: `Prepare the ${kind} '${collection.name || args.collectionId}' for ${args.providerId} first` +
                (row?.status === 'failed' ? ` (last attempt failed: ${row.error ?? 'unknown error'})` : ''),
        };
    }
    return { resourceId: row.resourceId };
}

export { LibraryResourceError };

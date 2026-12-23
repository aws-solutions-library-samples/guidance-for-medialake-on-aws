/**
 * Prepared provider resources for reference libraries.
 *
 * A voice, character or style collection is "prepared" for a provider when the
 * provider holds a resource built from its items (a Higgsfield custom reference,
 * an ElevenLabs voice). The resource id lives HERE, in the Models catalog table,
 * never in collection metadata: it is a Models concern, bound to a provider, with
 * its own lifecycle (prepare, re-prepare, stale, delete at purge).
 *
 * Key: `TENANT#{tenant}` / `LIBRARY#{collectionId}#{providerId}` — one row per
 * (collection, provider). `assetsDigest` is the digest of the item set the resource
 * was built from; a later item change marks the row `stale` without touching the
 * resource (runs keep using it).
 */

import { DynamoDBClient } from '@aws-sdk/client-dynamodb';
import {
    DeleteCommand,
    DynamoDBDocumentClient,
    GetCommand,
    PutCommand,
    QueryCommand,
} from '@aws-sdk/lib-dynamodb';

const client = DynamoDBDocumentClient.from(new DynamoDBClient({}), {
    marshallOptions: { removeUndefinedValues: true },
});
const TABLE_NAME = process.env.MODELS_CATALOG_TABLE_NAME ?? '';

export type PreparedResourceStatus = 'preparing' | 'ready' | 'failed' | 'stale';
export type LibraryKind = 'voice' | 'character' | 'style';

export interface PreparedResource {
    tenantId: string;
    collectionId: string;
    providerId: string;
    kind: LibraryKind;
    status: PreparedResourceStatus;
    /** The provider's id for the resource; absent while preparing or after a failure. */
    resourceId?: string | null;
    /** `sha256:` of the sorted item asset ids the resource was built from. */
    assetsDigest?: string | null;
    /** True when a person attached an existing provider resource: never deleted. */
    attached: boolean;
    /** The Integration secret that holds the provider key (the sweeper deletes with it). */
    secretArn?: string | null;
    error?: string | null;
    requestedBy?: string | null;
    createdAt: string;
    updatedAt: string;
}

const pk = (tenantId: string) => `TENANT#${tenantId}`;
const sk = (collectionId: string, providerId: string) => `LIBRARY#${collectionId}#${providerId}`;
const prefix = (collectionId: string) => `LIBRARY#${collectionId}#`;

function fromItem(item: Record<string, unknown>): PreparedResource {
    return {
        tenantId: String(item.tenant_id),
        collectionId: String(item.collection_id),
        providerId: String(item.provider_id),
        kind: item.kind as LibraryKind,
        status: item.status as PreparedResourceStatus,
        resourceId: (item.resource_id as string | undefined) ?? null,
        assetsDigest: (item.assets_digest as string | undefined) ?? null,
        attached: Boolean(item.attached),
        secretArn: (item.secret_arn as string | undefined) ?? null,
        error: (item.error as string | undefined) ?? null,
        requestedBy: (item.requested_by as string | undefined) ?? null,
        createdAt: String(item.created_at),
        updatedAt: String(item.updated_at),
    };
}

export async function getPreparedResource(
    tenantId: string,
    collectionId: string,
    providerId: string,
): Promise<PreparedResource | null> {
    const out = await client.send(
        new GetCommand({ TableName: TABLE_NAME, Key: { PK: pk(tenantId), SK: sk(collectionId, providerId) } }),
    );
    return out.Item ? fromItem(out.Item) : null;
}

/** Every provider's prepared resource for one collection. */
export async function listPreparedResources(tenantId: string, collectionId: string): Promise<PreparedResource[]> {
    const out = await client.send(
        new QueryCommand({
            TableName: TABLE_NAME,
            KeyConditionExpression: 'PK = :pk AND begins_with(SK, :prefix)',
            ExpressionAttributeValues: { ':pk': pk(tenantId), ':prefix': prefix(collectionId) },
        }),
    );
    return (out.Items ?? []).map(fromItem);
}

export async function putPreparedResource(resource: PreparedResource): Promise<void> {
    await client.send(
        new PutCommand({
            TableName: TABLE_NAME,
            Item: {
                PK: pk(resource.tenantId),
                SK: sk(resource.collectionId, resource.providerId),
                entity_type: 'PREPARED_RESOURCE',
                tenant_id: resource.tenantId,
                collection_id: resource.collectionId,
                provider_id: resource.providerId,
                kind: resource.kind,
                status: resource.status,
                resource_id: resource.resourceId ?? undefined,
                assets_digest: resource.assetsDigest ?? undefined,
                attached: resource.attached,
                secret_arn: resource.secretArn ?? undefined,
                error: resource.error ?? undefined,
                requested_by: resource.requestedBy ?? undefined,
                created_at: resource.createdAt,
                updated_at: resource.updatedAt,
            },
        }),
    );
}

export async function deletePreparedResource(
    tenantId: string,
    collectionId: string,
    providerId: string,
): Promise<void> {
    await client.send(
        new DeleteCommand({ TableName: TABLE_NAME, Key: { PK: pk(tenantId), SK: sk(collectionId, providerId) } }),
    );
}

/**
 * Runtime resource registry writer — the TypeScript twin of
 * `shared_utilities.runtime_registry.RuntimeResourceRegistry`.
 *
 * Every AWS or provider resource the Models service creates at runtime must be
 * recorded so the DeprovisionStack sweeper can delete it at teardown (AGENTS.md,
 * Backend rule 17). The sweeper is Python and reads rows of ONE shape from every
 * table in `Deprovision.SERVICE_TABLE_NAMES`; this writes exactly that shape into
 * the Models catalog table (`TENANT#{tenant}` / `RESOURCE#models#{type}#{id}`), so
 * the two registries stay interchangeable. Keep the field names in step with the
 * Python `RuntimeResource.to_item`.
 *
 * Registration is best-effort at the call site: a bookkeeping failure must never
 * fail the user's request (it is logged loudly instead), which is why the omission
 * is caught statically rather than at runtime.
 */

import { DynamoDBClient } from '@aws-sdk/client-dynamodb';
import { DeleteCommand, DynamoDBDocumentClient, PutCommand } from '@aws-sdk/lib-dynamodb';
import { Logger } from '@aws-lambda-powertools/logger';

const logger = new Logger({ serviceName: 'models-runtime-registry' });

const client = DynamoDBDocumentClient.from(new DynamoDBClient({}), {
    marshallOptions: { removeUndefinedValues: true },
});
const TABLE_NAME = process.env.MODELS_CATALOG_TABLE_NAME ?? '';

/** Mirrors `shared_utilities.runtime_registry.ResourceType` (values are sort-key material). */
export type RuntimeResourceType = 'higgsfield_custom_reference' | 'elevenlabs_voice';

/** Mirrors `DELETION_ORDER` for the types this service registers (before `secret`, 63). */
const DELETION_ORDER: Record<RuntimeResourceType, number> = {
    higgsfield_custom_reference: 62,
    elevenlabs_voice: 62,
};

const SERVICE = 'models';

export interface RuntimeResourceRecord {
    tenantId: string;
    resourceType: RuntimeResourceType;
    /** The id the provider deletes it by. */
    physicalId: string;
    /** The entity that owns it (the collection id). */
    parentEntityId: string;
    createdBy?: string;
    /** Type-specific deletion inputs; the provider types REQUIRE `secret_arn`. */
    extra: Record<string, unknown> & { secret_arn: string; endpoint?: string };
}

export function resourceSk(resourceType: RuntimeResourceType, physicalId: string): string {
    return `RESOURCE#${SERVICE}#${resourceType}#${physicalId}`;
}

/** Record a runtime resource. Idempotent (overwrites by key). Never throws. */
export async function registerRuntimeResource(record: RuntimeResourceRecord): Promise<void> {
    try {
        await client.send(
            new PutCommand({
                TableName: TABLE_NAME,
                Item: {
                    PK: `TENANT#${record.tenantId}`,
                    SK: resourceSk(record.resourceType, record.physicalId),
                    entity_type: 'RUNTIME_RESOURCE',
                    tenant_id: record.tenantId,
                    service: SERVICE,
                    resource_type: record.resourceType,
                    physical_id: record.physicalId,
                    deletion_order: DELETION_ORDER[record.resourceType],
                    created_at: new Date().toISOString(),
                    parent_entity_id: record.parentEntityId,
                    ...(record.createdBy ? { created_by: record.createdBy } : {}),
                    extra: record.extra,
                },
            }),
        );
    } catch (error) {
        logger.error('Runtime resource registration failed; the sweeper will not see this resource', {
            resourceType: record.resourceType,
            physicalId: record.physicalId,
            error: error instanceof Error ? error.message : String(error),
        });
    }
}

/** Remove the registry row after the resource is deleted on the normal path. Never throws. */
export async function deregisterRuntimeResource(
    tenantId: string,
    resourceType: RuntimeResourceType,
    physicalId: string,
): Promise<void> {
    try {
        await client.send(
            new DeleteCommand({
                TableName: TABLE_NAME,
                Key: { PK: `TENANT#${tenantId}`, SK: resourceSk(resourceType, physicalId) },
            }),
        );
    } catch (error) {
        logger.error('Runtime resource deregistration failed', {
            resourceType,
            physicalId,
            error: error instanceof Error ? error.message : String(error),
        });
    }
}

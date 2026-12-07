/**
 * Serialization Service (Legacy Stub)
 *
 * The nodeRegistryService was removed as part of the nodes-service migration
 * to an API-driven architecture. This module retains the type exports for
 * backward compatibility but all runtime functions throw until the full
 * migration to API-driven serialization is complete.
 *
 * @deprecated Use the Nodes API for configuration validation and serialization.
 */

/**
 * Serialized configuration format.
 */
export interface SerializedConfig {
  /** Node type ID */
  nodeTypeId: string;
  /** Node version */
  version: string;
  /** Serialized configuration data */
  data: Record<string, unknown>;
  /** Serialization timestamp */
  serializedAt: string;
}

const MIGRATION_MSG =
  'nodeRegistryService has been removed. Use the Nodes API (GET /nodes/{nodeId}) for node definitions.';

/** @deprecated Use the Nodes API for serialization. */
export function serializeConfig(): never {
  throw new Error(MIGRATION_MSG);
}

/** @deprecated Use the Nodes API for deserialization. */
export function deserializeConfig(): never {
  throw new Error(MIGRATION_MSG);
}

/** @deprecated Use the Nodes API for serialization. */
export function serializeToJson(): never {
  throw new Error(MIGRATION_MSG);
}

/** @deprecated Use the Nodes API for deserialization. */
export function deserializeFromJson(): never {
  throw new Error(MIGRATION_MSG);
}

/** @deprecated Use the Nodes API for validation. */
export function validateSerializedConfig(): never {
  throw new Error(MIGRATION_MSG);
}

/** @deprecated Use the Nodes API for migration. */
export function migrateSerializedConfig(): never {
  throw new Error(MIGRATION_MSG);
}

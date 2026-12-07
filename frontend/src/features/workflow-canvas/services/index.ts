/**
 * Workflow Canvas Services
 *
 * This module exports all services for the node form registry system.
 */

// Field Library
export { FIELD_LIBRARY, useField } from './fieldLibrary';
export type { FieldLibraryCategory, FieldLibraryField } from './fieldLibrary';

// Validation Library
export {
  VALIDATION_LIBRARY,
  composeValidation,
  mergeValidation,
  partialValidation,
} from './validationLibrary';
export type { ValidationLibraryCategory } from './validationLibrary';

// Serialization Service
export {
  serializeConfig,
  deserializeConfig,
  serializeToJson,
  deserializeFromJson,
  validateSerializedConfig,
  migrateSerializedConfig,
} from './serializer';
export type { SerializedConfig } from './serializer';

// Pipeline Serializer (API payload mapping)
export {
  serializePipeline,
  deserializePipeline,
  generateAlias,
  ensureUniqueAlias,
} from './pipelineSerializer';
export type { StoreNode, PipelineSettings, PipelinePayload } from './pipelineSerializer';

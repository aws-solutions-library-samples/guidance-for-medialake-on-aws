/**
 * Workflow Canvas Utilities
 */

export { jsonSchemaToZod } from './jsonSchemaToZod';
export type { JSONSchema7 } from './jsonSchemaToZod';
export { groupNodesByCategory } from './groupNodesByCategory';
export {
  pairCompatible,
  areTypesCompatible,
  isValidConnection,
  getCompatibleTargetHandles,
  SUPERTYPE_MAP,
  RESTRICTED_TYPES,
} from './connectionValidator';
export type { WorkflowNode } from './connectionValidator';
export { sanitizeName, recomputeDynamicOutputs } from './dynamicOutputs';
export type { DynamicOutputSpec } from './dynamicOutputs';
export {
  getLayoutedElements,
  hasOverlappingNodes,
  needsAutoLayout,
  autoLayoutIfNeeded,
  layoutOnOpen,
} from './autoLayout';
export type { LayoutDirection, LayoutRanker, LayoutOptions, OverlapOptions } from './autoLayout';

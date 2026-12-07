/**
 * Helpers for `integration_reference` node fields.
 *
 * The stored value is the bare integrationId string. A tagged object
 * (`{ integrationId }`) is also read, matching the deploy's
 * `extract_reference_id` in
 * backend/src/pipelines/workers/deploy_pipeline/integration_bindings.py.
 */

import type { NodeFieldDescriptor } from '../api/nodeTypes';

/** The integrationId a stored field value names, or null when unbound. */
export function integrationIdFromValue(value: unknown): string | null {
  if (typeof value === 'string') return value.trim() ? value : null;
  if (value && typeof value === 'object') {
    const id = (value as Record<string, unknown>).integrationId;
    if (typeof id === 'string' && id.trim()) return id;
  }
  return null;
}

/**
 * Names of the top-level `integration_reference` fields that are `required` but
 * have no integration bound.
 *
 * Keyed on the DESCRIPTOR's `required` flag rather than the config schema,
 * because that flag is what the deploy enforces (INTEGRATION_NOT_CONFIGURED) and
 * a manifest's config schema need not list the field. Only top-level fields are
 * checked — the deploy reads bindings from the top level of the configuration.
 */
export function unboundRequiredIntegrationFields(
  fields: readonly NodeFieldDescriptor[],
  values: Record<string, unknown>,
  isVisible: (field: NodeFieldDescriptor) => boolean = () => true
): string[] {
  return fields
    .filter(
      (field) =>
        field.type === 'integration_reference' &&
        field.required &&
        isVisible(field) &&
        integrationIdFromValue(values[field.name]) === null
    )
    .map((field) => field.name);
}

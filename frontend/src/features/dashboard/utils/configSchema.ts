/**
 * configSchema — numeric-field extraction from widget configSchema.
 *
 * The server widget catalog exposes configSchema as a JSON-Schema-shaped
 * object (`{ type: "object", properties: {...} }`). The settings popover
 * renders its numeric fields; non-numeric fields (e.g. workflow-status's
 * `status` array) belong to the filter slot and are skipped.
 */

/** One numeric field extracted from a widget definition's configSchema. */
export interface NumericConfigField {
  key: string;
  min?: number;
  max?: number;
  default?: number;
}

interface RawSchemaProperty {
  type?: string;
  minimum?: number;
  maximum?: number;
  default?: unknown;
}

/** Extract the numeric (integer/number) fields from a raw configSchema. */
export function extractNumericConfigFields(
  configSchema: Record<string, unknown> | undefined
): NumericConfigField[] {
  const properties = (configSchema?.properties ?? {}) as Record<string, RawSchemaProperty>;
  return Object.entries(properties)
    .filter(([, prop]) => prop?.type === 'integer' || prop?.type === 'number')
    .map(([key, prop]) => ({
      key,
      min: prop.minimum,
      max: prop.maximum,
      default: typeof prop.default === 'number' ? prop.default : undefined,
    }));
}

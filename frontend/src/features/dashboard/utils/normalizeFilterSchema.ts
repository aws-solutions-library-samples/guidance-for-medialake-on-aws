/**
 * normalizeFilterSchema
 *
 * The server catalog stores filterSchema as a JSON Schema object
 * (`{ type: "object", properties: { ... } }`), but WidgetFilterSlot renders from
 * a flat field map. This unwraps `properties`.
 *
 * Anything else — a missing schema, a non-object, or an envelope without
 * `properties` — normalizes to no filters rather than being passed through as
 * if it were already a field map. A stray top-level key would otherwise be
 * treated as a filter field named `type`.
 */

import type { FilterFieldSchema } from '../api/types';

type RawFilterSchema = Record<string, unknown>;

export function normalizeFilterSchema(raw: RawFilterSchema): Record<string, FilterFieldSchema> {
  if (!raw || typeof raw !== 'object') return {};
  // `typeof [] === 'object'`, so arrays need their own guard — otherwise
  // `properties: []` casts to a field map whose keys are numeric indices.
  if (!raw.properties || typeof raw.properties !== 'object' || Array.isArray(raw.properties)) {
    return {};
  }
  return raw.properties as Record<string, FilterFieldSchema>;
}

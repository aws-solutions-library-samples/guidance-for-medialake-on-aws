/**
 * Field filters in the browse URL, so a reload or a shared link keeps them.
 *
 * The URL carries `type` and `fields` (`{"country": ["France"]}`). Fields are only
 * meaningful with exactly one type (the server refuses them otherwise), so they are
 * written only alongside a single type, and an unreadable `fields` value is dropped.
 */

export type FieldFilters = Record<string, string[]>;

/** The search params that describe the store's type and field selection. */
export function fieldFilterSearch(
  type: string | undefined,
  fields: FieldFilters
): { type?: string; fields?: FieldFilters } {
  if (!type) return { type: undefined, fields: undefined };
  const kept = cleanFieldFilters(fields);
  return { type, fields: Object.keys(kept).length ? kept : undefined };
}

/** Only non-empty string lists under non-empty names, sorted so equal selections compare equal. */
export function cleanFieldFilters(value: unknown): FieldFilters {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
  const out: FieldFilters = {};
  for (const name of Object.keys(value).sort()) {
    const raw = (value as Record<string, unknown>)[name];
    if (!name.trim() || !Array.isArray(raw)) continue;
    const values = [...new Set(raw.filter((v): v is string => typeof v === 'string' && v !== ''))];
    if (values.length) out[name] = values.sort();
  }
  return out;
}

export function sameFieldFilters(
  a: FieldFilters | undefined,
  b: FieldFilters | undefined
): boolean {
  return JSON.stringify(cleanFieldFilters(a)) === JSON.stringify(cleanFieldFilters(b));
}

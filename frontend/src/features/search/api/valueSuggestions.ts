/**
 * `POST /search/suggestions` — the value picker behind inline `@` tokens.
 *
 * The route answers two shapes on one path, selected by whether `fieldId` is present:
 *
 * - **omitted** → `{ fields: [{ fieldId, label, values }] }` for every suggestible field the
 *   profile declares. **One** OpenSearch round trip regardless of field count — one `terms`
 *   aggregation each in a single body. This is what makes value-first completion (`@mp4`,
 *   field inferred) affordable; a call per field would put a request per field behind every
 *   debounce interval.
 * - **given** → `{ fieldId, values }` for that one field, which is what `@format:` needs once
 *   the user has named the field.
 *
 * Both are normalized here onto the same grouped shape, so the picker has one code path and
 * the token resolver has one lookup structure. The narrow form is simply a single group.
 *
 * ## No counts
 *
 * The route deliberately returns none: a count here would leak cardinality across
 * the authorization boundary before the result set has been filtered. So a row shows a value
 * and its field, never "mp4 (1,204)".
 */

import { api } from '@/shared/api';

/** One field's matching values, in the profile's own declaration order. */
export interface ValueSuggestionGroup {
  fieldId: string;
  /**
   * The server's human label, or `null` when it has none.
   *
   * `null` rather than the field id on purpose — the client owns a label chain (i18n key →
   * server label → humanized id) in `facet-labels.ts`, and a server-sent id would pre-empt
   * its first two steps.
   */
  label?: string | null;
  values: string[];
}

export interface ValueSuggestions {
  groups: ValueSuggestionGroup[];
}

interface Envelope<T> {
  data: T;
}

interface BroadResponse {
  fields?: { fieldId: string; label?: string | null; values?: string[] }[];
}

interface NarrowResponse {
  fieldId?: string;
  values?: string[];
}

/** Query key factory. The field name **as typed** is part of the key, not the resolved id. */
export const valueSuggestionKeys = {
  all: ['search', 'valueSuggestions'] as const,
  list: (args: { prefix: string; field?: string | null; profileId?: string }) =>
    [
      ...valueSuggestionKeys.all,
      { prefix: args.prefix, field: args.field ?? null, profileId: args.profileId ?? null },
    ] as const,
};

/**
 * Fetch value suggestions, normalizing both response shapes onto groups.
 *
 * `fieldId` is **omitted from the body entirely** when absent rather than sent as `null` or
 * `''`: the route treats an explicit empty string as a malformed request precisely so that a
 * caller which meant "every field" cannot accidentally look like one which meant "this one".
 *
 * A group with no values is dropped, so the picker never renders an empty heading.
 */
export async function fetchValueSuggestions({
  prefix,
  fieldId,
  profileId,
  limit,
  signal,
}: {
  prefix: string;
  fieldId?: string;
  profileId?: string;
  limit?: number;
  signal?: AbortSignal;
}): Promise<ValueSuggestions> {
  const body: Record<string, unknown> = { prefix };
  if (fieldId) body.fieldId = fieldId;
  if (profileId) body.profileId = profileId;
  if (limit !== undefined) body.limit = limit;

  const response = await api.post<Envelope<BroadResponse & NarrowResponse>>(
    'search/suggestions',
    body,
    { signal }
  );
  const data = response.data;

  if (fieldId) {
    const values = data.values ?? [];
    return { groups: values.length > 0 ? [{ fieldId, values }] : [] };
  }

  const groups = (data.fields ?? [])
    .map((field) => ({
      fieldId: field.fieldId,
      label: field.label ?? null,
      values: field.values ?? [],
    }))
    .filter((group) => group.values.length > 0);
  return { groups };
}

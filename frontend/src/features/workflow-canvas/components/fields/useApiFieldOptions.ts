/**
 * useApiFieldOptions — resolves a field's `api:` options source.
 *
 * A field descriptor may declare `options_source: "api:/<path>?fields=<value>,<label>"`.
 * The options are fetched at render time from the referenced API path instead
 * of being embedded statically. The `fields` query hint names the value/label
 * keys to read from each returned item (snake_case is mapped to the camelCase
 * the API serializes).
 *
 * Two more hints make a source depend on, and fill, its siblings:
 *
 * - `{sibling}` anywhere in the path or query carries that sibling's current value
 *   (URL-encoded): `api:/integrations/options?integrationId={integrationId}`.
 *   While the sibling is empty nothing is fetched and the field reports that it is
 *   waiting for it.
 * - `sets=target:key,…` names siblings to fill from the chosen option: picking an
 *   option sets `target` to the picked item's `key` ({@link siblingValuesFromPick}).
 *
 * `fields` and `sets` are hints for the form, not parameters of the endpoint, so
 * neither is sent with the request.
 *
 * The source path is whatever the manifest declares, so routing options through a
 * pipelines/nodes-owned endpoint (vs. a domain API like connectors) is controlled
 * by the manifest — the permission model can be decoupled without touching this
 * hook.
 */

import { useContext, useMemo } from 'react';
import { QueryClient, QueryClientContext, useQueries, useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiListResponse } from '@/shared/api';
import { workflowCanvasKeys } from '../../api/nodeKeys';

export interface FetchedOption {
  value: string;
  label: string;
  /** The item the option was read from, for `sets=` (sibling values filled on pick). */
  item: Record<string, unknown>;
}

/** One `sets=target:key` pair: picking an option sets sibling `target` to `item[key]`. */
export interface SiblingSetter {
  target: string;
  key: string;
}

function snakeToCamel(input: string): string {
  return input.replace(/_([a-z0-9])/g, (_, ch: string) => ch.toUpperCase());
}

/** `{sibling}` in an options source. */
const PLACEHOLDER = /\{([A-Za-z_][A-Za-z0-9_]*)\}/g;

/** The sibling names an options source carries as `{sibling}` placeholders. */
export function optionsSourcePlaceholders(source: string): string[] {
  return Array.from(new Set(Array.from(source.matchAll(PLACEHOLDER), (m) => m[1]!)));
}

/** A sibling value that cannot be carried: nothing chosen yet. */
function isEmptyDependency(value: unknown): boolean {
  return (
    value === undefined ||
    value === null ||
    value === '' ||
    (Array.isArray(value) && value.length === 0)
  );
}

/**
 * Substitute every `{sibling}` with the sibling's current value, URL-encoded.
 *
 * `waitingFor` lists the placeholders whose sibling is still empty; the source is
 * then not requestable and `source` is `null`.
 */
export function resolveOptionsSource(
  source: string,
  siblingValues: Record<string, unknown> = {}
): { source: string | null; waitingFor: string[] } {
  const waitingFor = optionsSourcePlaceholders(source).filter((name) =>
    isEmptyDependency(siblingValues[name])
  );
  if (waitingFor.length > 0) return { source: null, waitingFor };
  return {
    source: source.replace(PLACEHOLDER, (_, name: string) =>
      encodeURIComponent(String(siblingValues[name]))
    ),
    waitingFor,
  };
}

/** The `sets=target:key,…` pairs an options source declares (empty when none). */
export function parseSiblingSetters(source: string): SiblingSetter[] {
  const query = source.split('?')[1] ?? '';
  const out: SiblingSetter[] = [];
  for (const raw of new URLSearchParams(query).getAll('sets')) {
    for (const pair of raw.split(',')) {
      const [target, key] = pair.split(':').map((part) => part.trim());
      if (target && key) out.push({ target, key });
    }
  }
  return out;
}

/**
 * The sibling values a picked option fills: `{ target: item[key] }` per `sets=` pair.
 * A key the item does not carry (null or absent) clears the target, so a value filled
 * from a previously picked option never survives the new pick (a stale bucket region
 * would otherwise be sent with the next bucket, and it cannot be edited afterwards).
 */
export function siblingValuesFromPick(
  setters: readonly SiblingSetter[],
  item: Record<string, unknown> | undefined
): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (!item) return out;
  for (const { target, key } of setters) {
    const value = item[key] ?? item[snakeToCamel(key)];
    out[target] = value ?? undefined;
  }
  return out;
}

/**
 * Parse an `api:` options source into a request path and the value/label
 * keys used to map each returned item. Leading slashes are stripped because
 * the shared `api` client uses a `prefixUrl`. The form-only hints (`fields`,
 * `sets`) are read here and left out of the request.
 */
export function parseApiOptionsSource(source: string): {
  path: string;
  valueKey: string;
  labelKey: string;
} {
  const raw = source.slice('api:'.length).replace(/^\/+/, '');
  const [pathPart, queryPart] = raw.split('?');
  let valueKey = 'id';
  let labelKey = 'name';
  const params = new URLSearchParams(queryPart ?? '');
  const fields = params.get('fields');
  if (fields) {
    const [v, l] = fields
      .split(',')
      .map((f) => f.trim())
      .filter(Boolean);
    if (v) valueKey = snakeToCamel(v);
    if (l) labelKey = snakeToCamel(l);
  }
  params.delete('fields');
  params.delete('sets');
  // Registry lists default to small pages (20). An options dropdown needs the
  // realistic full set, so ask for a generous page unless the manifest already
  // sized it — otherwise a configured value beyond page one looks "missing".
  if (!params.has('pageSize')) params.set('pageSize', '100');
  return { path: `${pathPart}?${params.toString()}`, valueKey, labelKey };
}

function readString(item: Record<string, unknown>, ...keys: string[]): string | undefined {
  for (const key of keys) {
    const val = item[key];
    if (val != null && (typeof val === 'string' || typeof val === 'number')) {
      return String(val);
    }
  }
  return undefined;
}

/**
 * Fetch and normalize options for an `api:` field options source.
 *
 * Disabled (no request) when the source is not an `api:` source, and while a
 * `{sibling}` it carries is empty — then `isWaiting` is true and `waitingFor`
 * names the siblings. The query key holds the RESOLVED source, so a changed
 * sibling value is a different list rather than a stale cached one.
 */
export function useApiFieldOptions(
  optionsSource?: string,
  siblingValues: Record<string, unknown> = {}
) {
  const isApiSource = !!optionsSource && optionsSource.startsWith('api:');
  const { source: resolved, waitingFor } = isApiSource
    ? resolveOptionsSource(optionsSource as string, siblingValues)
    : { source: null, waitingFor: [] as string[] };
  const enabled = isApiSource && resolved !== null;
  const parsed = useMemo(() => (resolved ? parseApiOptionsSource(resolved) : null), [resolved]);

  const query = useQuery({
    ...apiFieldOptionsQuery(resolved ?? optionsSource ?? '', parsed),
    enabled,
  });

  return { ...query, isWaiting: isApiSource && resolved === null, waitingFor };
}

/**
 * value → label for every `api:` source given, from the same cached queries the
 * fields use, so a summary or a card names a connector instead of showing its id.
 * A source still loading contributes nothing; the caller shows the raw value then.
 */
export function useApiOptionLabels(optionsSources: readonly string[]): Map<string, string> {
  // A source still carrying a `{sibling}` needs that sibling's value, which a label
  // lookup does not have; it is left out rather than fetched with the braces.
  const sources = [
    ...new Set(optionsSources.filter((s) => s.startsWith('api:') && !s.includes('{'))),
  ].sort();
  // Labels are a nicety: a tree with no QueryClient (a bare test render) gets none
  // rather than an error, through a detached client whose queries never run.
  const client = useContext(QueryClientContext);
  const results = useQueries(
    {
      queries: sources.map((source) => ({
        ...apiFieldOptionsQuery(source, parseApiOptionsSource(source)),
        enabled: !!client,
      })),
    },
    client ?? detachedClient()
  );
  const labels = new Map<string, string>();
  for (const result of results) {
    for (const option of result.data ?? []) labels.set(option.value, option.label);
  }
  return labels;
}

let detached: QueryClient | null = null;
function detachedClient(): QueryClient {
  detached ??= new QueryClient();
  return detached;
}

function apiFieldOptionsQuery(
  optionsSource: string,
  parsed: ReturnType<typeof parseApiOptionsSource> | null
) {
  return {
    queryKey: workflowCanvasKeys.custom('field-options', optionsSource),
    staleTime: 5 * 60 * 1000,
    queryFn: async (): Promise<FetchedOption[]> => {
      const { path, valueKey, labelKey } = parsed as ReturnType<typeof parseApiOptionsSource>;
      const response = await api.get<ApiListResponse<Record<string, unknown>>>(path);
      const items = response.data.items ?? [];
      return items
        .map((item) => {
          const value = readString(item, valueKey, 'id', 'connectorId', 'pipelineId', 'value');
          const label = readString(item, labelKey, 'name', 'label', 'title') ?? value;
          return { value: value ?? '', label: label ?? value ?? '', item };
        })
        .filter((opt) => opt.value !== '');
    },
    // Field-options failures render an inline error rather than bubbling to an
    // error boundary.
    throwOnError: false,
    retry: 1,
  };
}

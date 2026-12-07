/**
 * Data Grid — URL search-param (de)serialization (P2).
 *
 * Produces SYMMETRIC transforms for sort + column filters so a grid's view state
 * round-trips through the URL — the fix for the asset-route asymmetry the spec
 * warns about: an inbound `.split(',')` with no outbound `.join(',')`
 * makes a URL un-shareable. Param values use the columns' (untranslated) ids, so
 * URLs are locale-stable, and are emitted in column-definition order so the
 * serialized output is canonical regardless of the filter-array order.
 *
 * `parse(serialize(state))` is an identity for STRING-valued filters (the common
 * case). Known, intentional lossiness: a multiselect value must not contain the
 * `,` delimiter; scalar values are stringified (numbers/booleans come back as
 * strings); a column id must not start with `-` or contain `,`. Keep filter
 * values to `string | string[]` and ids to plain identifiers to stay faithful.
 *
 * Format:
 *   sort      → `?sort=field` (asc) / `?sort=-field` (desc), comma-joined multi
 *   filter X  → `?f_X=a,b,c` (multiselect → array; select/text → scalar)
 */

import { z } from 'zod';
import type { ColumnFiltersState, SortingState } from '@tanstack/react-table';
import type { DataGridColumnDef } from '../types';

export const SORT_PARAM = 'sort';
export const filterParam = (id: string) => `f_${id}`;

type FilterKind = 'multiselect' | 'scalar';

/** Map of filterable column id → whether its value is an array (multiselect) or scalar. */
function filterKinds<TRow>(columns: DataGridColumnDef<TRow>[]): Map<string, FilterKind> {
  const kinds = new Map<string, FilterKind>();
  for (const col of columns) {
    const id = col.id;
    const filter = col.meta?.filter;
    if (id && filter) kinds.set(id, filter.type === 'multiselect' ? 'multiselect' : 'scalar');
  }
  return kinds;
}

export function serializeSorting(sorting: SortingState): string | undefined {
  if (!sorting.length) return undefined;
  return sorting.map((s) => (s.desc ? `-${s.id}` : s.id)).join(',');
}

export function parseSorting(raw: unknown): SortingState {
  if (typeof raw !== 'string' || !raw) return [];
  return raw
    .split(',')
    .filter(Boolean)
    .map((tok) => {
      const desc = tok.startsWith('-');
      return { id: desc ? tok.slice(1) : tok, desc };
    });
}

export interface GridSearchAdapter {
  /** Search-param object for the current state (empty values omitted). */
  serialize: (state: {
    sorting: SortingState;
    columnFilters: ColumnFiltersState;
  }) => Record<string, string>;
  /** Inverse of `serialize` — filters come back in column order. */
  parse: (search: Record<string, unknown>) => {
    sorting: SortingState;
    columnFilters: ColumnFiltersState;
  };
  /**
   * A zod object for TanStack Router `validateSearch`. Uses `.loose()` so unknown
   * params pass through — safe to use standalone or spread into a route's schema.
   */
  schema: z.ZodType<Record<string, unknown>>;
}

export function createGridSearchSchema<TRow>(
  columns: DataGridColumnDef<TRow>[]
): GridSearchAdapter {
  const kinds = filterKinds(columns);

  const serialize = (state: { sorting: SortingState; columnFilters: ColumnFiltersState }) => {
    const params: Record<string, string> = {};
    const sort = serializeSorting(state.sorting);
    if (sort) params[SORT_PARAM] = sort;
    // Emit in column-definition order (not filter-array order) so the output is
    // canonical — the controller reorders columnFilters when a filter is re-edited.
    const valueById = new Map(state.columnFilters.map((f) => [f.id, f.value]));
    for (const id of kinds.keys()) {
      if (!valueById.has(id)) continue;
      const value = valueById.get(id);
      if (Array.isArray(value)) {
        if (value.length) params[filterParam(id)] = value.map(String).join(',');
      } else if (value != null && value !== '') {
        params[filterParam(id)] = String(value);
      }
    }
    return params;
  };

  const parse = (search: Record<string, unknown>) => {
    const columnFilters: ColumnFiltersState = [];
    for (const [id, kind] of kinds) {
      const raw = search[filterParam(id)];
      if (typeof raw !== 'string' || raw === '') continue;
      columnFilters.push({
        id,
        value: kind === 'multiselect' ? raw.split(',').filter(Boolean) : raw,
      });
    }
    return { sorting: parseSorting(search[SORT_PARAM]), columnFilters };
  };

  const shape: Record<string, z.ZodType> = { [SORT_PARAM]: z.string().optional() };
  for (const id of kinds.keys()) shape[filterParam(id)] = z.string().optional();
  // `.loose()` passes unknown params THROUGH (default `z.object` strips them), so
  // a route can use this standalone without dropping its own non-grid params.
  const schema = z.object(shape).loose() as unknown as z.ZodType<Record<string, unknown>>;

  return { serialize, parse, schema };
}

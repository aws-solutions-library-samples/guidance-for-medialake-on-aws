/**
 * "Start from current search": turn the user's search filters into a rule document.
 *
 * A rule is a boolean tree over the exact-matchable fields of the rule catalog, not a search.
 * Facet selections, ranges and presence filters on fields the catalog has convert cleanly.
 * Everything else does not, and is returned in `unconverted` so the editor can say so instead
 * of saving a rule that is silently wider than the search it came from: the query text,
 * semantic retrieval, the entity selection, a scope the target cannot hold, and any facet
 * the catalog does not offer or offers without the needed operator.
 */

import type { SearchFilters } from '@/features/search/types';
import type {
  RuleClause,
  RuleDocument,
  RuleFieldCatalog,
  RuleFieldDef,
  RuleLeaf,
  RuleRangeLeaf,
} from '../types';
import { RULE_SCHEMA_VERSION, fieldById } from './document';

export type UnconvertedKind =
  'QUERY' | 'SEMANTIC' | 'ENTITIES' | 'SCOPE' | 'FIELD' | 'VALUE' | 'PRESENCE';

export interface UnconvertedPart {
  kind: UnconvertedKind;
  /** The field id, the query text or the scope the part is about. */
  detail: string;
}

export interface SearchConversion {
  document: RuleDocument;
  unconverted: UnconvertedPart[];
}

/** The document kinds a rule target can hold. */
const SCOPE_BY_TARGET = { asset: ['asset'], entity: ['entity'] } as const;

function convertValues(
  field: RuleFieldDef,
  values: string[]
): { converted: (string | number | boolean)[]; rejected: string[] } {
  const converted: (string | number | boolean)[] = [];
  const rejected: string[] = [];
  for (const value of values) {
    if (field.type === 'integer') {
      const n = Number(value);
      if (Number.isInteger(n)) converted.push(n);
      else rejected.push(value);
    } else if (field.type === 'boolean') {
      if (value === 'true' || value === 'false') converted.push(value === 'true');
      else rejected.push(value);
    } else {
      converted.push(value);
    }
  }
  return { converted, rejected };
}

function convertBound(field: RuleFieldDef, text: string | undefined): string | number | undefined {
  if (!text) return undefined;
  if (field.type === 'integer' || field.type === 'float') {
    const n = Number(text);
    return Number.isFinite(n) ? n : undefined;
  }
  return text;
}

export function convertSearchToRule(
  filters: SearchFilters,
  catalog: RuleFieldCatalog
): SearchConversion {
  const target = catalog.target;
  const clauses: RuleClause[] = [];
  const unconverted: UnconvertedPart[] = [];

  const query = filters.query?.trim();
  if (query) unconverted.push({ kind: 'QUERY', detail: query });
  if (filters.semantic) unconverted.push({ kind: 'SEMANTIC', detail: '' });
  if (filters.entities?.ids?.length || filters.entities?.typeIds?.length) {
    unconverted.push({ kind: 'ENTITIES', detail: '' });
  }
  for (const type of filters.types ?? []) {
    if (!(SCOPE_BY_TARGET[target] as readonly string[]).includes(type)) {
      unconverted.push({ kind: 'SCOPE', detail: type });
    }
  }

  for (const [fieldId, selected] of Object.entries(filters.facetValues ?? {})) {
    if (!selected?.length) continue;
    const field = fieldById(catalog, fieldId);
    if (!field?.operators.includes('in')) {
      unconverted.push({ kind: 'FIELD', detail: fieldId });
      continue;
    }
    const { converted, rejected } = convertValues(field, selected);
    for (const value of rejected)
      unconverted.push({ kind: 'VALUE', detail: `${fieldId}: ${value}` });
    if (converted.length) clauses.push({ field: fieldId, op: 'in', value: converted });
  }

  for (const [fieldId, range] of Object.entries(filters.facetRanges ?? {})) {
    if (!range?.min && !range?.max) continue;
    const field = fieldById(catalog, fieldId);
    if (!field?.operators.includes('range')) {
      unconverted.push({ kind: 'FIELD', detail: fieldId });
      continue;
    }
    const leaf: RuleRangeLeaf = { field: fieldId, op: 'range' };
    const gte = convertBound(field, range.min);
    const lte = convertBound(field, range.max);
    if (gte !== undefined) leaf.gte = gte;
    if (lte !== undefined) leaf.lte = lte;
    if (gte === undefined && lte === undefined) {
      unconverted.push({ kind: 'VALUE', detail: fieldId });
    } else {
      clauses.push(leaf);
    }
  }

  for (const [fieldId, mode] of Object.entries(filters.facetPresence ?? {})) {
    if (!mode) continue;
    const field = fieldById(catalog, fieldId);
    if (!field?.operators.includes('exists')) {
      unconverted.push({ kind: 'PRESENCE', detail: fieldId });
      continue;
    }
    const exists: RuleLeaf = { field: fieldId, op: 'exists' };
    clauses.push(mode === 'exists' ? exists : { op: 'not', clause: exists });
  }

  return {
    document: {
      schemaVersion: RULE_SCHEMA_VERSION,
      target,
      match: { op: 'and', clauses },
    },
    unconverted,
  };
}

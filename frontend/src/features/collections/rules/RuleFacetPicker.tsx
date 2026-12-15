/**
 * RuleFacetPicker: pick rule values from what the library actually holds.
 *
 * The same `SearchFacetPanel` the search page uses, fed by `useContentSearch`, but wired to the
 * rule document instead of the search store: a ticked value adds to (or removes from) the `in`
 * condition on that field at the top level of the rule, and a range edits its `range`
 * condition. Only facets whose id is a field of the rule catalog are offered, because a facet
 * Search cannot match exactly would produce a condition it rejects.
 *
 * The query only runs while the picker is open.
 */

import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { SearchFacetPanel, useContentSearch } from '@/features/search';
import type { SearchFacets } from '@/features/search/types';
import type { RuleClause, RuleDocument, RuleFieldCatalog, RuleGroup } from '../types';
import { fieldById, isLeaf, parseBound, parseInValues, selectionFromDocument } from './document';

export interface RuleFacetPickerProps {
  value: RuleDocument;
  onChange: (next: RuleDocument) => void;
  catalog: RuleFieldCatalog | undefined;
  isDisabled?: boolean;
}

const RELEVANCE = { field: 'relevance', order: 'desc' } as const;

function withTopLevel(
  document: RuleDocument,
  fieldId: string,
  op: 'in' | 'range',
  next: RuleClause | null
): RuleDocument {
  const group = document.match as RuleGroup;
  const clauses = group.clauses ?? [];
  const at = clauses.findIndex((c) => isLeaf(c) && c.field === fieldId && c.op === op);
  let updated: RuleClause[];
  if (at >= 0) {
    updated = next
      ? clauses.map((c, i) => (i === at ? next : c))
      : clauses.filter((_, i) => i !== at);
  } else {
    updated = next ? [...clauses, next] : clauses;
  }
  return { ...document, match: { ...group, clauses: updated } };
}

export function RuleFacetPicker({ value, onChange, catalog, isDisabled }: RuleFacetPickerProps) {
  const { t } = useI18n(['collections', 'common']);
  const [isOpen, setIsOpen] = useState(false);
  const target = value.target;

  const filters = useMemo(() => ({ query: '', types: [target] as string[] }), [target]);
  const search = useContentSearch(filters, RELEVANCE, 1, { enabled: isOpen && !isDisabled });
  const facets: SearchFacets | undefined = search.data?.pages[0]?.facets;

  const offered = useMemo(() => {
    const out: SearchFacets = {};
    for (const [id, facet] of Object.entries(facets ?? {})) {
      const field = fieldById(catalog, id);
      if (!field) continue;
      if (facet.control === 'multiselect' && field.operators.includes('in')) out[id] = facet;
      if (facet.control === 'range' && field.operators.includes('range')) out[id] = facet;
    }
    return out;
  }, [facets, catalog]);

  const { facetValues, facetRanges } = useMemo(() => selectionFromDocument(value), [value]);

  const toggleValue = (fieldId: string, text: string) => {
    const field = fieldById(catalog, fieldId);
    const current = facetValues[fieldId] ?? [];
    const next = current.includes(text) ? current.filter((v) => v !== text) : [...current, text];
    const parsed = parseInValues(next.join(','), field?.type);
    onChange(
      withTopLevel(
        value,
        fieldId,
        'in',
        parsed.length ? { field: fieldId, op: 'in', value: parsed } : null
      )
    );
  };

  const setRange = (fieldId: string, range: { min?: string; max?: string }) => {
    const field = fieldById(catalog, fieldId);
    const gte = parseBound(range.min ?? '', field?.type);
    const lte = parseBound(range.max ?? '', field?.type);
    onChange(
      withTopLevel(
        value,
        fieldId,
        'range',
        gte === undefined && lte === undefined
          ? null
          : {
              field: fieldId,
              op: 'range',
              ...(gte !== undefined ? { gte } : {}),
              ...(lte !== undefined ? { lte } : {}),
            }
      )
    );
  };

  return (
    <div className="space-y-2" data-testid="rule-facet-picker">
      <Button
        variant="ghost"
        size="sm"
        onPress={() => setIsOpen((open) => !open)}
        aria-expanded={isOpen}
        isDisabled={isDisabled}
        data-testid="rule-facet-toggle"
      >
        {isOpen ? t('RULES.FACETS_HIDE') : t('RULES.FACETS_SHOW')}
      </Button>
      {isOpen &&
        (search.isLoading ? (
          <p className="text-sm text-[var(--color-text-secondary)]">{t('RULES.FACETS_LOADING')}</p>
        ) : search.isError ? (
          <p role="alert" className="text-sm text-[var(--color-danger)]">
            {t('RULES.FACETS_ERROR')}
          </p>
        ) : Object.keys(offered).length === 0 ? (
          <p className="text-sm text-[var(--color-text-secondary)]">{t('RULES.FACETS_NONE')}</p>
        ) : (
          <SearchFacetPanel
            facets={offered}
            facetValues={facetValues}
            facetRanges={facetRanges}
            onToggleValue={toggleValue}
            onSetRange={setRange}
            className="max-h-72 overflow-y-auto rounded-md border border-[var(--color-border)] p-3"
          />
        ))}
    </div>
  );
}

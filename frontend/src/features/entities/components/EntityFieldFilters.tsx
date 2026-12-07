/**
 * The Filters panel's metadata field section: one checkbox list per filterable field of
 * the ONE selected entity type, each value with the number of entities that hold it.
 *
 * Values and counts come from `GET /entities/facets?type=` under the panel's pending
 * selection, so a count answers "how many would this value add" before Apply. A field's
 * own selection does not narrow its own list (the server leaves it out of that field's
 * counts), so choosing France still shows the other countries.
 */

import { Checkbox, CheckboxGroup } from '@/config/design-system';
import { ListFilter } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useEntityFieldFacets } from '../api';
import { humanizeFieldName } from './entity-metadata-model';
import { lifecycleStateParam } from '../model/entitySort';
import type { IdentityLifecycleState } from '../types';

export interface EntityFieldFiltersProps {
  /** The selected entity types. Fields show only when exactly one is selected. */
  entityTypes: string[];
  value: Record<string, string[]>;
  onChange: (next: Record<string, string[]>) => void;
  /** The pending lifecycle selection, so counts match what Apply would show. */
  lifecycleStates: readonly IdentityLifecycleState[];
}

export function EntityFieldFilters({
  entityTypes,
  value,
  onChange,
  lifecycleStates,
}: EntityFieldFiltersProps) {
  const { t } = useI18n(['entities', 'common']);
  const type = entityTypes.length === 1 ? entityTypes[0] : undefined;
  const facets = useEntityFieldFacets({
    type,
    fields: value,
    lifecycleState: lifecycleStateParam(lifecycleStates),
  });
  const fields = (facets.data?.fields ?? []).filter((field) => field.filterable);

  if (!type) {
    return (
      <div className="space-y-2" data-testid="entity-field-filters">
        <h3 className="flex items-center gap-2 text-sm font-semibold text-text">
          <ListFilter className="h-4 w-4" />
          {t('FILTER.FIELDS')}
        </h3>
        <p className="text-xs text-text-secondary">{t('FILTER.FIELDS_NEED_ONE_TYPE')}</p>
      </div>
    );
  }
  if (facets.isError) {
    return (
      <p className="text-xs text-text-secondary" data-testid="entity-field-filters">
        {t('FILTER.FIELDS_UNAVAILABLE')}
      </p>
    );
  }
  if (fields.length === 0) return null;

  const setField = (name: string, values: string[]) => {
    const next = { ...value };
    if (values.length > 0) next[name] = values;
    else delete next[name];
    onChange(next);
  };

  return (
    <div className="space-y-4" data-testid="entity-field-filters">
      <h3 className="flex items-center gap-2 text-sm font-semibold text-text">
        <ListFilter className="h-4 w-4" />
        {t('FILTER.FIELDS')}
      </h3>
      {fields.map((field) => {
        const label = humanizeFieldName(field.name);
        const selected = value[field.name] ?? [];
        // A selected value with no count left (another field narrowed it away) stays
        // listed, so it can still be cleared.
        const listed = new Set(field.values.map((row) => String(row.value)));
        const orphans = selected.filter((v) => !listed.has(v));
        return (
          <div key={field.name} className="space-y-2">
            <p className="text-xs font-medium text-text-secondary">{label}</p>
            {field.values.length === 0 && orphans.length === 0 ? (
              <p className="text-xs text-text-secondary">{t('FILTER.NO_VALUES')}</p>
            ) : (
              <CheckboxGroup
                aria-label={label}
                value={selected}
                onChange={(values) => setField(field.name, values)}
                className="flex flex-row flex-wrap gap-3"
              >
                {field.values.map((row) => (
                  <Checkbox
                    key={String(row.value)}
                    value={String(row.value)}
                    data-testid={`entity-field-filter-${field.name}-${String(row.value)}`}
                  >
                    <span className="text-sm">
                      {String(row.value)} <span className="text-text-secondary">({row.count})</span>
                    </span>
                  </Checkbox>
                ))}
                {orphans.map((v) => (
                  <Checkbox key={v} value={v}>
                    <span className="text-sm">
                      {v} <span className="text-text-secondary">(0)</span>
                    </span>
                  </Checkbox>
                ))}
              </CheckboxGroup>
            )}
          </div>
        );
      })}
    </div>
  );
}

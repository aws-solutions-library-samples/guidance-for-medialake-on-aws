/**
 * Toolbar controls for the flat entities grid: type filter + sort.
 *
 * The per-type collapsible sections are gone — the grid is one flat surface
 * like `/assets` — so "which types am I looking at?" became a FILTER and
 * "what order?" became a SORT, both living beside the search box.
 *
 * * {@link EntityTypeFilterDropdown} — a Popover of catalog-type checkboxes
 *   (the FieldsDropdown pattern: a multi-select must stay OPEN across toggles,
 *   which a Menu — closing per action — cannot do). Backed by the existing
 *   `filters.entityTypes` store slice, so the filter modal, the active-filter
 *   chips and this dropdown all read and write the same selection.
 * * {@link EntitySortDropdown} — the shared SortDropdown pattern (Menu, check
 *   on the active field, direction toggle under a separator) bound to the
 *   entities store's own sort rather than `cardPreferencesStore` — asset sort
 *   preferences and entity sort are different selections on different data.
 *   The server orders the list, so the menu offers only keys it can sort on:
 *   name, the two dates and, with one type selected, that type's sortable
 *   metadata fields (from its schema, via `GET /entities/facets?type=`).
 */

import { ArrowUpDown, Check, Shapes } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import {
  Button,
  Checkbox,
  Menu,
  MenuItem,
  MenuSeparator,
  Popover,
} from '@/shared/components/ui/primitives';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { useEntityFieldFacets, useEntityTypes } from '../api';
import { humanizeFieldName } from './entity-metadata-model';
import { fieldSortKey, lifecycleStateParam } from '../model/entitySort';
import { useEntitiesActions, useEntityFilters, useEntitySort } from '../store';
import type { EntitySortField } from '../types';

// Type filter

export function EntityTypeFilterDropdown({
  className,
  size = 'md',
}: {
  className?: string;
  /**
   * `md` (default) matches a 44px search-bar row; `sm` matches the single-row toolbar, where
   * every control shares the `sm` height so the row reads as one row.
   */
  size?: 'sm' | 'md';
}) {
  const { t } = useI18n(['entities', 'common']);
  const filters = useEntityFilters();
  const { toggleEntityType, setFilters } = useEntitiesActions();
  const { data: entityTypes = [] } = useEntityTypes();

  const selectedCount = filters.entityTypes.length;

  return (
    <Popover
      placement="bottom end"
      className={className}
      trigger={
        <Button
          variant={selectedCount > 0 ? 'primary' : 'ghost'}
          size={size === 'sm' ? 'sm' : undefined}
          className={size === 'sm' ? undefined : 'h-11'}
          aria-label={t('entities:FILTER.ENTITY_TYPES')}
          data-testid="entity-type-filter-trigger"
          data-onboarding="entities-type-filter"
        >
          <Shapes className={size === 'sm' ? 'h-4 w-4' : 'h-4.5 w-4.5'} />
          <span className="hidden sm:inline">{t('entities:FILTER.ENTITY_TYPES')}</span>
          {selectedCount > 0 && (
            <span
              className={clsx(
                'flex h-5 w-5 items-center justify-center rounded-full text-xs font-bold',
                'bg-overlay-light'
              )}
            >
              {selectedCount}
            </span>
          )}
        </Button>
      }
    >
      <div className="flex w-60 flex-col gap-1 p-2" data-testid="entity-type-filter-panel">
        <div className="flex items-center justify-between px-1 pb-1">
          <span className="text-xs font-medium uppercase tracking-wide text-text-secondary">
            {t('entities:FILTER.ENTITY_TYPES')}
          </span>
          {selectedCount > 0 && (
            <Button
              variant="ghost"
              size="sm"
              className="!h-6 !px-1.5 text-xs"
              onPress={() => setFilters({ entityTypes: [] })}
              data-testid="entity-type-filter-clear"
            >
              {t('common:ACTIONS.CLEAR_ALL')}
            </Button>
          )}
        </div>
        {/* An empty catalog is a real state (fresh tenant), not a loading gap. */}
        {entityTypes.length === 0 ? (
          <p className="px-1 py-2 text-sm text-text-secondary">
            {t('entities:TYPES.NONE_AVAILABLE')}
          </p>
        ) : (
          <ul className="flex max-h-72 flex-col gap-0.5 overflow-y-auto">
            {entityTypes.map((type) => (
              <li key={type.id} className="flex items-center gap-2 rounded-lg px-1 py-1">
                <Checkbox
                  isSelected={filters.entityTypes.includes(type.id)}
                  onChange={() => toggleEntityType(type.id)}
                  aria-label={type.pluralDisplayName}
                  data-testid={`entity-type-filter-${type.id}`}
                >
                  <span className="flex min-w-0 items-center gap-1.5 text-sm text-text">
                    <DynamicIcon icon={type.icon} className="h-3.5 w-3.5 shrink-0" />
                    <span className="truncate">{type.pluralDisplayName}</span>
                  </span>
                </Checkbox>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Popover>
  );
}

// Sort

const BUILTIN_SORT_FIELDS: EntitySortField[] = ['name', 'createdAt', 'updatedAt'];

const BUILTIN_SORT_LABEL_KEYS: Record<string, string> = {
  name: 'SORT_FIELDS.NAME',
  createdAt: 'SORT_FIELDS.DATE_CREATED',
  updatedAt: 'SORT_FIELDS.DATE_MODIFIED',
};

/** Built-in sorts over a moment in time, where A-Z / 9-0 says nothing about the order. */
const DATE_SORT_FIELDS: ReadonlySet<string> = new Set(['createdAt', 'updatedAt']);

export function EntitySortDropdown({
  className,
  size = 'md',
}: {
  className?: string;
  /**
   * `md` (default) matches the search-bar row's 44px controls; `sm` matches the /assets
   * control bar, where this now lives.
   */
  size?: 'sm' | 'md';
}) {
  const { t } = useI18n('common');
  const sort = useEntitySort();
  const filters = useEntityFilters();
  const { setSort } = useEntitiesActions();
  const selectedType = filters.entityTypes.length === 1 ? filters.entityTypes[0] : undefined;
  const facets = useEntityFieldFacets({
    type: selectedType,
    fields: filters.fields,
    lifecycleState: lifecycleStateParam(filters.lifecycleStates),
  });
  const options: { key: EntitySortField; label: string }[] = [
    ...BUILTIN_SORT_FIELDS.map((key) => ({ key, label: t(BUILTIN_SORT_LABEL_KEYS[key]) })),
    ...(selectedType ? (facets.data?.fields ?? []) : [])
      .filter((field) => field.sortable)
      .map((field) => ({ key: fieldSortKey(field.name), label: humanizeFieldName(field.name) })),
  ];

  return (
    <Menu
      placement="bottom end"
      className={className}
      menuChildren={
        <>
          {options.map(({ key, label }) => (
            <MenuItem
              key={key}
              id={key}
              onAction={() => setSort({ ...sort, field: key })}
              data-testid={`entity-sort-field-${key}`}
            >
              <span className="flex w-full items-center gap-2">
                <span className="flex h-4 w-4 items-center justify-center">
                  {sort.field === key && (
                    <Check className="h-3.5 w-3.5 text-[var(--color-primary)]" />
                  )}
                </span>
                <span>{label}</span>
              </span>
            </MenuItem>
          ))}
          <MenuSeparator />
          <MenuItem
            id="toggle-direction"
            onAction={() =>
              setSort({ ...sort, direction: sort.direction === 'asc' ? 'desc' : 'asc' })
            }
            data-testid="entity-sort-direction-toggle"
          >
            <span className="flex w-full items-center gap-2">
              <ArrowUpDown className="h-3.5 w-3.5" />
              <span>
                {DATE_SORT_FIELDS.has(sort.field)
                  ? sort.direction === 'asc'
                    ? t('LABELS.SORT_OLDEST_FIRST')
                    : t('LABELS.SORT_NEWEST_FIRST')
                  : sort.direction === 'asc'
                    ? t('LABELS.SORT_ASCENDING')
                    : t('LABELS.SORT_DESCENDING')}
              </span>
            </span>
          </MenuItem>
        </>
      }
    >
      <Button
        variant="ghost"
        size={size === 'sm' ? 'sm' : undefined}
        className={size === 'sm' ? undefined : 'h-11'}
        aria-label={t('LABELS.SORT_BY')}
        data-testid="entity-sort-trigger"
      >
        <ArrowUpDown className="h-4 w-4" />
        <span className="hidden sm:inline">{t('LABELS.SORT')}</span>
      </Button>
    </Menu>
  );
}

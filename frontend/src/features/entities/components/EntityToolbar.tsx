/**
 * EntityToolbar — search/count followed by filtering and appearance controls.
 *
 * At 800px and below, search/count occupy the first row and controls wrap on
 * a second right-aligned row. Above that boundary the same two groups share one
 * line. Tailwind v4's arbitrary `max-*` range is upper-exclusive, so the
 * implementation uses `max-[801px]` to include a viewport whose width is
 * exactly 800 CSS pixels. The count says "loaded" until pagination is exhausted.
 */

import { clsx } from 'clsx';
import { Filter, Search, X } from 'lucide-react';
import { Button, Chip, Input, TextField } from '@/config/design-system';
import { AppearanceDropdown } from '@/shared/components/cards';
import { DynamicIcon } from '@/shared/utils/iconMap';
import { useI18n } from '@/i18n';
import { useEntitiesActions, useEntityFilters, useIsFilterModalOpen } from '../store';
import { useEntityTypes } from '../api';
import { EntitySortDropdown, EntityTypeFilterDropdown } from './EntityListControls';
import { EntityFieldsDropdown, type EntityFieldsGroup } from './EntityFieldsDropdown';
import { humanizeFieldName } from './entity-metadata-model';

export interface EntityToolbarProps {
  /** Entity types currently represented on screen, for the Fields dropdown. */
  fieldGroups: EntityFieldsGroup[];
  /** Current visible loaded count. Omitted while loading. */
  resultCount?: number;
  /** Whether another server page exists, making `resultCount` a partial count. */
  hasMoreResults?: boolean;
  className?: string;
}

export function EntityToolbar({
  fieldGroups,
  resultCount,
  hasMoreResults = false,
  className,
}: EntityToolbarProps) {
  const { t } = useI18n(['common', 'entities']);
  const filters = useEntityFilters();
  const isFilterModalOpen = useIsFilterModalOpen();
  const { setSearch, toggleFilterModal, resetFilters, toggleEntityType, setFilters } =
    useEntitiesActions();
  const { data: entityTypes = [] } = useEntityTypes();

  const activeFilterCount = [
    filters.entityTypes.length > 0,
    filters.status.length > 0,
    filters.origin.length > 0,
    filters.dateRange?.start || filters.dateRange?.end,
    filters.minAssetCount !== undefined,
    filters.maxAssetCount !== undefined,
    ...Object.keys(filters.fields).map(() => true),
  ].filter(Boolean).length;

  const removeFieldValue = (name: string, value: string) => {
    const remaining = (filters.fields[name] ?? []).filter((v) => v !== value);
    const fields = { ...filters.fields };
    if (remaining.length > 0) fields[name] = remaining;
    else delete fields[name];
    setFilters({ fields });
  };

  return (
    <div className={clsx('space-y-3', className)}>
      <div
        className={clsx(
          'grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2',
          'max-[801px]:grid-cols-1 max-[801px]:items-stretch'
        )}
        data-testid="entity-toolbar"
        data-onboarding="entities-toolbar"
      >
        <div
          className="flex min-w-0 flex-1 items-center gap-2 max-[801px]:w-full"
          data-testid="entity-toolbar-query-row"
        >
          <div className="relative w-full max-w-md flex-1 max-[801px]:max-w-none">
            <TextField
              aria-label={t('common:PLACEHOLDERS.SEARCH_ENTITIES')}
              value={filters.search}
              onChange={setSearch}
              className="w-full"
            >
              <div className="relative flex items-center">
                <Search
                  className="pointer-events-none absolute left-2.5 z-10 h-4 w-4 text-text-secondary"
                  aria-hidden="true"
                />
                <Input
                  type="text"
                  placeholder={t('common:PLACEHOLDERS.SEARCH_ENTITIES')}
                  className={clsx(
                    'h-8 min-h-8 w-full text-ellipsis py-0 pl-8 pr-8',
                    'surface-backdrop rounded-lg border',
                    'border-[var(--surface-border)] bg-[var(--surface-bg)]',
                    'hover:bg-[var(--surface-bg-hover)] focus:border-primary',
                    'text-text placeholder:text-text-secondary'
                  )}
                  data-testid="entity-search-input"
                />
                {filters.search && (
                  <button
                    type="button"
                    onClick={() => setSearch('')}
                    className="absolute right-2.5 text-text-secondary transition-colors hover:text-text"
                    aria-label={t('common:ACCESSIBILITY.CLEAR_SEARCH')}
                    data-testid="entity-search-clear"
                  >
                    <X className="h-4 w-4" />
                  </button>
                )}
              </div>
            </TextField>
          </div>

          {resultCount !== undefined && (
            <p
              className="shrink-0 text-sm text-text-secondary"
              data-testid="entity-count"
              aria-live="polite"
            >
              {t(hasMoreResults ? 'entities:COUNTS.ENTITIES_LOADED' : 'entities:COUNTS.ENTITIES', {
                count: resultCount,
              })}
            </p>
          )}
        </div>

        <div
          className={clsx(
            'ml-auto flex items-center gap-2',
            'max-[801px]:ml-0 max-[801px]:w-full max-[801px]:flex-wrap max-[801px]:justify-end'
          )}
          data-testid="entity-toolbar-controls-row"
        >
          <EntityTypeFilterDropdown size="sm" />

          <Button
            variant={isFilterModalOpen || activeFilterCount > 0 ? 'primary' : 'ghost'}
            size="sm"
            onPress={toggleFilterModal}
            aria-label={t('common:LABELS.FILTERS')}
            aria-expanded={isFilterModalOpen}
            data-testid="entity-filters-trigger"
          >
            <Filter className="h-4 w-4" />
            <span className="hidden sm:inline">{t('common:LABELS.FILTERS')}</span>
            {activeFilterCount > 0 && (
              <span className="flex h-5 w-5 items-center justify-center rounded-full bg-overlay-light text-xs font-bold">
                {activeFilterCount}
              </span>
            )}
          </Button>

          <span
            aria-hidden="true"
            className="mx-0.5 hidden h-5 w-px bg-[var(--surface-border)] sm:block"
          />

          <EntityFieldsDropdown groups={fieldGroups} />
          <EntitySortDropdown size="sm" />
          <AppearanceDropdown showViewModes={false} showGroupByType showHideEmptyMetadataFields />
        </div>
      </div>

      {(activeFilterCount > 0 || filters.entityTypes.length > 0) && (
        <div className="flex flex-wrap items-center gap-2">
          {filters.entityTypes.map((type) => {
            const typeDef = entityTypes.find((entityType) => entityType.id === type);
            const label = typeDef?.pluralDisplayName || type;
            return (
              <Chip
                key={type}
                size="sm"
                className="border border-primary/20 bg-primary/10 pr-1 font-medium text-primary"
              >
                {typeDef && <DynamicIcon icon={typeDef.icon} className="h-3.5 w-3.5" />}
                {label}
                <button
                  type="button"
                  onClick={() => toggleEntityType(type)}
                  className="ml-1 rounded-full p-0.5 hover:bg-primary/20"
                  aria-label={t('common:FILTERS.REMOVE_FILTER', { filter: label })}
                >
                  <X className="h-3 w-3" />
                </button>
              </Chip>
            );
          })}

          {filters.status.map((status) => (
            <Chip
              key={status}
              size="sm"
              className="border border-surface-border bg-surface-bg font-medium capitalize text-text"
            >
              {status}
            </Chip>
          ))}

          {filters.origin.map((origin) => (
            <Chip
              key={origin}
              size="sm"
              className="border border-surface-border bg-surface-bg font-medium capitalize text-text"
            >
              <DynamicIcon
                icon={origin === 'workflow' ? 'heroicons:cpu-chip' : 'heroicons:user'}
                className="h-3.5 w-3.5"
              />
              {origin === 'workflow' ? t('entities:ORIGIN.WORKFLOW') : t('entities:ORIGIN.MANUAL')}
            </Chip>
          ))}

          {Object.entries(filters.fields).flatMap(([name, values]) =>
            values.map((value) => {
              const label = `${humanizeFieldName(name)}: ${value}`;
              return (
                <Chip
                  key={`${name}=${value}`}
                  size="sm"
                  className="border border-primary/20 bg-primary/10 pr-1 font-medium text-primary"
                  data-testid={`entity-field-chip-${name}`}
                >
                  {label}
                  <button
                    type="button"
                    onClick={() => removeFieldValue(name, value)}
                    className="ml-1 rounded-full p-0.5 hover:bg-primary/20"
                    aria-label={t('common:FILTERS.REMOVE_FILTER', { filter: label })}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </Chip>
              );
            })
          )}

          {activeFilterCount > 0 && (
            <Button
              size="sm"
              variant="ghost"
              className="text-text-secondary hover:text-text"
              onPress={resetFilters}
              data-testid="entity-filters-clear-all"
            >
              {t('common:ACTIONS.CLEAR_ALL')}
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

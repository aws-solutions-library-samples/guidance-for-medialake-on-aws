import { Filter, Search, X } from 'lucide-react';
import { AppearanceDropdown, SortDropdown } from '@/shared/components/cards';
import { CollectionFieldsDropdown } from '@/shared/components/cards/CollectionFieldsDropdown';
import {
  Badge,
  Button,
  Input,
  Popover,
  Select,
  SelectItem,
} from '@/shared/components/ui/primitives';
import { useViewMode, type SortField } from '@/stores/cardPreferencesStore';
import { useCollectionTypes } from '@/features/collections';
import type { CollectionFilters } from '@/features/collections/types';
import { useI18n } from '@/i18n';

/** The sort fields the collections list route actually accepts. */
export const COLLECTION_SORT_FIELDS: SortField[] = [
  'name',
  'dateCreated',
  'dateModified',
  'assetCount',
];

export interface CollectionToolbarProps {
  search: string;
  onSearchChange: (value: string) => void;

  /** Server-side filters beyond ownership. */
  filters: Pick<CollectionFilters, 'collectionTypeId' | 'creationSource' | 'rootOnly'>;
  onFiltersChange: (
    filters: Pick<CollectionFilters, 'collectionTypeId' | 'creationSource' | 'rootOnly'>
  ) => void;

  /** Shown beside the search box so a filtered view states its own size. */
  resultCount?: number;
  /** True while further pages remain — the count is then a floor, not a total. */
  resultCountIsPartial?: boolean;
  className?: string;
}

const CREATION_SOURCES = ['manual', 'pipeline', 'agent', 'template'] as const;

/**
 * The collections control bar — the same row the assets page uses.
 *
 * Structure is deliberately identical to `/assets`: one row, right-aligned dropdown group
 * (fields, sort, appearance), and the same horizontal padding, so the two pages line up
 * when you switch between them. The only addition is the search box, left-aligned in the
 * same row.
 *
 * What used to be here and is gone:
 *
 * - A view-mode icon group. `AppearanceDropdown` already owns view mode, so the icons were
 *   a second control writing the same store key — two places showing the same state, free
 *   to disagree while one of them is stale.
 * - A bespoke sort `Select`. Replaced by the shared `SortDropdown` restricted to the four
 *   fields the route accepts, so sorting looks and behaves the same on every surface.
 * - The All / Mine / Shared segmented control, removed on request.
 *
 * Filters stay, because nothing else offers collection type, creation source or depth.
 * They sit with the other dropdowns rather than in the left group so the row reads as
 * "search here, adjust the view there".
 */
export function CollectionToolbar({
  search,
  onSearchChange,
  filters,
  onFiltersChange,
  resultCount,
  resultCountIsPartial = false,
  className,
}: CollectionToolbarProps) {
  const { t } = useI18n(['collections', 'common']);
  const { data: types } = useCollectionTypes();
  const viewMode = useViewMode();

  const activeFilterCount =
    (filters.collectionTypeId ? 1 : 0) +
    (filters.creationSource ? 1 : 0) +
    (filters.rootOnly ? 1 : 0);

  return (
    <div
      className={`flex items-center gap-2 px-2 sm:px-3 md:px-4 py-2 ${className ?? ''}`}
      data-testid="collection-toolbar"
    >
      {/* Search — left, in the same row as everything else.

          The input is pinned to the dropdown buttons' height. Left at its natural size it
          is 4px taller, which makes the control bar taller, which pushes the divider and
          the first collection 4px below where the first asset sits. The whole point of
          this row is that the two pages line up. */}
      <div className="relative w-full max-w-xs" data-onboarding="collections-search">
        <Search
          className="pointer-events-none absolute left-2 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--color-text-secondary)]"
          aria-hidden="true"
        />
        <Input
          aria-label={t('SEARCH_PLACEHOLDER')}
          value={search}
          onChange={onSearchChange}
          placeholder={t('SEARCH_PLACEHOLDER')}
          className="[&_input]:h-8 [&_input]:min-h-8 [&_input]:py-0 [&_input]:pl-8"
          data-testid="collections-search"
        />
        {search && (
          <Button
            variant="ghost"
            size="sm"
            onPress={() => onSearchChange('')}
            aria-label={t('common:ACTIONS.CLEAR')}
            className="!absolute right-1 top-1/2 !h-6 !w-6 !min-w-6 -translate-y-1/2 !p-0"
            data-testid="collections-search-clear"
          >
            <X className="h-3.5 w-3.5" />
          </Button>
        )}
      </div>

      {resultCount !== undefined && (
        <p
          className="shrink-0 text-sm text-[var(--color-text-secondary)]"
          data-testid="collections-count"
        >
          {/* With pages outstanding the loaded count is a floor, not a total; saying so
              is the difference between a count and a wrong count. */}
          {resultCountIsPartial
            ? t('COUNTS.COLLECTIONS_PARTIAL', { count: resultCount })
            : t('COUNTS.COLLECTIONS', { count: resultCount })}
        </p>
      )}

      <div className="ml-auto flex items-center gap-2">
        {/* One control with a count, so an active filter is never invisible.

            The trigger is `ghost`, matching the three shared dropdown triggers beside it.
            As `secondary` it rendered heavier than its neighbours and read as though a
            filter were active when none was. */}
        <Popover
          placement="bottom end"
          trigger={
            <Button
              variant="ghost"
              size="sm"
              data-testid="collections-filters-trigger"
              data-onboarding="collections-filters"
            >
              <Filter className="mr-1 h-4 w-4" />
              {t('FILTERS.TITLE')}
              {activeFilterCount > 0 && (
                <Badge variant="primary" className="ml-1.5">
                  {activeFilterCount}
                </Badge>
              )}
            </Button>
          }
        >
          <div
            className="flex w-64 flex-col gap-3 p-3"
            data-testid="collections-filters-panel"
            data-onboarding="collections-filters-panel"
          >
            <Select
              label={t('FILTERS.COLLECTION_TYPE')}
              selectedKey={filters.collectionTypeId ?? 'any'}
              onSelectionChange={(k) =>
                onFiltersChange({
                  ...filters,
                  collectionTypeId: !k || k === 'any' ? undefined : String(k),
                })
              }
              items={[
                { id: 'any', label: t('FILTERS.ANY') },
                ...(types ?? []).map((ct) => ({ id: ct.typeId, label: ct.name })),
              ]}
              data-testid="collections-filter-type"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>

            <Select
              label={t('FILTERS.CREATION_SOURCE')}
              selectedKey={filters.creationSource ?? 'any'}
              onSelectionChange={(k) =>
                onFiltersChange({
                  ...filters,
                  creationSource:
                    !k || k === 'any'
                      ? undefined
                      : (String(k) as NonNullable<CollectionFilters['creationSource']>),
                })
              }
              items={[
                { id: 'any', label: t('FILTERS.ANY') },
                ...CREATION_SOURCES.map((src) => ({
                  id: src,
                  label: t(`FILTERS.SOURCE_${src.toUpperCase()}`),
                })),
              ]}
              data-testid="collections-filter-source"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>

            <Select
              label={t('FILTERS.DEPTH')}
              selectedKey={filters.rootOnly ? 'root' : 'all'}
              onSelectionChange={(k) =>
                onFiltersChange({ ...filters, rootOnly: k === 'root' ? true : undefined })
              }
              items={[
                { id: 'all', label: t('FILTERS.DEPTH_ALL') },
                { id: 'root', label: t('FILTERS.DEPTH_ROOT') },
              ]}
              data-testid="collections-filter-depth"
            >
              {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
            </Select>

            {activeFilterCount > 0 && (
              <Button
                variant="ghost"
                size="sm"
                onPress={() => onFiltersChange({})}
                data-testid="collections-filters-reset"
              >
                {t('common:ACTIONS.RESET')}
              </Button>
            )}
          </div>
        </Popover>

        <CollectionFieldsDropdown />
        {/* Table view sorts via its own column headers — same rule as assets. */}
        {viewMode !== 'table' && <SortDropdown availableFields={COLLECTION_SORT_FIELDS} />}
        <AppearanceDropdown />
      </div>
    </div>
  );
}

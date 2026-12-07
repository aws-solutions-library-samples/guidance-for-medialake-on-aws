/**
 * SearchSortMenu — flag-driven sort menu.
 *
 * Offers the intrinsic platform sorts plus the API's sortable-field allow-list;
 * a field not in the allow-list is never offered. Field-driven options render a
 * generic "<field> (A→Z / Z→A)" label; intrinsic options use their own i18n
 * labels. Selection updates the search store's sort.
 */

import { memo } from 'react';
import { ArrowUpDown } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Menu, MenuItem } from '@/shared/components/ui/primitives';
import type { SearchSort } from '../types';
import { buildSortOptions } from './sort-options';

export interface SearchSortMenuProps {
  sort: SearchSort;
  /** API-provided sortable allow-list (undefined → intrinsic sorts only). */
  sortable?: string[];
  onChange: (sort: SearchSort) => void;
  className?: string;
}

export const SearchSortMenu = memo(function SearchSortMenu({
  sort,
  sortable,
  onChange,
  className,
}: SearchSortMenuProps) {
  const { t } = useI18n(['search', 'common']);
  const options = buildSortOptions(sortable);

  const current = options.find((o) => o.field === sort.field && o.order === sort.order);
  const labelFor = (labelKey: string, field: string) =>
    labelKey === 'SORT.FIELD_ASC' || labelKey === 'SORT.FIELD_DESC'
      ? t(labelKey, { field })
      : t(labelKey);

  const currentLabel = current ? labelFor(current.labelKey, current.field) : t('SORT.RELEVANCE');

  return (
    <Menu
      aria-label={t('SORT.LABEL')}
      onAction={(key) => {
        const opt = options.find((o) => o.id === String(key));
        if (opt) onChange({ field: opt.field, order: opt.order });
      }}
      menuChildren={options.map((opt) => (
        <MenuItem key={opt.id} id={opt.id}>
          {labelFor(opt.labelKey, opt.field)}
        </MenuItem>
      ))}
    >
      <Button
        variant="outline"
        size="sm"
        className={className}
        data-testid="search-sort-trigger"
        data-onboarding="search-sort"
      >
        <ArrowUpDown size={14} aria-hidden="true" className="mr-1.5" />
        {currentLabel}
      </Button>
    </Menu>
  );
});

/**
 * SortDropdown — Page-independent configuration component for selecting
 * sort field and direction.
 *
 * Reads/writes sort field and direction from cardPreferencesStore.
 * Supports `availableFields` prop to filter available sort options.
 * Direction toggle between asc/desc.
 *
 * Controlled mode: pass `value` and `onChange` and the dropdown neither reads nor
 * writes the shared store. The assets page uses it because its order lives in the URL
 * with its own default (newest first), and must not change other pages' sort.
 *
 * Uses Menu props API (not compound API) for reliable popover rendering.
 *
 * Requirements: 10.3, 10.4, 10.7
 */

import { useI18n } from '@/i18n';
import { Button, Menu, MenuItem, MenuSeparator } from '@/shared/components/ui/primitives';
import {
  useSortField,
  useSortDirection,
  useCardPreferencesActions,
  type SortDirection,
  type SortField,
} from '@/stores/cardPreferencesStore';
import { ArrowUpDown, Check } from 'lucide-react';
import { clsx } from 'clsx';

// Types

export interface SortDropdownProps {
  className?: string;
  availableFields?: SortField[];
  /** Controlled value. When set together with `onChange`, the store is not used. */
  value?: { field: SortField; direction: SortDirection };
  onChange?: (next: { field: SortField; direction: SortDirection }) => void;
}

// Constants

const ALL_SORT_FIELDS: SortField[] = [
  'name',
  'type',
  'size',
  'dateCreated',
  'dateModified',
  'owner',
  'relevance',
];

const SORT_FIELD_LABEL_KEYS: Record<SortField, string> = {
  name: 'SORT_FIELDS.NAME',
  type: 'SORT_FIELDS.TYPE',
  size: 'SORT_FIELDS.SIZE',
  dateCreated: 'SORT_FIELDS.DATE_CREATED',
  dateModified: 'SORT_FIELDS.DATE_MODIFIED',
  owner: 'SORT_FIELDS.OWNER',
  relevance: 'SORT_FIELDS.RELEVANCE',
  assetCount: 'SORT_FIELDS.ASSET_COUNT',
};

// SortDropdown

export function SortDropdown({ className, availableFields, value, onChange }: SortDropdownProps) {
  const { t } = useI18n('common');
  const storeField = useSortField();
  const storeDirection = useSortDirection();
  const actions = useCardPreferencesActions();

  const controlled = value !== undefined && onChange !== undefined;
  const sortField = controlled ? value.field : storeField;
  const sortDirection = controlled ? value.direction : storeDirection;
  const setSortField = (field: SortField) =>
    controlled ? onChange({ field, direction: sortDirection }) : actions.setSortField(field);
  const toggleSortDirection = () =>
    controlled
      ? onChange({ field: sortField, direction: sortDirection === 'asc' ? 'desc' : 'asc' })
      : actions.toggleSortDirection();

  const fields = availableFields ?? ALL_SORT_FIELDS;

  return (
    <Menu
      placement="bottom end"
      className={className}
      menuChildren={
        <>
          {fields.map((field) => (
            <MenuItem
              key={field}
              id={field}
              onAction={() => setSortField(field)}
              data-testid={`sort-field-${field}`}
            >
              <span className={clsx('flex items-center gap-2 w-full')}>
                <span className="w-4 h-4 flex items-center justify-center">
                  {sortField === field && (
                    <Check className="h-3.5 w-3.5 text-[var(--color-primary)]" />
                  )}
                </span>
                <span>{t(SORT_FIELD_LABEL_KEYS[field])}</span>
              </span>
            </MenuItem>
          ))}
          <MenuSeparator />
          <MenuItem
            id="toggle-direction"
            onAction={() => toggleSortDirection()}
            data-testid="sort-direction-toggle"
          >
            <span className="flex items-center gap-2 w-full">
              <ArrowUpDown className="h-3.5 w-3.5" />
              <span>
                {sortDirection === 'asc' ? t('LABELS.SORT_ASCENDING') : t('LABELS.SORT_DESCENDING')}
              </span>
            </span>
          </MenuItem>
        </>
      }
    >
      <Button
        variant="ghost"
        size="sm"
        aria-label={t('LABELS.SORT_BY')}
        data-testid="sort-dropdown-trigger"
      >
        <ArrowUpDown className="h-4 w-4" />
        <span className="hidden sm:inline">{t('LABELS.SORT')}</span>
      </Button>
    </Menu>
  );
}

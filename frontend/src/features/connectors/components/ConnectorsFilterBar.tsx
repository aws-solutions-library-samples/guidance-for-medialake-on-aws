/**
 * ConnectorsFilterBar Component
 *
 * Pill-style filter buttons for connector status filtering.
 * Shows counts for each filter category.
 */

import { Button, Chip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import clsx from 'clsx';

export type ConnectorFilterKey = 'all' | 'healthy' | 'attention' | 'updates';

export interface FilterCounts {
  all: number;
  healthy: number;
  attention: number;
  updates: number;
}

export interface ConnectorsFilterBarProps {
  activeFilter: ConnectorFilterKey;
  counts: FilterCounts;
  onFilterChange: (filter: ConnectorFilterKey) => void;
}

const FILTERS: { key: ConnectorFilterKey; labelKey: string }[] = [
  { key: 'all', labelKey: 'CONNECTORS.FILTERS.ALL' },
  { key: 'healthy', labelKey: 'CONNECTORS.FILTERS.HEALTHY' },
  { key: 'attention', labelKey: 'CONNECTORS.FILTERS.NEEDS_ATTENTION' },
  { key: 'updates', labelKey: 'CONNECTORS.FILTERS.UPDATES' },
];

export function ConnectorsFilterBar({
  activeFilter,
  counts,
  onFilterChange,
}: ConnectorsFilterBarProps) {
  const { t } = useI18n('settings');

  return (
    <div
      className="flex flex-wrap items-center gap-2"
      role="tablist"
      aria-label={t('CONNECTORS.FILTERS.ALL')}
    >
      {FILTERS.map(({ key, labelKey }) => {
        const isActive = activeFilter === key;
        const count = counts[key];

        return (
          <Button
            key={key}
            onPress={() => onFilterChange(key)}
            aria-label={t(labelKey)}
            className={clsx(
              isActive && 'bg-primary text-text-on-primary',
              'rounded-full px-4 py-1.5 text-sm'
            )}
          >
            {t(labelKey)}
            <Chip
              size="sm"
              className={clsx(
                'ml-1.5 min-w-5 h-5 text-xs',
                isActive
                  ? 'bg-text-on-primary/20 text-text-on-primary'
                  : 'bg-text/10 text-text-secondary'
              )}
            >
              {count}
            </Chip>
          </Button>
        );
      })}
    </div>
  );
}

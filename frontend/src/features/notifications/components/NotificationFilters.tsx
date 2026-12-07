/**
 * NotificationFilters — severity tab row for the notification center.
 *
 * Tabs: All / Critical / Warnings / Success (+ Info), each with a live count
 * from the summary endpoint. Colors map to the shared status tokens so the tab
 * severity language matches the rows and toasts.
 */

import { clsx } from 'clsx';
import { useNotificationFilter, useNotificationUIActions, type FilterType } from '../store';
import { useNotificationSummary } from '../api/queries';
import type { NotificationSeverity } from '../types';

interface SeverityTab {
  value: FilterType;
  label: string;
  /** severity key into the summary counts, or undefined for the All tab */
  severity?: NotificationSeverity;
  /** active-pill accent token */
  accent?: string;
}

const TABS: SeverityTab[] = [
  { value: 'all', label: 'All' },
  {
    value: 'critical',
    label: 'Critical',
    severity: 'critical',
    accent: 'text-[var(--dt-status-error-text)]',
  },
  {
    value: 'warning',
    label: 'Warnings',
    severity: 'warning',
    accent: 'text-[var(--dt-status-warning-text)]',
  },
  {
    value: 'success',
    label: 'Success',
    severity: 'success',
    accent: 'text-[var(--dt-status-success-text)]',
  },
  { value: 'info', label: 'Info', severity: 'info', accent: 'text-[var(--dt-status-info-text)]' },
];

export function NotificationFilters() {
  const currentFilter = useNotificationFilter();
  const { setFilter } = useNotificationUIActions();
  const { data: summary } = useNotificationSummary();

  const countFor = (tab: SeverityTab): number => {
    if (!summary) return 0;
    return tab.severity ? (summary.bySeverity[tab.severity] ?? 0) : summary.total;
  };

  return (
    <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="Filter by severity">
      {TABS.map((tab) => {
        const isActive = currentFilter === tab.value;
        const count = countFor(tab);
        return (
          <button
            key={tab.value}
            role="tab"
            aria-selected={isActive}
            onClick={() => setFilter(tab.value)}
            className={clsx(
              // flex-1 + a ~third basis makes each row's chips grow to share the
              // width evenly (3 per row, then 2 on the next row each taking half)
              // instead of left-aligning and bunching.
              'flex-1 basis-[28%] justify-center',
              'inline-flex items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-medium transition-all duration-200',
              isActive
                ? 'bg-primary/15 text-primary'
                : ['text-text-secondary hover:text-text', 'hover:bg-[var(--surface-bg-hover)]'],
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          >
            <span className={clsx(!isActive && tab.accent)}>{tab.label}</span>
            <span
              className={clsx(
                'min-w-[18px] rounded-full px-1 text-center text-[10px] font-semibold',
                isActive
                  ? 'bg-primary/20 text-primary'
                  : 'bg-[var(--surface-raised-bg)] text-text-secondary'
              )}
            >
              {count}
            </span>
          </button>
        );
      })}
    </div>
  );
}

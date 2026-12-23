/**
 * QueueSidebar — the review home's navigation.
 *
 * **Queues** are where reviews live: the ones the caller is a member of, or every queue
 * for an admin, each with open / waiting / overdue counts. **Filters** are saved searches
 * over what the caller can see: My Reviews, All Reviews (admins), shared and private
 * filters, and the requests the caller made. Counts are advisory: `—` when the search
 * projection is unavailable. RAC Buttons give focus-visible rings and hover from the
 * theme tokens.
 */

import { clsx } from 'clsx';
import { CopyCheck, Filter as FilterIcon, Inbox, Send, Settings2, Users } from 'lucide-react';
import { Link } from '@tanstack/react-router';
import type { ReactNode } from 'react';
import { usePermission } from '@/authorization';
import { Button, Skeleton, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { ReviewFilter, ReviewQueue } from '../types/review';
import type { ReviewListSelection } from '../stores/reviewListStore';

/**
 * The duplicate assets waiting for a decision. They are not reviews (the Asset Service
 * holds them and they have a page of their own), but they are review WORK, so they are
 * listed with the queues and open that page.
 */
export interface DuplicatesEntry {
  /** Pending duplicates; null while the count is unknown. */
  count: number | null;
  onOpen: () => void;
}

interface QueueSidebarProps {
  queues: ReviewQueue[];
  filters: ReviewFilter[];
  selection: ReviewListSelection;
  onSelect: (selection: ReviewListSelection) => void;
  isLoading?: boolean;
  /** Present for a user who may resolve duplicates; absent hides the entry. */
  duplicates?: DuplicatesEntry;
}

/** Advisory count label: `—` when the count is unavailable (SEARCH_UNAVAILABLE). */
function countLabel(count: number | null | undefined): string {
  return typeof count === 'number' ? String(count) : '—';
}

function isSelected(selection: ReviewListSelection, kind: string, id?: string): boolean {
  if (selection.kind !== kind) return false;
  return selection.kind === 'requested' || ('id' in selection && selection.id === id);
}

function Item({
  active,
  icon,
  title,
  subtitle,
  badge,
  badgeLabel,
  onPress,
}: {
  active: boolean;
  icon: ReactNode;
  title: string;
  subtitle?: string | null;
  badge?: string;
  badgeLabel?: string;
  onPress: () => void;
}) {
  return (
    <li>
      <Button
        variant="ghost"
        size="md"
        onPress={onPress}
        aria-current={active ? 'page' : undefined}
        className={clsx(
          'w-full justify-start gap-3 px-3 py-2.5 rounded-lg transition-colors duration-200',
          active &&
            'bg-[var(--color-primary)]/10 text-[var(--color-primary)] hover:bg-[var(--color-primary)]/15'
        )}
      >
        <span className="h-[18px] w-[18px] shrink-0" aria-hidden="true">
          {icon}
        </span>
        <span className="flex-1 min-w-0 text-left">
          <span className="block text-sm font-medium truncate">{title}</span>
          {subtitle && (
            <span className="block text-xs text-text-secondary truncate">{subtitle}</span>
          )}
        </span>
        {badge !== undefined && (
          <span
            className={clsx(
              'inline-flex min-w-[1.5rem] items-center justify-center rounded-full px-2 py-0.5 text-xs font-medium',
              active
                ? 'bg-[var(--color-primary)] text-text-on-primary'
                : 'bg-[var(--surface-bg-hover)] text-text-secondary'
            )}
            aria-label={badgeLabel}
          >
            {badge}
          </span>
        )}
      </Button>
    </li>
  );
}

function SectionTitle({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex items-center justify-between gap-2 px-2 pb-2 pt-1">
      <p className="text-xs font-semibold uppercase tracking-wider text-text-secondary">
        {children}
      </p>
      {action}
    </div>
  );
}

const manageLinkClass =
  'inline-flex min-h-6 items-center gap-1 rounded-md px-1.5 text-xs text-text-secondary hover:text-[var(--color-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]';

export function QueueSidebar({
  queues,
  filters,
  selection,
  onSelect,
  isLoading,
  duplicates,
}: QueueSidebarProps) {
  const { t } = useI18n('review');
  // Queue admins get a route to queue settings from where they see the queues. Same gate
  // as the settings route itself (manage Review).
  const { can } = usePermission();
  const canManage = can('manage', 'Review');
  // Same gate as the duplicates page itself (update Asset), so the entry never leads to
  // a page the user may not open.
  const showDuplicates = Boolean(duplicates) && can('update', 'Asset');

  const skeleton = (
    <div className="flex flex-col gap-2 px-1" aria-hidden="true">
      <Skeleton className="h-11 w-full rounded-lg" />
      <Skeleton className="h-11 w-full rounded-lg" />
    </div>
  );

  return (
    <Surface variant="panel" className="flex flex-col gap-4 p-3">
      <nav aria-label={t('QUEUES.SECTION_TITLE')}>
        <SectionTitle
          action={
            canManage && (
              <Link to="/settings/review-queues" className={manageLinkClass}>
                <Settings2 size={14} aria-hidden="true" />
                {t('QUEUES.MANAGE')}
              </Link>
            )
          }
        >
          {t('QUEUES.SECTION_TITLE')}
        </SectionTitle>
        {isLoading ? (
          skeleton
        ) : queues.length === 0 ? (
          // With a duplicates entry below, "you are in no queue" still holds: it is not one.
          <p className="px-3 py-2 text-xs text-text-secondary">{t('QUEUES.NONE')}</p>
        ) : (
          <ul className="flex flex-col gap-1" role="list">
            {queues.map((queue) => {
              const counts = queue.counts;
              const unstaffed = (queue.members ?? []).length === 0;
              const subtitle = counts
                ? t('QUEUES.COUNTS', { unassigned: counts.unassigned, overdue: counts.overdue })
                : queue.description;
              return (
                <Item
                  key={queue.queueId}
                  active={isSelected(selection, 'queue', queue.queueId)}
                  icon={unstaffed ? <Users size={18} /> : <Inbox size={18} />}
                  title={queue.name}
                  subtitle={unstaffed ? t('QUEUES.UNSTAFFED') : subtitle}
                  badge={countLabel(counts?.open)}
                  badgeLabel={t('QUEUES.BADGE_LABEL', { count: countLabel(counts?.open) })}
                  onPress={() => onSelect({ kind: 'queue', id: queue.queueId })}
                />
              );
            })}
          </ul>
        )}
        {duplicates && showDuplicates && !isLoading ? (
          <ul className="mt-1 flex flex-col gap-1" role="list">
            <Item
              active={false}
              icon={<CopyCheck size={18} />}
              title={t('QUEUES.DUPLICATES')}
              subtitle={t('QUEUES.DUPLICATES_HINT')}
              badge={countLabel(duplicates.count)}
              badgeLabel={t('QUEUES.DUPLICATES_BADGE_LABEL', {
                count: countLabel(duplicates.count),
              })}
              onPress={duplicates.onOpen}
            />
          </ul>
        ) : null}
      </nav>

      <nav aria-label={t('FILTERS.SECTION_TITLE')}>
        <SectionTitle
          action={
            <Link to="/settings/review-filters" className={manageLinkClass}>
              <Settings2 size={14} aria-hidden="true" />
              {t('FILTERS.MANAGE')}
            </Link>
          }
        >
          {t('FILTERS.SECTION_TITLE')}
        </SectionTitle>
        {isLoading ? (
          skeleton
        ) : (
          <ul className="flex flex-col gap-1" role="list">
            {filters.map((flt) => (
              <Item
                key={flt.filterId}
                active={isSelected(selection, 'filter', flt.filterId)}
                icon={<FilterIcon size={18} />}
                title={flt.name}
                subtitle={flt.description}
                badge={countLabel(flt.count)}
                badgeLabel={t('QUEUES.BADGE_LABEL', { count: countLabel(flt.count) })}
                onPress={() => onSelect({ kind: 'filter', id: flt.filterId })}
              />
            ))}
            <Item
              active={isSelected(selection, 'requested')}
              icon={<Send size={18} />}
              title={t('QUEUES.REQUESTED_BY_ME')}
              onPress={() => onSelect({ kind: 'requested' })}
            />
          </ul>
        )}
      </nav>
    </Surface>
  );
}

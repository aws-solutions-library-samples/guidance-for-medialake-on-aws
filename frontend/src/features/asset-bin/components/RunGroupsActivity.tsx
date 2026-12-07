/**
 * RunGroupsActivity — the Activity side's "Pipeline runs" section.
 *
 * Every run group the user launched from the bin, newest first, each with the same live
 * panel the bin used to show in its own step (counts over WebSocket with poll fallback,
 * status chips, retry of failed starts, the subjects). Moved here so tracking lives
 * beside the downloads a batch produces: launch, watch, download, in one place.
 *
 * The list is the server's (`GET pipelines/run-groups`: the user's own run groups in
 * this tenant), so it is the same on every device and survives cleared site data. Ten
 * load first; "Show older runs" loads the next ten. Dismissing an entry takes it off
 * the user's list everywhere; the run group and its runs are untouched.
 */
import { useState } from 'react';
import { ChevronDown, Workflow, X } from 'lucide-react';
import { clsx } from 'clsx';
import { Button } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { formatDateTime } from '@/shared/utils/format';
import { RunGroupProgress } from './RunGroupProgress';
import type { ActiveRunGroup } from '../types';

export interface RunGroupsActivityProps {
  runGroups: ActiveRunGroup[];
  /** The run group to open and ring (the one just launched, or a notification's). */
  focusRunGroupId?: string | null;
  onDismiss: (runGroupId: string) => void;
  /** More (older) run groups exist on the server. */
  hasMore?: boolean;
  isLoadingMore?: boolean;
  onLoadMore?: () => void;
}

export function RunGroupsActivity({
  runGroups,
  focusRunGroupId,
  onDismiss,
  hasMore = false,
  isLoadingMore = false,
  onLoadMore,
}: RunGroupsActivityProps) {
  const { t } = useI18n(['assets', 'common']);
  // The focused group (else the newest) opens; the rest start collapsed and remember
  // what the user toggled for as long as the panel is mounted.
  const [toggled, setToggled] = useState<Record<string, boolean>>({});
  const defaultOpenId = focusRunGroupId ?? runGroups[0]?.runGroupId ?? null;

  if (runGroups.length === 0) return null;

  return (
    <section className="space-y-2" aria-labelledby="activity-run-groups-heading">
      <h4
        id="activity-run-groups-heading"
        className="text-xs font-semibold uppercase tracking-wide text-text-tertiary"
      >
        {t('ACTIVITY.PIPELINE_RUNS')}
      </h4>
      <ul className="space-y-2" data-testid="activity-run-groups">
        {runGroups.map((group) => {
          const isOpen = toggled[group.runGroupId] ?? group.runGroupId === defaultOpenId;
          const isFocused = group.runGroupId === focusRunGroupId;
          return (
            <li
              key={group.runGroupId}
              data-testid={`activity-run-group-${group.runGroupId}`}
              className={clsx(
                'rounded-lg border bg-surface',
                isFocused ? 'border-primary ring-1 ring-primary/40' : 'border-border'
              )}
            >
              <div className="flex items-center gap-1 px-2 py-1.5">
                <button
                  type="button"
                  className="flex min-w-0 flex-1 items-center gap-2 rounded text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                  aria-expanded={isOpen}
                  aria-controls={`activity-run-group-body-${group.runGroupId}`}
                  onClick={() => setToggled((prev) => ({ ...prev, [group.runGroupId]: !isOpen }))}
                >
                  <ChevronDown
                    size={14}
                    aria-hidden="true"
                    className={clsx(
                      'shrink-0 text-text-tertiary transition-transform',
                      !isOpen && '-rotate-90'
                    )}
                  />
                  <Workflow size={14} aria-hidden="true" className="shrink-0 text-text-secondary" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium text-text">
                      {group.pipelineName}
                    </span>
                    <span className="block truncate text-[11px] text-text-tertiary">
                      {t('ACTIVITY.RUN_GROUP_SUBTITLE', {
                        count: group.totalSubjects,
                        when: group.startedAt ? formatDateTime(new Date(group.startedAt)) : '',
                      })}
                    </span>
                  </span>
                </button>
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={() => onDismiss(group.runGroupId)}
                  aria-label={t('ACTIVITY.DISMISS_RUN_GROUP', { name: group.pipelineName })}
                  data-testid={`activity-run-group-dismiss-${group.runGroupId}`}
                >
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                </Button>
              </div>
              {isOpen && (
                <div
                  id={`activity-run-group-body-${group.runGroupId}`}
                  className="border-t border-border px-3 pb-3 pt-2"
                >
                  <RunGroupProgress activeRunGroup={group} hideTitle />
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {hasMore && onLoadMore && (
        <Button
          size="sm"
          variant="ghost"
          className="w-full"
          onPress={onLoadMore}
          isDisabled={isLoadingMore}
          data-testid="activity-run-groups-load-more"
        >
          {t('ACTIVITY.SHOW_OLDER_RUNS')}
        </Button>
      )}
    </section>
  );
}

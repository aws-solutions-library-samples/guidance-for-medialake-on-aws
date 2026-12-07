/**
 * RunGroupProgress
 *
 * Live counts panel for a launched run group: "38 of 40 started" summary,
 * status breakdown chips (start buckets + execution buckets), a retry
 * button for failed starts, live/paused indicator and a non-blocking note.
 * Counts stream over the shared WebSocket via useRunGroupLive with
 * degrade-to-poll resilience; they are views and never persisted.
 */

import { clsx } from 'clsx';
import { ExternalLink, RefreshCw, Radio, Scissors, WifiOff } from 'lucide-react';
import { Link } from '@tanstack/react-router';
import { Button, Chip, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useRunGroupLive } from '../hooks/useRunGroupLive';
import { useRetryFailedStarts } from '../api/runGroups';
import type { ActiveRunGroup, RunGroupSubject } from '../types';
import { useAssetBinItems } from '../store';
import { describeExtent } from '../utils/toBinItem';

export interface RunGroupProgressProps {
  activeRunGroup: ActiveRunGroup;
  /** Return to the bin list / pipeline picker. */
  onDone?: () => void;
  /** Hide the pipeline-name title: the host (the Activity list) already shows it. */
  hideTitle?: boolean;
}

export function RunGroupProgress({ activeRunGroup, onDone, hideTitle }: RunGroupProgressProps) {
  const { t } = useI18n(['assets', 'common']);
  const { runGroup, isLoading, isError, isLive, showPausedIndicator } = useRunGroupLive(
    activeRunGroup.runGroupId
  );
  const retryFailedStarts = useRetryFailedStarts();

  const totalSubjects = runGroup?.totalSubjects ?? activeRunGroup.totalSubjects;
  const counts = runGroup?.counts;
  const executionCounts = runGroup?.executionCounts;
  const subjects = runGroup?.subjects ?? [];
  // Names come from the bin when the item is still there; the ref itself otherwise.
  const binItems = useAssetBinItems();
  const nameOf = (subject: RunGroupSubject) => {
    const item = binItems.find((i) => i.refKey === subject.refKey);
    if (item) return item.display.name;
    return subject.ref.kind === 'entity' ? subject.ref.entityId : subject.ref.assetId;
  };

  return (
    <div className="space-y-4">
      {/* Header: pipeline name + live indicator */}
      <div className="flex items-center justify-between gap-2">
        {hideTitle ? (
          <span />
        ) : (
          <h4 className="text-sm font-medium text-text truncate">
            {runGroup?.pipelineName ?? activeRunGroup.pipelineName}
          </h4>
        )}
        {isLive ? (
          <span className="inline-flex items-center gap-1 text-xs text-status-success-text">
            <Radio className="w-3 h-3" />
            {t('BIN.RUN_GROUP.LIVE')}
          </span>
        ) : showPausedIndicator ? (
          <span className="inline-flex items-center gap-1 text-xs text-status-warning-text">
            <WifiOff className="w-3 h-3" />
            {t('BIN.RUN_GROUP.RECONNECTING')}
          </span>
        ) : null}
      </div>

      {isLoading && !runGroup && (
        <div className="flex items-center justify-center gap-2 py-6 text-text-secondary">
          <Spinner size="sm" />
          <span className="text-sm">{t('BIN.RUN_GROUP.LOADING')}</span>
        </div>
      )}

      {isError && !runGroup && (
        <p className="py-4 text-center text-sm text-status-error-text">
          {t('BIN.RUN_GROUP.ERROR')}
        </p>
      )}

      {counts && (
        <>
          {/* "38 of 40 started" summary */}
          <p className="text-lg font-semibold text-text">
            {t('BIN.RUN_GROUP.STARTED_SUMMARY', {
              started: counts.started,
              total: totalSubjects,
            })}
          </p>

          {/* Start-status breakdown */}
          <div className="flex flex-wrap gap-1.5">
            {counts.pending > 0 && (
              <Chip size="sm" variant="soft">
                {t('BIN.RUN_GROUP.STATUS.PENDING', { count: counts.pending })}
              </Chip>
            )}
            {counts.started > 0 && (
              <Chip size="sm" variant="primary">
                {t('BIN.RUN_GROUP.STATUS.STARTED', { count: counts.started })}
              </Chip>
            )}
            {counts.failedStart > 0 && (
              <Chip size="sm" variant="danger">
                {t('BIN.RUN_GROUP.STATUS.FAILED_START', { count: counts.failedStart })}
              </Chip>
            )}
          </div>

          {/* Execution buckets */}
          {executionCounts && (
            <div className="flex flex-wrap gap-1.5">
              {executionCounts.running > 0 && (
                <Chip size="sm" variant="primary">
                  {t('BIN.RUN_GROUP.STATUS.RUNNING', { count: executionCounts.running })}
                </Chip>
              )}
              {executionCounts.succeeded > 0 && (
                <Chip size="sm" variant="success">
                  {t('BIN.RUN_GROUP.STATUS.SUCCEEDED', { count: executionCounts.succeeded })}
                </Chip>
              )}
              {executionCounts.failed > 0 && (
                <Chip size="sm" variant="danger">
                  {t('BIN.RUN_GROUP.STATUS.FAILED', { count: executionCounts.failed })}
                </Chip>
              )}
              {executionCounts.timedOut > 0 && (
                <Chip size="sm" variant="warning">
                  {t('BIN.RUN_GROUP.STATUS.TIMED_OUT', { count: executionCounts.timedOut })}
                </Chip>
              )}
              {executionCounts.aborted > 0 && (
                <Chip size="sm" variant="warning">
                  {t('BIN.RUN_GROUP.STATUS.ABORTED', { count: executionCounts.aborted })}
                </Chip>
              )}
              {executionCounts.cached > 0 && (
                <Chip size="sm" variant="soft">
                  {t('BIN.RUN_GROUP.STATUS.CACHED', { count: executionCounts.cached })}
                </Chip>
              )}
            </div>
          )}

          {/* Retry failed starts */}
          {counts.failedStart > 0 && (
            <Button
              variant="outline"
              size="sm"
              className="w-full"
              onPress={() => retryFailedStarts.mutate(activeRunGroup.runGroupId)}
              isDisabled={retryFailedStarts.isPending}
            >
              <RefreshCw
                className={clsx('w-4 h-4', retryFailedStarts.isPending && 'animate-spin')}
              />
              {t('BIN.RUN_GROUP.RETRY_FAILED_STARTS')}
            </Button>
          )}
        </>
      )}

      {/* Which subject is where: a moment by its range, so a failed one can be found. */}
      {subjects.length > 0 && (
        <ul
          className="space-y-1"
          aria-label={t('BIN.RUN_GROUP.SUBJECTS')}
          data-testid="run-group-subjects"
        >
          {subjects.map((subject) => {
            const isSegment = subject.ref.kind === 'asset_segment';
            const name = nameOf(subject);
            return (
              <li
                key={subject.refKey}
                className="flex items-center gap-2 rounded-lg border border-border px-2.5 py-1.5"
              >
                {isSegment && (
                  <Scissors
                    className="w-3.5 h-3.5 shrink-0 text-text-secondary"
                    aria-hidden="true"
                  />
                )}
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm text-text tabular-nums">
                    {subject.ref.kind === 'asset_segment'
                      ? describeExtent(subject.ref.extent)
                      : name}
                  </span>
                  {isSegment && (
                    <span className="block truncate text-xs text-text-secondary">{name}</span>
                  )}
                </span>
                <Chip
                  size="sm"
                  variant={
                    subject.status === 'failed_start'
                      ? 'danger'
                      : subject.status === 'started'
                        ? 'primary'
                        : 'soft'
                  }
                >
                  {t(`BIN.RUN_GROUP.SUBJECT_STATUS.${subject.status.toUpperCase()}`)}
                </Chip>
                {subject.executionId && (
                  <Link
                    to="/workflows/executions"
                    search={{ executionId: subject.executionId }}
                    className="p-1 rounded text-text-secondary hover:text-text"
                    aria-label={t('BIN.RUN_GROUP.OPEN_RUN', {
                      name:
                        isSegment && subject.ref.kind === 'asset_segment'
                          ? `${describeExtent(subject.ref.extent)} · ${name}`
                          : name,
                    })}
                  >
                    <ExternalLink className="w-3.5 h-3.5" />
                  </Link>
                )}
              </li>
            );
          })}
        </ul>
      )}

      {/* Non-blocking note: closing the panel does not affect the run group. */}
      <p className="text-xs text-text-secondary">{t('BIN.RUN_GROUP.NON_BLOCKING_NOTE')}</p>

      {onDone && (
        <Button variant="ghost" size="sm" className="w-full" onPress={onDone}>
          {t('BIN.RUN_GROUP.BACK_TO_BIN')}
        </Button>
      )}
    </div>
  );
}

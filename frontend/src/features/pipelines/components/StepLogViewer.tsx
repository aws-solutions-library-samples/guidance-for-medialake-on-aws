/**
 * StepLogViewer — the log body for a single step attempt.
 *
 * Reads the step-scoped CloudWatch route (no console access) and renders
 * FOUR outcomes that must never collapse into one another, because each implies
 * a different next action for the operator:
 *
 *   1. permission denied  — the caller lacks `pipelines:read_logs`.
 *   2. logs expired       — the step ran outside the configured retention window,
 *                           so the lines are genuinely gone.
 *   3. no lines           — the step ran and said nothing.
 *   4. lines              — with the search/paging controls below.
 *
 * Searching and ordering are pushed to the server, not applied here. Dropping
 * lines client-side after a page came back would desynchronise the visible
 * count from the pagination cursor, so "load more" would skip content.
 *
 * How the lines are SHOWN — parsed into rows with a level, a sentence and
 * expandable fields, a level filter over what is loaded, copy and download —
 * belongs to the shared `LogViewer`. This component keeps what only a step
 * knows: where its lines come from, the four outcomes, and paging.
 */

import { useState } from 'react';
import { Search, ArrowDownUp, RadioTower } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Input, Spinner } from '@/shared/components/ui/primitives';
import { ApiError } from '@/shared/api';
import { useStepLogs, type StepLogLine } from '../api/executions';
import { CopyTextButton, LogViewer } from '@/shared/components/structured';

export interface StepLogViewerProps {
  pipelineId: string;
  executionId: string;
  /** The step's SFN state name (the API's stepId path segment). */
  stepName: string;
  /** Specific redrive epoch. Omit for the step's latest attempt. */
  attempt?: number;
  /** Poll for new lines — pass true while the step is still running. */
  live?: boolean;
  /** Skip the fetch entirely (e.g. the tab is not open). */
  enabled?: boolean;
}

export function StepLogViewer({
  pipelineId,
  executionId,
  stepName,
  attempt,
  live = false,
  enabled = true,
}: StepLogViewerProps) {
  const { t } = useI18n('workflows');
  // `draft` is what the user is typing; `query` is what has been submitted.
  // Separating them is what keeps a CloudWatch call off every keystroke.
  const [draft, setDraft] = useState('');
  const [query, setQuery] = useState('');
  const [order, setOrder] = useState<'asc' | 'desc'>('asc');
  // Accumulated pages. Cursor paging is forward-only, so pages are appended
  // rather than replacing the view — "load more" must not lose what was read.
  const [pages, setPages] = useState<StepLogLine[][]>([]);
  const [cursor, setCursor] = useState<string | undefined>(undefined);

  const { data, isLoading, isFetching, error } = useStepLogs(pipelineId, executionId, stepName, {
    enabled,
    attempt,
    order,
    q: query || undefined,
    nextToken: cursor,
    live,
  });

  const permissionDenied =
    ApiError.isApiError(error) && (error.status === 403 || error.code === 'FORBIDDEN');

  /** Reset paging — any change to what is being asked for invalidates the pages. */
  function resetPaging() {
    setPages([]);
    setCursor(undefined);
  }

  function submitSearch() {
    if (draft === query) return;
    setQuery(draft);
    resetPaging();
  }

  function toggleOrder() {
    setOrder((current) => (current === 'asc' ? 'desc' : 'asc'));
    resetPaging();
  }

  function loadMore() {
    if (!data?.nextToken) return;
    setPages((previous) => [...previous, data.logLines]);
    setCursor(data.nextToken);
  }

  if (isLoading) {
    return (
      <div
        className="flex items-center gap-2 py-3 text-sm text-text-secondary"
        data-testid="logs-loading"
      >
        <Spinner size="sm" />
        {t('PIPELINES.EXECUTIONS.DETAIL.LOGS_LOADING')}
      </div>
    );
  }

  if (permissionDenied) {
    return (
      <p className="py-2 text-sm text-text-secondary" data-testid="logs-permission-denied">
        {t('PIPELINES.EXECUTIONS.DETAIL.LOGS_PERMISSION_DENIED')}
      </p>
    );
  }

  if (error) {
    return (
      <p className="py-2 text-sm text-text-secondary" data-testid="logs-error">
        {t('PIPELINES.EXECUTIONS.DETAIL.LOGS_ERROR')}
      </p>
    );
  }

  if (!data) return null;

  const lines = [...pages.flat(), ...data.logLines];
  const searching = query.length > 0;

  const emptyState = data.logsExpired ? (
    <p className="py-2 text-sm text-text-secondary" data-testid="logs-expired">
      {t('PIPELINES.EXECUTIONS.DETAIL.LOGS_EXPIRED', { days: data.retentionDays })}
    </p>
  ) : searching ? (
    <p className="py-2 text-sm text-text-secondary" data-testid="logs-no-matches">
      {t('PIPELINES.EXECUTIONS.DETAIL.LOGS_NO_MATCHES', { query })}
    </p>
  ) : (
    <p className="py-2 text-sm text-text-secondary" data-testid="logs-empty">
      {t('PIPELINES.EXECUTIONS.DETAIL.NO_LOGS')}
    </p>
  );

  return (
    <div className="space-y-2" data-testid="step-log-viewer">
      {/* The shared viewer owns the rows and the view toggles. The two controls
          that change WHICH lines exist — search and order — are passed in, because
          they are server questions: the search term reaches the log store once, on
          Enter, and the order agrees with the paging cursor. The three empty
          states stay distinct on purpose. */}
      <LogViewer
        lines={lines}
        downloadName={`${stepName}-attempt-${attempt ?? 0}.log`}
        ariaLabel={t('PIPELINES.EXECUTIONS.DETAIL.LOGS_TITLE')}
        emptyState={emptyState}
        controls={
          <>
            <div className="flex min-w-[12rem] flex-1 items-center gap-1.5">
              <Search size={14} className="shrink-0 text-text-secondary" aria-hidden="true" />
              <Input
                type="search"
                size="sm"
                value={draft}
                onChange={setDraft}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') submitSearch();
                }}
                onBlur={submitSearch}
                aria-label={t('PIPELINES.EXECUTIONS.DETAIL.LOGS_SEARCH_LABEL')}
                placeholder={t('PIPELINES.EXECUTIONS.DETAIL.LOGS_SEARCH_PLACEHOLDER')}
                // Note: the primitive puts data-* on its wrapper, not the <input>,
                // so the field itself is reached by its searchbox role.
                data-testid="logs-search"
              />
            </div>
            <Button
              variant="outline"
              size="sm"
              onPress={toggleOrder}
              data-testid="logs-order-toggle"
              aria-label={t('PIPELINES.EXECUTIONS.DETAIL.LOGS_ORDER_TOGGLE')}
            >
              <ArrowDownUp size={14} aria-hidden="true" />
              {order === 'asc'
                ? t('PIPELINES.EXECUTIONS.DETAIL.LOGS_ORDER_OLDEST')
                : t('PIPELINES.EXECUTIONS.DETAIL.LOGS_ORDER_NEWEST')}
            </Button>
          </>
        }
        status={
          live ? (
            <span
              className="inline-flex items-center gap-1 text-xs text-wf-status-running"
              role="status"
              data-testid="logs-live"
            >
              <RadioTower size={13} aria-hidden="true" />
              {t('PIPELINES.EXECUTIONS.DETAIL.LOGS_LIVE')}
              {isFetching && <Spinner size="sm" />}
            </span>
          ) : undefined
        }
      />

      {/* Truncation is reported even when a cursor exists: it tells the operator
          that what they are reading is a window, not the whole story. */}
      {data.truncated && (
        <p className="text-xs text-text-secondary" data-testid="logs-truncated">
          {t('PIPELINES.EXECUTIONS.DETAIL.LOGS_TRUNCATED', { count: lines.length })}
        </p>
      )}

      {/* Paging + provenance. The log group is shown so an operator can take the
          same query to the console if they need to widen it. */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        {data.nextToken ? (
          <Button
            variant="outline"
            size="sm"
            onPress={loadMore}
            isDisabled={isFetching}
            data-testid="logs-load-more"
          >
            {t('PIPELINES.EXECUTIONS.DETAIL.LOGS_LOAD_MORE')}
          </Button>
        ) : (
          <span />
        )}
        {data.logGroup && (
          <span className="flex min-w-0 items-center gap-1">
            <span
              className="truncate font-mono text-xs text-text-secondary"
              title={data.logGroup}
              data-testid="logs-source"
            >
              {data.logGroup}
            </span>
            {/* The name is here to be taken to the console, so it can be copied. */}
            <CopyTextButton
              text={data.logGroup}
              label={t('PIPELINES.EXECUTIONS.DETAIL.LOGS_COPY_SOURCE')}
              iconOnly
              data-testid="logs-source-copy"
            />
          </span>
        )}
      </div>
    </div>
  );
}

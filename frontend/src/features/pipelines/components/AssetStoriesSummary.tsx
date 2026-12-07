/**
 * AssetStoriesSummary — the stories (correlations) an asset took part in, one line
 * each, from the server-side summary (E-5).
 *
 * Pipeline names are neutral membership chips. The summary endpoint does not
 * expose a pipeline-to-pipeline causal order, so arrows here would invent one;
 * the linked run chain view remains the place to inspect proven graph edges.
 */

import { Link } from '@tanstack/react-router';
import { Network } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Spinner } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils/format';
import { useAssetCorrelations, type AssetCorrelationLine } from '../api/correlations';

export interface AssetStoriesSummaryProps {
  assetId: string;
}

export function AssetStoriesSummary({ assetId }: AssetStoriesSummaryProps) {
  const { t } = useI18n('workflows');
  const { data, isLoading, error } = useAssetCorrelations(assetId);

  if (isLoading) {
    return (
      <div className="flex items-center gap-2 px-1 text-xs text-text-tertiary" role="status">
        <Spinner size="sm" />
        {t('PIPELINES.CORRELATIONS.LOADING')}
      </div>
    );
  }
  if (error || !data || data.correlations.length === 0) return null;

  return (
    <section data-testid="asset-stories">
      <h4 className="text-[10px] font-semibold uppercase tracking-wide text-text-tertiary">
        {t('PIPELINES.CORRELATIONS.ASSET.TITLE', { count: data.correlationCount })}
      </h4>
      <ul className="mt-1.5 space-y-1.5">
        {data.correlations.map((line) => (
          <StoryLine key={line.correlationId} line={line} />
        ))}
      </ul>
      {data.truncated && (
        <p
          className="mt-1.5 text-xs text-text-tertiary"
          role="note"
          data-testid="asset-stories-truncated"
        >
          {t('PIPELINES.CORRELATIONS.ASSET.TRUNCATED')}
        </p>
      )}
    </section>
  );
}

function StoryLine({ line }: { line: AssetCorrelationLine }) {
  const { t } = useI18n('workflows');
  const running = line.byStatus.running ?? 0;
  const failed = (line.byStatus.failed ?? 0) + (line.byStatus.timed_out ?? 0);
  const started = formatDateTime(line.firstStartTime);
  const ended = formatDateTime(line.lastEndTime);

  return (
    <li
      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border px-2.5 py-1.5 text-xs"
      data-testid={`asset-story-${line.correlationId}`}
    >
      <div className="min-w-0 flex-1">
        {line.pipelineNames.length > 0 ? (
          <ul
            className="flex flex-wrap gap-1"
            aria-label={t('PIPELINES.CORRELATIONS.ASSET.PIPELINE_MEMBERS')}
          >
            {line.pipelineNames.map((pipeline) => (
              <li
                key={pipeline}
                className="rounded-full border border-border bg-surface-variant px-1.5 py-0.5 text-[10px] text-text"
              >
                {pipeline}
              </li>
            ))}
          </ul>
        ) : (
          <div className="truncate font-mono text-text">{line.correlationId}</div>
        )}
        {(started || ended) && (
          <div className="mt-1 text-[10px] text-text-tertiary">
            {started && ended
              ? t('PIPELINES.CORRELATIONS.ASSET.PERIOD', { start: started, end: ended })
              : t('PIPELINES.CORRELATIONS.ASSET.STARTED', { date: started || ended })}
          </div>
        )}
        <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-text-secondary">
          <span>{t('PIPELINES.CORRELATIONS.ASSET.RUNS', { count: line.executionCount })}</span>
          {line.final ? (
            <Badge variant="default">{t('PIPELINES.CORRELATIONS.FINAL')}</Badge>
          ) : (
            <Badge variant="primary">
              {t('PIPELINES.CORRELATIONS.IN_PROGRESS', { count: running })}
            </Badge>
          )}
          {failed > 0 && (
            <Badge variant="danger">{t('PIPELINES.CORRELATIONS.FAILED', { count: failed })}</Badge>
          )}
          {!line.graphComplete && (
            <Badge variant="warning" data-testid="asset-story-incomplete">
              {t('PIPELINES.CORRELATIONS.ASSET.INCOMPLETE', { count: line.unresolvedEdges })}
            </Badge>
          )}
        </div>
      </div>
      <Link
        to="/workflows/correlations/$correlationId"
        params={{ correlationId: line.correlationId }}
        className="inline-flex shrink-0 items-center gap-1 text-primary hover:underline"
      >
        <Network size={12} aria-hidden="true" />
        {t('PIPELINES.CORRELATIONS.ASSET.VIEW_STORY')}
      </Link>
    </li>
  );
}

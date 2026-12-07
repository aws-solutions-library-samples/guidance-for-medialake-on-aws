/**
 * CorrelationCostPanel — what one run chain cost, with every qualification the server
 * attached.
 *
 * The aggregate is the sum of figures a reader could open one run at a time, and
 * it inherits the same honesty rules: a lower bound is labelled a MINIMUM; the two
 * authorities (step meters, model ledger) are shown separately; a run whose rows
 * could not be read is named as MISSING rather than folded in as $0; and model
 * coverage says whether the model figure is still settling (`pending`) or has a
 * nameable hole (`ledger_gap`).
 *
 * Rendered only for a caller holding `pipelines.costs:read`; the parent gates it.
 */

import { useI18n } from '@/i18n';
import { Badge, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useCorrelationCost, type CorrelationCost } from '../../api/correlations';
import { formatUsd } from '../stepInspectorModel';

export interface CorrelationCostPanelProps {
  correlationId: string;
}

export function CorrelationCostPanel({ correlationId }: CorrelationCostPanelProps) {
  const { t } = useI18n('workflows');
  const { data, isLoading, error } = useCorrelationCost(correlationId);

  if (isLoading) {
    return (
      <Surface variant="card">
        <Surface.Body>
          <div className="flex items-center gap-2 py-2 text-sm text-text-secondary">
            <Spinner size="sm" />
            {t('PIPELINES.EXECUTIONS.COST.LOADING')}
          </div>
        </Surface.Body>
      </Surface>
    );
  }
  // Cost is a secondary lens on the run chain; the graph stays useful without it.
  if (error || !data) return null;

  return (
    <Surface variant="card" data-testid="correlation-cost">
      <Surface.Header>
        <h3 className="text-base font-medium text-text">
          {t('PIPELINES.CORRELATIONS.COST.TITLE')}
        </h3>
      </Surface.Header>
      <Surface.Body>
        <Headline data={data} />
        <Authorities data={data} />
        <Notices data={data} />
        <PerExecution data={data} />
        <p className="mt-3 text-[10px] text-text-secondary" data-testid="correlation-cost-basis">
          {t('PIPELINES.EXECUTIONS.COST.BASIS', {
            version: data.priceBookVersion,
            region: data.priceBookRegion,
          })}
        </p>
      </Surface.Body>
    </Surface>
  );
}

function Headline({ data }: { data: CorrelationCost }) {
  const { t } = useI18n('workflows');
  if (!data.meteredAny || data.totalCostUsd === null) {
    return (
      <p className="text-sm text-text-secondary" data-testid="correlation-cost-unmetered">
        {t('PIPELINES.CORRELATIONS.COST.NOT_METERED')}
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-baseline gap-2">
      <span className="font-mono text-2xl text-text" data-testid="correlation-cost-total">
        {formatUsd(data.totalCostUsd)}
      </span>
      {data.amountIsLowerBound && (
        <Badge variant="warning" data-testid="correlation-cost-partial">
          {t('PIPELINES.EXECUTIONS.COST.MINIMUM')}
        </Badge>
      )}
      {!data.final && (
        <Badge variant="default" data-testid="correlation-cost-not-final">
          {t('PIPELINES.CORRELATIONS.COST.NOT_FINAL')}
        </Badge>
      )}
      <span className="text-xs text-text-secondary">
        {t('PIPELINES.CORRELATIONS.COST.ACROSS', { count: data.executionCount })}
      </span>
    </div>
  );
}

function Authorities({ data }: { data: CorrelationCost }) {
  const { t } = useI18n('workflows');
  if (!data.meteredAny) return null;
  return (
    <dl
      className="mt-2 grid grid-cols-2 gap-x-6 gap-y-1 text-sm"
      data-testid="correlation-cost-split"
    >
      <dt className="text-text-secondary">{t('PIPELINES.CORRELATIONS.COST.STEP_SPEND')}</dt>
      <dd className="text-right font-mono tabular-nums text-text">
        {data.stepCostUsd === null ? '—' : formatUsd(data.stepCostUsd)}
      </dd>
      <dt className="text-text-secondary">
        {t('PIPELINES.EXECUTIONS.COST.MODEL_SPEND')}
        <span className="ml-1 text-xs">
          ({t('PIPELINES.EXECUTIONS.COST.MODEL_INVOCATIONS', { count: data.modelInvocationCount })})
        </span>
      </dt>
      <dd className="text-right font-mono tabular-nums text-text">
        {data.modelCostUsd === null ? '—' : formatUsd(data.modelCostUsd)}
      </dd>
    </dl>
  );
}

function Notices({ data }: { data: CorrelationCost }) {
  const { t } = useI18n('workflows');
  const notices: Array<{ id: string; text: string }> = [];
  if (data.missingExecutionCount > 0) {
    notices.push({
      id: 'missing',
      text: t('PIPELINES.CORRELATIONS.COST.MISSING', { count: data.missingExecutionCount }),
    });
  }
  if (data.unpricedServices.length > 0) {
    notices.push({
      id: 'unpriced',
      text: t('PIPELINES.EXECUTIONS.COST.UNPRICED', {
        services: data.unpricedServices.map((e) => `${e.service}/${e.unit}`).join(', '),
      }),
    });
  }
  if (data.modelUnpricedCount > 0) {
    notices.push({
      id: 'model-unpriced',
      text: t('PIPELINES.EXECUTIONS.COST.MODEL_UNPRICED', { count: data.modelUnpricedCount }),
    });
  }
  if (data.modelCoverage === 'pending') {
    notices.push({ id: 'pending', text: t('PIPELINES.CORRELATIONS.COST.COVERAGE_PENDING') });
  }
  if (data.modelCoverage === 'ledger_gap') {
    notices.push({ id: 'ledger-gap', text: t('PIPELINES.CORRELATIONS.COST.COVERAGE_LEDGER_GAP') });
  }
  if (data.truncated) {
    notices.push({ id: 'truncated', text: t('PIPELINES.CORRELATIONS.COST.TRUNCATED') });
  }
  if (notices.length === 0) return null;
  return (
    <ul className="mt-2 space-y-1" data-testid="correlation-cost-notices">
      {notices.map((notice) => (
        <li
          key={notice.id}
          role="note"
          data-testid={`correlation-cost-notice-${notice.id}`}
          className="rounded-md border border-dashed border-border px-2 py-1.5 text-xs text-text-secondary"
        >
          {notice.text}
        </li>
      ))}
    </ul>
  );
}

function PerExecution({ data }: { data: CorrelationCost }) {
  const { t } = useI18n('workflows');
  const priced = data.executions
    .filter((e) => e.totalCostUsd !== null)
    .sort((a, b) => (b.totalCostUsd ?? 0) - (a.totalCostUsd ?? 0));
  if (priced.length === 0) return null;
  return (
    <div className="mt-3">
      <h4 className="text-xs font-medium text-text-secondary">
        {t('PIPELINES.CORRELATIONS.COST.PER_RUN')}
      </h4>
      <ul className="mt-1 space-y-1" data-testid="correlation-cost-runs">
        {priced.map((entry) => (
          <li key={entry.executionId} className="flex items-baseline justify-between gap-3 text-sm">
            <span className="truncate text-text">
              {entry.pipelineName ?? entry.executionId}
              {!entry.complete && (
                <span className="ml-1 text-xs text-text-secondary">
                  ({t('PIPELINES.EXECUTIONS.COST.MINIMUM')})
                </span>
              )}
            </span>
            <span className="font-mono tabular-nums text-text-secondary">
              {formatUsd(entry.totalCostUsd ?? 0)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

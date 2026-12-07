/**
 * ExecutionCostPanel — what this run cost, and which step is responsible.
 *
 * Every claim here is qualified, because a cost number that overstates its own
 * certainty is worse than no number:
 *
 * - The price book version is always shown. It is the basis of the figure, so a
 *   reader can reproduce or dispute it, and a rate correction announces itself.
 * - An incomplete total is labelled a MINIMUM and the unpriced services are
 *   named, so the gap is actionable rather than mysterious.
 * - "Nothing was metered" renders as its own message, never as $0.00 — a zero
 *   would claim the run was free.
 *
 * Rendered only for a caller holding `pipelines.costs:read`; the parent gates it.
 */

import { useI18n } from '@/i18n';
import { Badge, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useExecutionCost, type ExecutionCostResponse } from '../api/executions';
import { formatUsd } from './stepInspectorModel';

export interface ExecutionCostPanelProps {
  executionId: string;
}

export function ExecutionCostPanel({ executionId }: ExecutionCostPanelProps) {
  const { t } = useI18n('workflows');
  const { data, isLoading, error } = useExecutionCost(executionId);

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

  // A cost view is a secondary lens; if it cannot load, the rest of the run
  // detail is still useful, so fail quietly rather than shouting.
  if (error || !data) return null;

  return (
    <Surface variant="card" data-testid="execution-cost">
      <Surface.Header>
        <h3 className="text-base font-medium text-text">{t('PIPELINES.EXECUTIONS.COST.TITLE')}</h3>
      </Surface.Header>
      <Surface.Body>
        <CostHeadline data={data} />
        <UnpricedNotice data={data} />
        <ModelSpend data={data} />
        <TopContributors data={data} />
        {/* The basis of every figure above. Never omitted. */}
        <p className="mt-3 text-[10px] text-text-secondary" data-testid="cost-basis">
          {t('PIPELINES.EXECUTIONS.COST.BASIS', {
            version: data.priceBookVersion,
            region: data.priceBookRegion,
          })}
        </p>
      </Surface.Body>
    </Surface>
  );
}

// Sections

function CostHeadline({ data }: { data: ExecutionCostResponse }) {
  const { t } = useI18n('workflows');

  // Nothing was metered — a run predating metering, or one made only of
  // non-compute states. Saying so beats rendering $0.00.
  if (!data.metered || data.totalCostUsd === null) {
    return (
      <p className="text-sm text-text-secondary" data-testid="cost-unmetered">
        {t('PIPELINES.EXECUTIONS.COST.NOT_METERED')}
      </p>
    );
  }

  return (
    <div className="flex flex-wrap items-baseline gap-2">
      <span className="font-mono text-2xl text-text" data-testid="cost-total">
        {formatUsd(data.totalCostUsd)}
      </span>
      {!data.complete && (
        <Badge variant="warning" data-testid="cost-partial">
          {t('PIPELINES.EXECUTIONS.COST.MINIMUM')}
        </Badge>
      )}
      <span className="text-xs text-text-secondary">
        {t('PIPELINES.EXECUTIONS.COST.ATTRIBUTED')}
      </span>
    </div>
  );
}

/**
 * Names the services that were metered but had no rate. Naming them turns "the
 * total might be low" into something someone can fix by adding a rate.
 */
function UnpricedNotice({ data }: { data: ExecutionCostResponse }) {
  const { t } = useI18n('workflows');
  if (data.unpricedServices.length === 0) return null;
  return (
    <p
      className="mt-2 rounded-md border border-dashed border-border px-2 py-1.5 text-xs text-text-secondary"
      role="note"
      data-testid="cost-unpriced"
    >
      {t('PIPELINES.EXECUTIONS.COST.UNPRICED', {
        services: data.unpricedServices.map((entry) => `${entry.service}/${entry.unit}`).join(', '),
      })}
    </p>
  );
}

/**
 * The model-ledger half of the total (E-3). Shown as its own line because it comes
 * from a different authority than the step meters — the Models Service priced each
 * call when it happened — and because an invocation IT could not price is a hole
 * in the total that `unpricedServices` (a price-book concept) would never name.
 */
function ModelSpend({ data }: { data: ExecutionCostResponse }) {
  const { t } = useI18n('workflows');
  if (data.modelInvocationCount === 0) return null;
  return (
    <div className="mt-2" data-testid="cost-model-spend">
      <div className="flex items-baseline justify-between gap-3 text-sm">
        <span className="text-text-secondary">
          {t('PIPELINES.EXECUTIONS.COST.MODEL_SPEND')}
          <span className="ml-1 text-xs">
            (
            {t('PIPELINES.EXECUTIONS.COST.MODEL_INVOCATIONS', { count: data.modelInvocationCount })}
            )
          </span>
        </span>
        <span className="font-mono tabular-nums text-text" data-testid="cost-model-total">
          {data.modelCostUsd === null ? '—' : formatUsd(data.modelCostUsd)}
        </span>
      </div>
      {data.modelUnpricedCount > 0 && (
        <p
          className="mt-1 rounded-md border border-dashed border-border px-2 py-1.5 text-xs text-text-secondary"
          role="note"
          data-testid="cost-model-unpriced"
        >
          {t('PIPELINES.EXECUTIONS.COST.MODEL_UNPRICED', { count: data.modelUnpricedCount })}
        </p>
      )}
    </div>
  );
}

/** The costliest steps — the reason this panel exists. */
function TopContributors({ data }: { data: ExecutionCostResponse }) {
  const { t } = useI18n('workflows');
  if (data.topContributors.length === 0) return null;
  return (
    <div className="mt-3">
      <h4 className="text-xs font-medium text-text-secondary">
        {t('PIPELINES.EXECUTIONS.COST.TOP_STEPS')}
      </h4>
      <ul className="mt-1 space-y-1" data-testid="cost-top-steps">
        {data.topContributors.map((entry) => (
          <li
            key={`${entry.stepName}#${entry.attempt}`}
            className="flex items-baseline justify-between gap-3 text-sm"
          >
            <span className="truncate text-text">{entry.stepName}</span>
            <span className="font-mono tabular-nums text-text-secondary">
              {formatUsd(entry.costUsd)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

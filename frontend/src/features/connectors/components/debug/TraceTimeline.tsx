/**
 * TraceTimeline — the single-object ingestion trace.
 *
 * Renders the ordered ingestion path (Received → Prefix → Classified → POST /assets Decision →
 * Outcome) with a per-step status, the decisive (anchor) step highlighted, taxonomy error text
 * on a failure, and a no-secrets footer. Assembled entirely from typed backend signals.
 */

import { clsx } from 'clsx';
import { Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { ObjectTrace } from '../../types';
import { OutcomePill } from './OutcomePill';

export interface TraceTimelineProps {
  trace: ObjectTrace;
}

export function TraceTimeline({ trace }: TraceTimelineProps) {
  const { t } = useI18n(['settings']);

  return (
    <Surface variant="card" className="p-4 space-y-4">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="text-xs text-text-secondary">{t('CONNECTORS.DEBUG.TRACE.OBJECT')}</p>
          <p className="truncate font-mono text-sm text-text" title={trace.storageUri}>
            {trace.storageUri}
          </p>
        </div>
        <OutcomePill outcome={trace.outcome} />
      </div>

      <ol className="space-y-2">
        {trace.steps.map((step, index) => (
          <li
            key={`${step.stage}-${index}`}
            className={clsx(
              'flex items-start gap-3 rounded-md border p-3',
              step.isAnchor ? 'border-primary bg-primary/5' : 'border-border'
            )}
          >
            <div className="flex-1 min-w-0 space-y-1">
              <div className="flex items-center gap-2">
                <span className="text-sm font-medium text-text">
                  {t(`CONNECTORS.DEBUG.STAGE.${step.stage.toUpperCase()}`, {
                    defaultValue: step.stage,
                  })}
                </span>
                <OutcomePill outcome={step.status} />
                {step.isAnchor ? (
                  <span className="text-xs font-medium text-primary">
                    {t('CONNECTORS.DEBUG.TRACE.ANCHOR')}
                  </span>
                ) : null}
              </div>
              {step.detail ? <p className="text-sm text-text-secondary">{step.detail}</p> : null}
              {step.errorCode ? (
                <p className="font-mono text-xs text-status-error-text">
                  {step.errorCode}
                  {step.retryability ? ` · ${step.retryability}` : ''}
                </p>
              ) : null}
            </div>
          </li>
        ))}
      </ol>

      {trace.noSecrets ? (
        <p className="text-xs text-text-tertiary">{t('CONNECTORS.DEBUG.TRACE.NO_SECRETS')}</p>
      ) : null}
    </Surface>
  );
}

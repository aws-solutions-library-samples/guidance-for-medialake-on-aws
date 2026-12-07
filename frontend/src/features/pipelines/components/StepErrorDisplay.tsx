/**
 * StepErrorDisplay — labeled error-class state for a failed step.
 *
 * Renders the contract error class (throttled / transient / permanent /
 * timeout / contract / credential) as a colored Badge — or "Unrecognized
 * Failure" when `classified: false` — plus the raw error type, the error
 * message/context from error.json, and the retry state (attempt N of M) when
 * the step was retried. EN + FR via i18n; the badge carries the visible label
 * itself so it is announced as-is (WCAG 2.1 AA — not color-only: the class is
 * always conveyed as text).
 */

import { useI18n } from '@/i18n';
import { Badge, type BadgeVariant } from '@/shared/components/ui/primitives';
import { ExecutionErrorMessage } from './ExecutionErrorMessage';
import type { ErrorClass, StepExecution } from '../types';

/** Badge color per error class — semantic status tokens only. */
const CLASS_VARIANT: Record<ErrorClass, BadgeVariant> = {
  throttled: 'warning',
  transient: 'warning',
  permanent: 'danger',
  timeout: 'warning',
  contract: 'danger',
  credential: 'danger',
  // A deliberate stop is the pipeline working as designed, not a fault.
  stopped: 'default',
};

/** i18n key suffix per error class (SCREAMING_SNAKE_CASE keys). */
const CLASS_KEY: Record<ErrorClass, string> = {
  throttled: 'THROTTLED',
  transient: 'TRANSIENT',
  permanent: 'PERMANENT',
  timeout: 'TIMEOUT',
  contract: 'CONTRACT',
  credential: 'CREDENTIAL',
  stopped: 'STOPPED',
};

export interface StepErrorDisplayProps {
  step: StepExecution;
  /** Total attempts recorded for this step (retry state, when > 1). */
  attemptCount?: number;
  /** Configured max attempts, when known (renders "Attempt N of M"). */
  maxAttempts?: number;
}

export function StepErrorDisplay({ step, attemptCount, maxAttempts }: StepErrorDisplayProps) {
  const { t } = useI18n('workflows');

  if (!step.errorType && !step.errorMessage) {
    return null;
  }

  const errorClass = step.classified ? (step.errorClass ?? null) : null;
  const classLabel = errorClass
    ? t(`PIPELINES.EXECUTIONS.DETAIL.ERROR_CLASSES.${CLASS_KEY[errorClass]}`)
    : t('PIPELINES.EXECUTIONS.DETAIL.ERROR_CLASSES.UNRECOGNIZED');
  const classVariant: BadgeVariant = errorClass ? CLASS_VARIANT[errorClass] : 'default';

  const showRetryState = attemptCount != null && attemptCount > 1;
  const handling = step.failureHandled?.handling;

  return (
    <div className="space-y-2" data-testid="step-error-display">
      {handling && (
        <p className="text-sm text-text-secondary" data-testid="failure-handled">
          <Badge variant="default">{t('PIPELINES.EXECUTIONS.DETAIL.FAILURE_HANDLED.BADGE')}</Badge>{' '}
          {handling === 'join_tolerated'
            ? t('PIPELINES.EXECUTIONS.DETAIL.FAILURE_HANDLED.JOIN_TOLERATED')
            : t('PIPELINES.EXECUTIONS.DETAIL.FAILURE_HANDLED.FAILURE_OUTPUT')}
        </p>
      )}
      <dl className="space-y-2 text-sm">
        <div className="flex flex-wrap items-center gap-2">
          <dt className="text-text-secondary">{t('PIPELINES.EXECUTIONS.DETAIL.ERROR_CLASS')}</dt>
          <dd>
            <Badge variant={classVariant} data-testid="error-class-badge">
              {classLabel}
            </Badge>
          </dd>
          {step.errorType && (
            <dd className="font-mono text-xs text-text-secondary" data-testid="error-type">
              {step.errorType}
            </dd>
          )}
          {showRetryState && (
            <dd
              className="rounded-full border border-border px-2 py-0.5 text-xs text-text-secondary"
              data-testid="retry-state"
            >
              {maxAttempts != null
                ? t('PIPELINES.EXECUTIONS.DETAIL.RETRY_STATE', {
                    current: attemptCount,
                    max: maxAttempts,
                  })
                : t('PIPELINES.EXECUTIONS.DETAIL.ATTEMPTS', { count: attemptCount })}
            </dd>
          )}
        </div>
        {step.errorMessage && (
          <div>
            <dt className="text-text-secondary">
              {t('PIPELINES.EXECUTIONS.DETAIL.ERROR_MESSAGE')}
            </dt>
            {/* error.json's cause is normally a serialized Lambda error payload.
                ExecutionErrorMessage surfaces the sentence and keeps the stack
                and the full payload one click away — the same treatment the
                execution-level panel gives it. */}
            <dd className="mt-0.5">
              <ExecutionErrorMessage raw={step.errorMessage} outerErrorType={step.errorType} />
            </dd>
          </div>
        )}
      </dl>
    </div>
  );
}

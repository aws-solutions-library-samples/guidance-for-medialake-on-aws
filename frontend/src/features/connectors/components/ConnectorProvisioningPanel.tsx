/**
 * ConnectorProvisioningPanel — a connector being created, step by step.
 *
 * The detail page shows it in place of the stats while the connector's `status` is
 * `provisioning` (or its creation failed). It reads the connector's `provisioning` block,
 * which the realtime frames and the fallback poll keep fresh: a progress bar, the current
 * step's label and the list of steps with done / in progress / to do marks. A failed
 * creation shows the error and offers Retry and Delete.
 *
 * Generic for every connector type; the labels come from the step keys the contract names
 * (`model/provisioning`), and an unknown key reads "Step N of M".
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { AlertTriangle, CheckCircle, Circle, Loader2, RotateCw, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { Button, ProgressBar, Surface } from '@/shared/components/ui/primitives';
import { provisioningPercent, stepLabel, stepRows, type StepMark } from '../model/provisioning';
import type { Connector, ConnectorProvisioning } from '../types';

const MARK_TEXT: Record<StepMark, string> = {
  done: 'CONNECTORS.PROVISIONING.MARK_DONE',
  current: 'CONNECTORS.PROVISIONING.MARK_CURRENT',
  todo: 'CONNECTORS.PROVISIONING.MARK_TODO',
  failed: 'CONNECTORS.PROVISIONING.MARK_FAILED',
};

function MarkIcon({ mark }: { mark: StepMark }) {
  switch (mark) {
    case 'done':
      return <CheckCircle className="h-4 w-4 text-status-success-text" aria-hidden="true" />;
    case 'current':
      // The spinner only turns for a person who has not asked for less motion.
      return (
        <Loader2
          className="h-4 w-4 text-primary motion-safe:animate-spin"
          aria-hidden="true"
          data-testid="provisioning-step-spinner"
        />
      );
    case 'failed':
      return <AlertTriangle className="h-4 w-4 text-status-error-text" aria-hidden="true" />;
    default:
      return <Circle className="h-4 w-4 text-text-secondary" aria-hidden="true" />;
  }
}

/** The small bar and line a list card shows for a connector being set up. */
export function ConnectorProvisioningBar({
  provisioning,
  label,
}: {
  provisioning: ConnectorProvisioning;
  label: string;
}) {
  const { t } = useI18n(['settings', 'common']);
  const total = Math.max(provisioning.totalSteps, 1);
  const text = t('CONNECTORS.PROVISIONING.LIST_SETTING_UP', {
    step: Math.min(provisioning.step, total),
    total,
  });
  return (
    <div className="space-y-1" data-testid="connector-card-provisioning">
      <ProgressBar
        aria-label={label}
        valueLabel={text}
        value={provisioningPercent(provisioning)}
        minValue={0}
        maxValue={100}
      />
      <p className="text-xs text-text-secondary">{text}</p>
    </div>
  );
}

export interface ConnectorProvisioningPanelProps {
  connector: Connector;
  /** Retry a failed creation. Offered to a holder of `connectors:create`. */
  onRetry: () => void;
  isRetrying?: boolean;
  /** Open the delete dialog. Offered to a holder of `connectors:delete`. */
  onDelete: () => void;
}

export function ConnectorProvisioningPanel({
  connector,
  onRetry,
  isRetrying,
  onDelete,
}: ConnectorProvisioningPanelProps) {
  const { t } = useI18n(['settings', 'common']);
  const provisioning = connector.provisioning;

  // Plan steps in the middle are learned as they are reached: remember each one's key.
  const [seen, setSeen] = useState<Record<number, string>>({});
  if (provisioning?.stepKey && seen[provisioning.step] !== provisioning.stepKey) {
    setSeen({ ...seen, [provisioning.step]: provisioning.stepKey });
  }

  if (!provisioning) {
    // Created, but the record has no progress yet: an indeterminate bar, not a blank page.
    return (
      <Surface variant="card" className="space-y-3 p-6" data-testid="connector-provisioning">
        <h2 className="text-lg font-semibold text-text">{t('CONNECTORS.PROVISIONING.TITLE')}</h2>
        <ProgressBar aria-label={t('CONNECTORS.PROVISIONING.PROGRESS_ARIA')} isIndeterminate />
      </Surface>
    );
  }

  const total = Math.max(provisioning.totalSteps, 1);
  const step = Math.min(Math.max(provisioning.step, 1), total);
  const failed = provisioning.state === 'failed';
  const rows = stepRows(provisioning, seen);
  const current = stepLabel(t, provisioning.stepKey, step, total);
  const stepOf = t('CONNECTORS.PROVISIONING.STEP_OF', { step, total });

  return (
    <Surface
      variant="card"
      className="space-y-5 p-6"
      data-testid="connector-provisioning"
      data-state={provisioning.state}
    >
      <div className="space-y-1">
        <h2 className="text-lg font-semibold text-text">
          {failed ? t('CONNECTORS.PROVISIONING.FAILED_TITLE') : t('CONNECTORS.PROVISIONING.TITLE')}
        </h2>
        <p className="text-sm text-text-secondary">
          {failed ? t('CONNECTORS.PROVISIONING.FAILED_DESC') : t('CONNECTORS.PROVISIONING.DESC')}
        </p>
      </div>

      {failed && provisioning.error && (
        <div
          role="alert"
          className="rounded-lg border border-status-error-text/40 bg-status-error-bg p-3 text-sm text-status-error-text"
          data-testid="provisioning-error"
        >
          <p className="font-mono text-xs">
            {t('CONNECTORS.PROVISIONING.ERROR_CODE', { code: provisioning.error.code })}
          </p>
          <p className="mt-1">{provisioning.error.message}</p>
        </div>
      )}

      <div className="space-y-2">
        <ProgressBar
          aria-label={t('CONNECTORS.PROVISIONING.PROGRESS_ARIA')}
          valueLabel={`${stepOf}: ${current}`}
          value={provisioningPercent(provisioning)}
          minValue={0}
          maxValue={100}
          className={clsx(failed && 'opacity-70')}
        />
        <p className="text-sm font-medium text-text" data-testid="provisioning-current">
          {stepOf}
          {': '}
          {current}
        </p>
        {/* Announces each new step to a screen reader without moving focus. */}
        <div role="status" aria-live="polite" className="sr-only" data-testid="provisioning-live">
          {failed ? t('CONNECTORS.PROVISIONING.FAILED_TITLE') : `${stepOf}: ${current}`}
        </div>
      </div>

      <ol className="space-y-1.5" aria-label={t('CONNECTORS.PROVISIONING.STEPS_ARIA')}>
        {rows.map((row) => (
          <li
            key={row.position}
            className={clsx(
              'flex items-center gap-2 text-sm',
              row.mark === 'todo' ? 'text-text-secondary' : 'text-text',
              row.mark === 'current' && 'font-medium'
            )}
            data-testid={`provisioning-step-${row.position}`}
            data-mark={row.mark}
            aria-current={row.mark === 'current' ? 'step' : undefined}
          >
            <MarkIcon mark={row.mark} />
            <span>{stepLabel(t, row.key, row.position, total)}</span>
            <span className="sr-only">{t(MARK_TEXT[row.mark])}</span>
          </li>
        ))}
      </ol>

      {failed && (
        <div className="flex flex-wrap items-center gap-3">
          <PermissionGate action="create" subject="Connector">
            <Button
              onPress={onRetry}
              isPending={isRetrying}
              isDisabled={isRetrying}
              data-testid="provisioning-retry"
            >
              <RotateCw className="mr-1.5 h-4 w-4" aria-hidden="true" />
              {t('CONNECTORS.PROVISIONING.RETRY')}
            </Button>
          </PermissionGate>
          <PermissionGate action="delete" subject="Connector">
            <Button
              variant="ghost"
              onPress={onDelete}
              className="border-danger/40 text-danger hover:bg-danger/10"
              data-testid="provisioning-delete"
            >
              <Trash2 className="mr-1.5 h-4 w-4" aria-hidden="true" />
              {t('CONNECTORS.PROVISIONING.DELETE')}
            </Button>
          </PermissionGate>
        </div>
      )}
    </Surface>
  );
}

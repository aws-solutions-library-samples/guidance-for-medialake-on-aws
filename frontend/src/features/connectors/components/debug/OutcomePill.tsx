/**
 * OutcomePill — the shared outcome vocabulary for the Debug Console.
 *
 * One consistent colour language across the trace, the invocation stream, and the DLQ review:
 * success (registered/ingested), neutral (no-op/skipped/by-design), failure, in-flight, and
 * review. Keeps every surface reading the same taxonomy.
 */

import { clsx } from 'clsx';
import { Chip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { outcomeTone, type OutcomeTone } from './tone';

const TONE_CLASSES: Record<OutcomeTone, string> = {
  success: 'bg-status-success-bg text-status-success-text',
  danger: 'bg-status-error-bg text-status-error-text',
  warning: 'bg-status-warning-bg text-status-warning-text',
  info: 'bg-status-info-bg text-status-info-text',
  neutral: 'bg-surface-variant text-text-secondary',
};

export interface OutcomePillProps {
  outcome: string;
  className?: string;
}

export function OutcomePill({ outcome, className }: OutcomePillProps) {
  const { t } = useI18n(['settings']);
  const tone = outcomeTone(outcome);
  return (
    <Chip
      size="sm"
      className={clsx('px-2 whitespace-nowrap', TONE_CLASSES[tone], className)}
      data-tone={tone}
    >
      {t(`CONNECTORS.DEBUG.OUTCOME.${outcome.toUpperCase()}`, { defaultValue: outcome })}
    </Chip>
  );
}

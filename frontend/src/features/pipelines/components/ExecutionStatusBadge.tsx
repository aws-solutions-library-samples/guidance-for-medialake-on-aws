/**
 * ExecutionStatusBadge — Color-coded badge for execution status.
 *
 * Maps execution statuses to semantic Badge variants.
 * RUNNING status includes a spinner indicator.
 */

import { Badge, Spinner, type BadgeVariant } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { ExecutionStatus } from '../types';

// Status → Badge variant mapping

const STATUS_VARIANT_MAP: Record<ExecutionStatus, BadgeVariant> = {
  running: 'primary',
  succeeded: 'success',
  failed: 'danger',
  timed_out: 'warning',
  aborted: 'default',
  cached: 'default',
};

// Component

interface ExecutionStatusBadgeProps {
  status: ExecutionStatus;
}

export function ExecutionStatusBadge({ status }: ExecutionStatusBadgeProps) {
  const { t } = useI18n('workflows');
  const variant = STATUS_VARIANT_MAP[status] ?? 'default';

  return (
    <Badge variant={variant}>
      {status === 'running' && <Spinner size="sm" className="mr-1.5" />}
      {t(`PIPELINES.EXECUTIONS.STATUS.${status.toUpperCase()}`)}
    </Badge>
  );
}

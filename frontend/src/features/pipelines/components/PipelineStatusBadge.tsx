/**
 * PipelineStatusBadge — Color-coded badge for pipeline deployment status.
 *
 * Maps pipeline statuses to semantic Badge variants.
 */

import { Badge, type BadgeVariant } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { PipelineStatus } from '../types';

// Status → Badge variant mapping

const STATUS_VARIANT_MAP: Record<string, BadgeVariant> = {
  draft: 'default',
  initializing: 'warning',
  validating: 'warning',
  provisioning: 'warning',
  creating_resources: 'warning',
  processing_nodes: 'warning',
  building_asl: 'warning',
  creating_state_machine: 'warning',
  creating_event_rules: 'warning',
  finalizing: 'warning',
  deployed: 'success',
  active: 'success',
  failed: 'danger',
  deleting: 'danger',
  deleted: 'danger',
  paused: 'default',
};

// Component

interface PipelineStatusBadgeProps {
  status: PipelineStatus;
}

export function PipelineStatusBadge({ status }: PipelineStatusBadgeProps) {
  const { t } = useI18n('workflows');
  const key = String(status ?? '').trim();
  const variant = STATUS_VARIANT_MAP[key.toLowerCase()] ?? 'default';

  // Humanized fallback so an unmapped/empty status never renders a raw i18n
  // key (e.g. "PIPELINES.STATUS.DELETED" or "PIPELINES.STATUS.").
  const humanized = key
    ? key.charAt(0).toUpperCase() + key.slice(1).toLowerCase().replace(/_/g, ' ')
    : t('PIPELINES.STATUS.UNKNOWN', { defaultValue: 'Unknown' });
  const label = key
    ? t(`PIPELINES.STATUS.${key.toUpperCase()}`, { defaultValue: humanized })
    : humanized;

  return <Badge variant={variant}>{label}</Badge>;
}

/**
 * ModelStatusBadge — displays model lifecycle status.
 */

import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { ModelAccess, ModelStatus } from '../types';

const statusVariantMap: Record<ModelStatus, 'success' | 'warning' | 'danger' | 'default'> = {
  active: 'success',
  preview: 'default',
  deprecated: 'warning',
  removed: 'danger',
};

interface ModelStatusBadgeProps {
  status: ModelStatus;
  /**
   * Why the integration cannot invoke the model, when it cannot. Takes over the
   * badge: a model that cannot be called is not usefully "Active", and showing
   * it as such is what made voice changer / voice design models look usable.
   * The reason is exposed on hover and to assistive tech.
   */
  unsupportedReason?: string;
  /**
   * The provider account's entitlement. `request_access` takes over the badge as
   * "Access required" — but only after `unsupportedReason`: a model Media Lake
   * cannot call stays "Not supported yet" even when the account is also not
   * entitled, because requesting access alone would not make it usable.
   */
  access?: ModelAccess;
}

export function ModelStatusBadge({ status, unsupportedReason, access }: ModelStatusBadgeProps) {
  const { t } = useI18n('workflows');

  if (unsupportedReason) {
    const label = t('AI_MODELS.STATUS.NOT_SUPPORTED');
    return (
      <span title={unsupportedReason} aria-label={`${label}: ${unsupportedReason}`}>
        <Badge variant="warning">{label}</Badge>
      </span>
    );
  }

  if (access === 'request_access') {
    const label = t('AI_MODELS.STATUS.ACCESS_REQUIRED');
    const help = t('AI_MODELS.STATUS.ACCESS_REQUIRED_HELP');
    return (
      <span title={help} aria-label={`${label}: ${help}`}>
        <Badge variant="warning">{label}</Badge>
      </span>
    );
  }

  const variant = statusVariantMap[status] ?? 'default';
  return <Badge variant={variant}>{t(`AI_MODELS.STATUS.${status.toUpperCase()}`)}</Badge>;
}

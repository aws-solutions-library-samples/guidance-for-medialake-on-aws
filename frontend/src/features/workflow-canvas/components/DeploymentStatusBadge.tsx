import { memo } from 'react';
import { Badge, type BadgeVariant } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { DeploymentStatusValue } from '../store';

interface DeploymentStatusBadgeProps {
  status: DeploymentStatusValue;
}

/**
 * Maps the canonical backend deployment status to a semantic badge variant.
 * All in-flight provisioning states share the `warning` variant so the badge
 * reads as "in progress" without enumerating every sub-stage colour.
 */
const STATUS_VARIANT: Record<DeploymentStatusValue, BadgeVariant> = {
  DRAFT: 'default',
  INITIALIZING: 'warning',
  PROVISIONING: 'warning',
  CREATING_RESOURCES: 'warning',
  PROCESSING_NODES: 'warning',
  BUILDING_ASL: 'warning',
  CREATING_STATE_MACHINE: 'warning',
  CREATING_EVENT_RULES: 'warning',
  FINALIZING: 'warning',
  DEPLOYED: 'success',
  FAILED: 'danger',
  DELETING: 'warning',
  DELETED: 'default',
};

/**
 * Maps each status to an existing workflows-namespace i18n label key.
 * Reuses the `DEPLOYMENT.STATUS.*` / `DEPLOYMENT.SUB_STAGE.*` keys already
 * defined for the deployment progress panel — no new keys required.
 */
const STATUS_LABEL_KEY: Record<DeploymentStatusValue, string> = {
  DRAFT: 'DEPLOYMENT.STATUS.DRAFT',
  INITIALIZING: 'DEPLOYMENT.STATUS.INITIALIZING',
  PROVISIONING: 'DEPLOYMENT.STATUS.PROVISIONING',
  CREATING_RESOURCES: 'DEPLOYMENT.SUB_STAGE.CREATING_RESOURCES',
  PROCESSING_NODES: 'DEPLOYMENT.SUB_STAGE.PROCESSING_NODES',
  BUILDING_ASL: 'DEPLOYMENT.SUB_STAGE.BUILDING_ASL',
  CREATING_STATE_MACHINE: 'DEPLOYMENT.SUB_STAGE.CREATING_STATE_MACHINE',
  CREATING_EVENT_RULES: 'DEPLOYMENT.SUB_STAGE.CREATING_EVENT_RULES',
  FINALIZING: 'DEPLOYMENT.SUB_STAGE.FINALIZING',
  DEPLOYED: 'DEPLOYMENT.STATUS.DEPLOYED',
  FAILED: 'DEPLOYMENT.STATUS.FAILED',
  DELETING: 'DEPLOYMENT.STATUS.DELETING',
  DELETED: 'DEPLOYMENT.STATUS.DELETED',
};

export const DeploymentStatusBadge = memo(({ status }: DeploymentStatusBadgeProps) => {
  const { t } = useI18n('workflows');
  return (
    <Badge variant={STATUS_VARIANT[status] ?? 'default'} className="text-xs font-semibold">
      {t(STATUS_LABEL_KEY[status] ?? 'DEPLOYMENT.STATUS.DRAFT')}
    </Badge>
  );
});

DeploymentStatusBadge.displayName = 'DeploymentStatusBadge';

export default DeploymentStatusBadge;

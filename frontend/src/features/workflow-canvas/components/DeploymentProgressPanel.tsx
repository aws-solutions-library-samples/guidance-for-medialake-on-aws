/**
 * DeploymentProgressPanel — live deployment progress for a pipeline.
 *
 * Shows a linear progress indicator tied to the provisioning sub-stage,
 * the current status label, and (on failure) a localized error message
 * with a retry / dismiss button row.
 *
 * Uses `Surface variant="panel"`, semantic color tokens, and GPU-only
 * `framer-motion` animations (`opacity` + `transform`). All strings pass
 * through `useI18n('workflows')`.
 */

import { memo, useCallback } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { AlertCircle, CheckCircle2, Loader2, X } from 'lucide-react';
import { Surface, Badge, Button, ProgressBar } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { api } from '@/shared/api';
import { useApiError } from '@/shared/api';
import {
  useDeploymentStatus,
  useDeploymentSubStage,
  useDeploymentError,
  useDeploymentActions,
} from '../store';
import type { DeploymentError, DeploymentStatusValue, DeploymentSubStage } from '../store';

// Types

export interface DeploymentProgressPanelProps {
  pipelineId: string;
  onClose?: () => void;
}

// Constants (pure, exported for testing)

/** Sub-stage ordering → percentage mapping for the progress bar. */
export const SUB_STAGE_PERCENT: Record<DeploymentSubStage, number> = {
  CREATING_RESOURCES: 15,
  PROCESSING_NODES: 30,
  BUILDING_ASL: 50,
  CREATING_STATE_MACHINE: 70,
  CREATING_EVENT_RULES: 85,
  FINALIZING: 95,
};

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

const SUB_STAGE_LABEL_KEY: Record<DeploymentSubStage, string> = {
  CREATING_RESOURCES: 'DEPLOYMENT.SUB_STAGE.CREATING_RESOURCES',
  PROCESSING_NODES: 'DEPLOYMENT.SUB_STAGE.PROCESSING_NODES',
  BUILDING_ASL: 'DEPLOYMENT.SUB_STAGE.BUILDING_ASL',
  CREATING_STATE_MACHINE: 'DEPLOYMENT.SUB_STAGE.CREATING_STATE_MACHINE',
  CREATING_EVENT_RULES: 'DEPLOYMENT.SUB_STAGE.CREATING_EVENT_RULES',
  FINALIZING: 'DEPLOYMENT.SUB_STAGE.FINALIZING',
};

/** Stable backend error codes → i18n keys. Unknown codes fall back to UNKNOWN. */
const ERROR_CODE_KEY: Record<string, string> = {
  PIPE_VALIDATION_INVALID_GRAPH: 'ERRORS.PIPE_VALIDATION_INVALID_GRAPH',
  PIPE_PROVISION_ARTIFACT_MISSING: 'ERRORS.PIPE_PROVISION_ARTIFACT_MISSING',
  PIPE_LOCK_CONFLICT: 'ERRORS.PIPE_LOCK_CONFLICT',
  PIPE_TIMEOUT: 'ERRORS.PIPE_TIMEOUT',
  PIPE_CLEANUP_PARTIAL: 'ERRORS.PIPE_CLEANUP_PARTIAL',
};

// Pure helpers (exported for testing)

/**
 * Compute the progress percentage (0-100) given the current status and
 * sub-stage. DEPLOYED is 100, FAILED preserves the last known sub-stage
 * position, terminal non-deployed states are 0.
 */
export function computeProgressPercent(
  status: DeploymentStatusValue,
  subStage: DeploymentSubStage | null
): number {
  if (status === 'DEPLOYED') return 100;
  if (status === 'DRAFT' || status === 'DELETED') return 0;

  // If status itself is a concrete sub-stage enum value, use that directly.
  if (status in SUB_STAGE_PERCENT) {
    return SUB_STAGE_PERCENT[status as DeploymentSubStage];
  }

  if (subStage) return SUB_STAGE_PERCENT[subStage];

  // INITIALIZING / PROVISIONING without a sub-stage yet: show a small starter.
  if (status === 'INITIALIZING') return 5;
  if (status === 'PROVISIONING') return 10;
  if (status === 'DELETING') return 50;
  if (status === 'FAILED') return 0;
  return 0;
}

/** Resolve an error code to its i18n key (falls back to ERRORS.UNKNOWN). */
export function errorCodeToI18nKey(code: string | undefined | null): string {
  if (!code) return 'ERRORS.UNKNOWN';
  return ERROR_CODE_KEY[code] ?? 'ERRORS.UNKNOWN';
}

// Component

export const DeploymentProgressPanel = memo(function DeploymentProgressPanel({
  pipelineId,
  onClose,
}: DeploymentProgressPanelProps) {
  const { t } = useI18n(['workflows', 'common']);
  const status = useDeploymentStatus(pipelineId);
  const subStage = useDeploymentSubStage(pipelineId);
  const lastError = useDeploymentError(pipelineId);
  const { setLastError } = useDeploymentActions();
  const { handleError } = useApiError({ componentName: 'DeploymentProgressPanel' });

  const progressPercent = computeProgressPercent(status, subStage);
  const isFailed = status === 'FAILED';
  const isDeployed = status === 'DEPLOYED';
  const isInFlight =
    status === 'INITIALIZING' ||
    status === 'PROVISIONING' ||
    status === 'DELETING' ||
    status in SUB_STAGE_PERCENT;

  const statusLabelKey = STATUS_LABEL_KEY[status] ?? 'DEPLOYMENT.STATUS.DRAFT';
  const subStageLabelKey = subStage ? SUB_STAGE_LABEL_KEY[subStage] : null;

  const handleDismiss = useCallback(() => {
    setLastError(pipelineId, null);
    onClose?.();
  }, [pipelineId, setLastError, onClose]);

  const handleRetry = useCallback(async () => {
    try {
      await api.post(`pipelines/${pipelineId}/deploy`);
      setLastError(pipelineId, null);
      logger.info('[DeploymentProgressPanel] Retry requested', { pipelineId });
    } catch (err) {
      handleError(err);
    }
  }, [pipelineId, setLastError, handleError]);

  return (
    <AnimatePresence mode="wait">
      <motion.div
        key={`deployment-panel-${status}`}
        initial={{ opacity: 0, transform: 'translateY(8px)' }}
        animate={{ opacity: 1, transform: 'translateY(0px)' }}
        exit={{ opacity: 0, transform: 'translateY(8px)' }}
        transition={{ duration: 0.25 }}
        aria-label={t('DEPLOYMENT.PANEL_TITLE')}
      >
        <Surface variant="panel" className="min-w-[320px] max-w-md">
          <Surface.Header>
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                {isDeployed && <CheckCircle2 className="w-4 h-4 text-success" />}
                {isFailed && <AlertCircle className="w-4 h-4 text-danger" />}
                {isInFlight && <Loader2 className="w-4 h-4 text-primary animate-spin" />}
                <h3 className="text-sm font-semibold text-text">{t('DEPLOYMENT.PANEL_TITLE')}</h3>
              </div>
              {onClose && (
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={onClose}
                  aria-label={t('common:ACCESSIBILITY.CLOSE_PANEL')}
                >
                  <X className="w-4 h-4" />
                </Button>
              )}
            </div>
          </Surface.Header>

          <Surface.Body className="flex flex-col gap-3">
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm text-text-secondary">{t(statusLabelKey)}</span>
              <Badge
                variant={isDeployed ? 'success' : isFailed ? 'danger' : 'primary'}
                data-testid="deployment-stage-badge"
              >
                {subStageLabelKey ? t(subStageLabelKey) : t(statusLabelKey)}
              </Badge>
            </div>

            <ProgressBar
              value={progressPercent}
              minValue={0}
              maxValue={100}
              aria-label={t('DEPLOYMENT.PANEL_TITLE')}
              data-testid="deployment-progress-bar"
            />

            {isFailed && lastError && (
              <ErrorDetails error={lastError} onDismiss={handleDismiss} onRetry={handleRetry} />
            )}
          </Surface.Body>
        </Surface>
      </motion.div>
    </AnimatePresence>
  );
});

DeploymentProgressPanel.displayName = 'DeploymentProgressPanel';

// Error sub-component

interface ErrorDetailsProps {
  error: DeploymentError;
  onDismiss: () => void;
  onRetry: () => void;
}

function ErrorDetails({ error, onDismiss, onRetry }: ErrorDetailsProps) {
  const { t } = useI18n(['workflows', 'common']);
  const messageKey = errorCodeToI18nKey(error.code);
  const localized = t(messageKey);

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.2 }}
      className="flex flex-col gap-2 rounded-lg border border-danger/25 bg-danger/10 p-3"
      data-testid="deployment-error-block"
    >
      <div className="flex items-center gap-2">
        <Badge variant="danger" data-testid="deployment-error-stage">
          {error.stage}
        </Badge>
        <span className="text-xs text-text-secondary font-mono" data-testid="deployment-error-code">
          {error.code}
        </span>
      </div>
      <p className="text-sm text-text" data-testid="deployment-error-message">
        {localized}
      </p>
      <div className="flex items-center justify-end gap-2">
        <Button size="sm" variant="ghost" onPress={onDismiss}>
          {t('common:ACTIONS.DISMISS')}
        </Button>
        <Button size="sm" variant="primary" onPress={onRetry}>
          {t('DEPLOYMENT.REDEPLOY_BUTTON')}
        </Button>
      </div>
    </motion.div>
  );
}

export default DeploymentProgressPanel;

/**
 * RedeployBanner — notifies the user that canvas changes require a redeploy.
 *
 * Renders when the current canvas hashes diverge from the last deployed
 * manifest AND the pipeline status is DEPLOYED. Clicking "Redeploy"
 * invokes `POST pipelines/{id}/deploy`.
 */

import { memo, useCallback, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { AlertTriangle } from 'lucide-react';
import { Surface, Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { api } from '@/shared/api';
import { useApiError } from '@/shared/api';
import { useDeploymentStatus } from '../store';
import { useRedeployDetection } from '../hooks/useRedeployDetection';

// Types

export interface RedeployBannerProps {
  pipelineId: string;
  /** Optional override: show the banner even without a DEPLOYED status. */
  forceShow?: boolean;
  /** Optional override: treat the current canvas as having changes. */
  hasChangesOverride?: boolean;
}

// Component

export const RedeployBanner = memo(function RedeployBanner({
  pipelineId,
  forceShow = false,
  hasChangesOverride,
}: RedeployBannerProps) {
  const { t } = useI18n('workflows');
  const status = useDeploymentStatus(pipelineId);
  const { needsRedeploy } = useRedeployDetection(pipelineId);
  const { handleError } = useApiError({ componentName: 'RedeployBanner' });
  const [isRedeploying, setIsRedeploying] = useState(false);

  const shouldShow = forceShow || (status === 'DEPLOYED' && (hasChangesOverride ?? needsRedeploy));

  const handleRedeploy = useCallback(async () => {
    if (!pipelineId) return;
    setIsRedeploying(true);
    try {
      await api.post(`pipelines/${pipelineId}/deploy`);
      logger.info('[RedeployBanner] Redeploy requested', { pipelineId });
    } catch (err) {
      handleError(err);
    } finally {
      setIsRedeploying(false);
    }
  }, [pipelineId, handleError]);

  return (
    <AnimatePresence>
      {shouldShow && (
        <motion.div
          key="redeploy-banner"
          initial={{ opacity: 0, transform: 'translateY(-8px)' }}
          animate={{ opacity: 1, transform: 'translateY(0px)' }}
          exit={{ opacity: 0, transform: 'translateY(-8px)' }}
          transition={{ duration: 0.2 }}
          data-testid="redeploy-banner"
        >
          <Surface variant="panel" className="border-warning/40">
            <Surface.Body className="flex items-center justify-between gap-3 py-2">
              <div className="flex items-center gap-2">
                <AlertTriangle className="w-4 h-4 text-warning" />
                <span className="text-sm text-text">{t('DEPLOYMENT.REDEPLOY_NEEDED_BANNER')}</span>
              </div>
              <Button
                size="sm"
                variant="primary"
                onPress={handleRedeploy}
                isDisabled={isRedeploying}
                data-testid="redeploy-banner-button"
              >
                {t('DEPLOYMENT.REDEPLOY_BUTTON')}
              </Button>
            </Surface.Body>
          </Surface>
        </motion.div>
      )}
    </AnimatePresence>
  );
});

RedeployBanner.displayName = 'RedeployBanner';

export default RedeployBanner;

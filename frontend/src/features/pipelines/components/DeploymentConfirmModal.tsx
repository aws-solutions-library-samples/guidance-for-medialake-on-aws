/**
 * DeploymentConfirmModal — Confirmation dialog for pipeline deployment.
 *
 * Shows pipeline name, node count, and a confirmation message.
 * On deploy, calls `useCreatePipeline` mutation. On success,
 * transitions to `DeploymentProgress` with the returned execution_arn.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Dialog, Button, Spinner } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { useCreatePipeline } from '../api';
import type { CreatePipelineInput } from '../types';
import { DeploymentProgress } from './DeploymentProgress';
import { useDeploymentStatus } from '../hooks/useDeploymentStatus';

// Types

interface DeploymentConfirmModalProps {
  isOpen: boolean;
  onClose: () => void;
  pipelineName: string;
  nodeCount: number;
  configuration: CreatePipelineInput;
}

// Component

export function DeploymentConfirmModal({
  isOpen,
  onClose,
  pipelineName,
  nodeCount,
  configuration,
}: DeploymentConfirmModalProps) {
  const { t } = useI18n('workflows');
  const [executionArn, setExecutionArn] = useState<string | null>(null);
  const createPipeline = useCreatePipeline();
  const { deploymentStage, isDeploying, error } = useDeploymentStatus(executionArn);

  const handleDeploy = () => {
    logger.info('[DeploymentConfirmModal] Deploying pipeline', { pipelineName });
    createPipeline.mutate(configuration, {
      onSuccess: (data) => {
        const record = data as unknown as Record<string, unknown>;
        const arn = record.execution_arn as string | undefined;
        if (arn) {
          setExecutionArn(arn);
        }
        logger.info('[DeploymentConfirmModal] Deployment started', {
          pipelineName,
          executionArn: arn,
        });
      },
      onError: (err) => {
        logger.error('[DeploymentConfirmModal] Deploy failed', { error: err });
      },
    });
  };

  const handleClose = () => {
    if (!isDeploying) {
      setExecutionArn(null);
      onClose();
    }
  };

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md">
      <h2 className="text-lg font-semibold text-text">{t('PIPELINES.DEPLOYMENT.CONFIRM_TITLE')}</h2>

      {!executionArn ? (
        <>
          <p className="mt-3 text-sm text-text-secondary">
            {t('PIPELINES.DEPLOYMENT.CONFIRM_MESSAGE', {
              name: pipelineName,
              count: nodeCount,
            })}
          </p>
          <div className="mt-6 flex justify-end gap-2">
            <Button variant="ghost" onPress={handleClose}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button variant="primary" onPress={handleDeploy} isDisabled={createPipeline.isPending}>
              {createPipeline.isPending ? <Spinner size="sm" /> : t('PIPELINES.ACTIONS.DEPLOY')}
            </Button>
          </div>
        </>
      ) : (
        <div className="mt-4">
          <DeploymentProgress currentStage={deploymentStage} error={error} />
          {!isDeploying && (
            <div className="mt-4 flex justify-end">
              <Button variant="primary" onPress={handleClose}>
                {t('common:ACTIONS.CLOSE')}
              </Button>
            </div>
          )}
        </div>
      )}
    </Dialog>
  );
}

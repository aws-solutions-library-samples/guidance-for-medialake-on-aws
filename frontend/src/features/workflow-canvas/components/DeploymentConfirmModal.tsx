import { memo } from 'react';
import { Rocket } from 'lucide-react';
import { Dialog, Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { LearnMoreLink } from '@/features/help';

interface DeploymentConfirmModalProps {
  isOpen: boolean;
  onClose: () => void;
  onConfirm: () => void;
  pipelineName: string;
  nodeCount: number;
}

/**
 * Confirmation dialog shown before deploying a pipeline.
 *
 * Deployment provisions real cloud resources (Step Functions, Lambdas, event
 * rules) asynchronously; the live progress/result is reflected by the header
 * deployment-status badge once polling picks it up.
 */
export const DeploymentConfirmModal = memo(
  ({ isOpen, onClose, onConfirm, pipelineName, nodeCount }: DeploymentConfirmModalProps) => {
    const { t } = useI18n(['workflows', 'common']);

    return (
      <Dialog isOpen={isOpen} onClose={onClose} size="sm">
        <div className="flex items-center gap-2 mb-4">
          <Rocket className="w-5 h-5 text-primary" />
          <h2 className="text-lg font-semibold text-text">
            {t('PIPELINES.DEPLOYMENT.CONFIRM_TITLE')}
          </h2>
          <LearnMoreLink chapter="08-deploying" className="ml-auto" />
        </div>

        <div className="mb-6">
          <p className="text-text-secondary">
            {t('PIPELINES.DEPLOYMENT.CONFIRM_MESSAGE', { name: pipelineName, count: nodeCount })}
          </p>
        </div>

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={() => {
              onConfirm();
              onClose();
            }}
          >
            {t('PIPELINES.ACTIONS.DEPLOY')}
          </Button>
        </div>
      </Dialog>
    );
  }
);

DeploymentConfirmModal.displayName = 'DeploymentConfirmModal';

export default DeploymentConfirmModal;

/**
 * DeprecateNodeDialog
 *
 * Confirmation dialog for deprecating a catalog node with an optional
 * deprecation message shown to pipeline builders. Un-deprecation happens
 * inline (no dialog) from the catalog page.
 */

import { useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Dialog, TextArea } from '@/shared/components/ui/primitives';
import { useApiError } from '@/shared/api';
import { logger } from '@/utils/logger';
import { useUpdateNodeLifecycle } from '@/features/workflow-canvas/api/nodeHooks';
import type { NodeSummary } from '@/features/workflow-canvas/api/nodeTypes';
import {
  localizeSummary,
  useManifestLanguage,
} from '@/features/workflow-canvas/utils/localizedManifestText';

interface DeprecateNodeDialogProps {
  isOpen: boolean;
  onClose: () => void;
  node: NodeSummary;
}

export function DeprecateNodeDialog({ isOpen, onClose, node }: DeprecateNodeDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const { lang, appT } = useManifestLanguage();
  const displayTitle = localizeSummary(node, lang, appT).displayTitle;
  const { handleError } = useApiError({ showToast: true });
  const updateLifecycle = useUpdateNodeLifecycle();
  const [message, setMessage] = useState('');

  const handleConfirm = () => {
    const trimmed = message.trim();
    updateLifecycle.mutate(
      {
        nodeId: node.nodeId,
        data: { deprecated: true, ...(trimmed ? { deprecationMessage: trimmed } : {}) },
      },
      {
        onSuccess: () => {
          logger.info('[DeprecateNodeDialog] Node deprecated', { nodeId: node.nodeId });
          setMessage('');
          onClose();
        },
        onError: handleError,
      }
    );
  };

  const handleClose = () => {
    setMessage('');
    onClose();
  };

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md" aria-label={t('NODES.DEPRECATE_TITLE')}>
      <div className="flex items-center gap-2 mb-4">
        <AlertTriangle className="w-5 h-5 text-status-warning-text" />
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('NODES.DEPRECATE_TITLE')}
        </h2>
      </div>

      <div className="space-y-4">
        <p className="text-[var(--color-text-secondary)]">
          {t('NODES.DEPRECATE_CONFIRM', { title: displayTitle })}
        </p>
        <p className="text-sm font-mono text-[var(--color-text)]">{node.nodeId}</p>

        <TextArea
          label={t('NODES.DEPRECATION_MESSAGE_LABEL')}
          placeholder={t('NODES.DEPRECATION_MESSAGE_PLACEHOLDER')}
          value={message}
          onChange={setMessage}
          rows={3}
        />
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose} isDisabled={updateLifecycle.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleConfirm} isPending={updateLifecycle.isPending}>
          {t('NODES.DEPRECATE_ACTION')}
        </Button>
      </div>
    </Dialog>
  );
}

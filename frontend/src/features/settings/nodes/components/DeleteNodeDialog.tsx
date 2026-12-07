/**
 * DeleteNodeDialog
 *
 * Two-step destructive confirmation for deleting a catalog node.
 *
 * Step 1: confirm deletion — attempts DELETE /nodes/{nodeId} WITHOUT force.
 * If the API answers 409 NODE_010_IN_USE, the dialog switches to step 2 and
 * shows the number of deployed pipelines using the node (parsed from the
 * error `details` usage_count entry). Step 2 requires a second explicit
 * confirmation before retrying with `?force=true` (audit recorded).
 */

import { useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { ApiError, useApiError } from '@/shared/api';
import { logger } from '@/utils/logger';
import { useDeleteNode } from '@/features/workflow-canvas/api/nodeHooks';
import type { NodeSummary } from '@/features/workflow-canvas/api/nodeTypes';
import {
  localizeSummary,
  useManifestLanguage,
} from '@/features/workflow-canvas/utils/localizedManifestText';

const NODE_IN_USE_CODE = 'NODE_010_IN_USE';

interface DeleteNodeDialogProps {
  isOpen: boolean;
  onClose: () => void;
  node: NodeSummary;
}

/**
 * Extract the deployed-pipeline usage count from a NODE_010_IN_USE error.
 * The backend sends `details: [{ field: "usage_count", message: "<N>" }]`.
 */
function parseUsageCount(error: ApiError): number | null {
  const details = error.details as unknown;
  if (!Array.isArray(details)) return null;
  for (const entry of details) {
    if (
      entry &&
      typeof entry === 'object' &&
      (entry as { field?: unknown }).field === 'usage_count'
    ) {
      const parsed = Number.parseInt(String((entry as { message?: unknown }).message), 10);
      return Number.isNaN(parsed) ? null : parsed;
    }
  }
  return null;
}

export function DeleteNodeDialog({ isOpen, onClose, node }: DeleteNodeDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const { lang, appT } = useManifestLanguage();
  const displayTitle = localizeSummary(node, lang, appT).displayTitle;
  const { handleError } = useApiError({ showToast: true });
  const deleteNode = useDeleteNode();
  const [usageCount, setUsageCount] = useState<number | null>(null);

  const isForceStep = usageCount !== null;

  const handleClose = () => {
    setUsageCount(null);
    onClose();
  };

  const handleSuccess = () => {
    logger.info('[DeleteNodeDialog] Node deleted', {
      nodeId: node.nodeId,
      forced: isForceStep,
    });
    toast.success(t('NODES.DELETE_SUCCESS', { title: displayTitle }));
    handleClose();
  };

  const handleConfirm = () => {
    deleteNode.mutate(
      { nodeId: node.nodeId },
      {
        onSuccess: handleSuccess,
        onError: (error) => {
          // The ApiError constructor preserves the raw backend code, so the
          // domain code NODE_010_IN_USE survives on `error.code` even though
          // it is not in the shared API_ERROR_CODES map. Match on the code
          // (primary) or on a parseable usage_count detail (belt and braces).
          if (ApiError.isApiError(error)) {
            const count = parseUsageCount(error);
            if ((error.code as string) === NODE_IN_USE_CODE || count !== null) {
              setUsageCount(count ?? 0);
              return;
            }
          }
          handleError(error);
        },
      }
    );
  };

  const handleForceConfirm = () => {
    deleteNode.mutate(
      { nodeId: node.nodeId, force: true },
      {
        onSuccess: handleSuccess,
        onError: handleError,
      }
    );
  };

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="md" aria-label={t('NODES.DELETE_TITLE')}>
      <div className="flex items-center gap-2 mb-4">
        <AlertTriangle className="w-5 h-5 text-status-error-text" />
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {isForceStep ? t('NODES.FORCE_DELETE_TITLE') : t('NODES.DELETE_TITLE')}
        </h2>
      </div>

      {!isForceStep ? (
        <div className="space-y-3">
          <p className="text-[var(--color-text-secondary)]">
            {t('NODES.DELETE_CONFIRM', { title: displayTitle })}
          </p>
          <p className="text-sm font-mono text-[var(--color-text)]">{node.nodeId}</p>
        </div>
      ) : (
        <div className="space-y-3">
          <p className="text-[var(--color-text)] font-medium">
            {t('NODES.IN_USE_WARNING', { count: usageCount ?? 0 })}
          </p>
          <p className="text-[var(--color-text-secondary)]">{t('NODES.FORCE_DELETE_CONFIRM')}</p>
          <p className="text-sm font-mono text-[var(--color-text)]">{node.nodeId}</p>
        </div>
      )}

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose} isDisabled={deleteNode.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        {!isForceStep ? (
          <Button variant="danger" onPress={handleConfirm} isPending={deleteNode.isPending}>
            {t('NODES.DELETE_ACTION')}
          </Button>
        ) : (
          <Button variant="danger" onPress={handleForceConfirm} isPending={deleteNode.isPending}>
            {t('NODES.FORCE_DELETE_ACTION')}
          </Button>
        )}
      </div>
    </Dialog>
  );
}

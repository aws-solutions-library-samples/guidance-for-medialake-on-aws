/**
 * NodeVersionHistoryDialog — every version of a node with when it was released and
 * what changed. Modeled on the connectors' ConnectorVersionStatus: newest
 * first, one row per version, notes rendered as markdown.
 *
 * The dates come from each version's release.yaml (the day it was released), not
 * from when this environment first seeded it — that is `createdAt`, shown only as a
 * secondary hint when it differs.
 */
import { History } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Chip, Dialog, Spinner } from '@/shared/components/ui/primitives';
import { useNodeVersions } from '@/features/workflow-canvas/api/nodeHooks';
import type { NodeSummary } from '@/features/workflow-canvas/api/nodeTypes';
import { VersionHistoryList } from '@/features/workflow-canvas/components/VersionHistoryList';

interface NodeVersionHistoryDialogProps {
  node: NodeSummary;
  isOpen: boolean;
  onClose: () => void;
}

export function NodeVersionHistoryDialog({ node, isOpen, onClose }: NodeVersionHistoryDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data: versions, isLoading, isError } = useNodeVersions(isOpen ? node.nodeId : '');

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      aria-label={t('NODES.VERSION_HISTORY_TITLE')}
    >
      <div className="mb-4 flex items-center gap-2">
        <History className="h-5 w-5 text-[var(--color-text-secondary)]" />
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('NODES.VERSION_HISTORY_TITLE')}
        </h2>
        <span className="ml-2 font-mono text-sm text-[var(--color-text-secondary)]">
          {node.nodeId}
        </span>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-8">
          <Spinner />
        </div>
      ) : isError ? (
        <p role="alert" className="text-sm text-[var(--color-danger)]">
          {t('NODES.VERSION_HISTORY_ERROR')}
        </p>
      ) : !versions || versions.length === 0 ? (
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('NODES.VERSION_HISTORY_EMPTY')}
        </p>
      ) : (
        <VersionHistoryList
          versions={versions}
          className="max-h-[60vh] space-y-4 overflow-y-auto pr-1"
          badges={(version) =>
            version === node.latestVersion ? (
              <Chip variant="primary" size="sm">
                {t('NODES.VERSION_HISTORY_LATEST')}
              </Chip>
            ) : null
          }
        />
      )}

      <div className="flex justify-end pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CLOSE')}
        </Button>
      </div>
    </Dialog>
  );
}

import { memo } from 'react';
import { Dialog, Button, Spinner } from '@/shared/components/ui/primitives';
import { History, RotateCcw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { formatDateTime } from '@/shared/utils';
import { VersionBadge } from './VersionBadge';
import { DeploymentStatusBadge } from './DeploymentStatusBadge';
import { useWorkflowMetadata } from '../store';
import { usePipelineVersions } from '@/features/pipelines/api/versions';

interface VersionHistoryModalProps {
  isOpen: boolean;
  onClose: () => void;
  /** Existing pipeline id; when set, real version snapshots are fetched. */
  pipelineId?: string;
  /** Restore an earlier version (confirmed by the caller). Absent: no Restore buttons. */
  onRestore?: (version: number) => void;
  /** A restore is in flight; the buttons wait. */
  isRestoring?: boolean;
}

/** Unified row shape rendered by the modal — from the backend or the store. */
interface VersionRow {
  version: number;
  label: string;
  createdAt: Date | string | null;
  isCurrent: boolean;
}

export const VersionHistoryModal = memo(
  ({ isOpen, onClose, pipelineId, onRestore, isRestoring }: VersionHistoryModalProps) => {
    const metadata = useWorkflowMetadata();
    const { versionHistory, currentVersion } = metadata;
    const { t } = useI18n(['workflows', 'common']);

    // For a saved pipeline, the source of truth is the backend's version
    // snapshots (one per deploy). A new/unsaved pipeline has no id yet, so fall
    // back to the client store's in-memory version. Only fetch while open.
    const { data: versionsData, isLoading } = usePipelineVersions(isOpen ? pipelineId : undefined);

    const rows: VersionRow[] = versionsData
      ? versionsData.versions
          .map((v) => ({
            version: v.version,
            label: `V${v.version}`,
            createdAt: v.createdAt,
            isCurrent: v.version === versionsData.currentVersion,
          }))
          .sort((a, b) => b.version - a.version)
      : [...versionHistory]
          .sort((a, b) => b.version - a.version)
          .map((v) => ({
            version: v.version,
            label: v.versionLabel,
            createdAt: v.createdAt,
            isCurrent: v.version === currentVersion.version,
          }));

    // A deployed pipeline shows its status on the deployed version's row; a draft or an
    // in-flight deploy (no deployed version yet) shows it on the current row.
    const deployedVersion = currentVersion.deployedVersion;
    const shownStatusVersion =
      typeof deployedVersion === 'number'
        ? deployedVersion
        : rows.find((r) => r.isCurrent)?.version;

    return (
      <Dialog isOpen={isOpen} onClose={onClose} size="lg" className="overflow-y-auto max-h-[85vh]">
        <div className="flex items-center gap-2 mb-4">
          <History className="w-5 h-5" />
          <h2 className="text-lg font-semibold text-text">{t('WORKFLOW.VERSION_HISTORY')}</h2>
        </div>

        {isLoading ? (
          <div className="flex justify-center py-8">
            <Spinner size="md" />
          </div>
        ) : (
          <div className="space-y-2 mb-6">
            {rows.map((version) => (
              <div
                key={version.version}
                className={`
                  flex items-center justify-between gap-4 p-3 rounded-lg
                  ${
                    version.isCurrent
                      ? 'bg-primary/10 border border-primary/30'
                      : 'bg-surface border border-border'
                  }
                `}
              >
                <div className="flex min-w-0 items-center gap-3">
                  <VersionBadge version={version.label} />
                  {/* Date first, "Current Version" under it, so neither runs into the
                      status badge on the right. */}
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-text">
                      {version.createdAt ? formatDate(version.createdAt) : ''}
                    </p>
                    {version.isCurrent && (
                      <p className="text-xs text-primary">{t('VERSIONS.CURRENT')}</p>
                    )}
                  </div>
                </div>
                {/* The status belongs to the version that is deployed, not the newest
                    saved one: after a save, V2 is current but V1 is still what runs. */}
                {version.version === shownStatusVersion && (
                  <span className="shrink-0">
                    <DeploymentStatusBadge status={currentVersion.deploymentStatus} />
                  </span>
                )}
                {!version.isCurrent && onRestore && versionsData && (
                  <Button
                    variant="ghost"
                    size="sm"
                    className="shrink-0"
                    aria-label={t('VERSIONS.RESTORE_LABEL', { version: version.version })}
                    isDisabled={isRestoring}
                    onPress={() => onRestore(version.version)}
                  >
                    <RotateCcw className="mr-1.5 h-3.5 w-3.5" aria-hidden="true" />
                    {t('VERSIONS.RESTORE_BUTTON')}
                  </Button>
                )}
              </div>
            ))}
          </div>
        )}

        <div className="flex justify-end">
          <Button variant="ghost" onPress={onClose}>
            {t('ACTIONS.CLOSE')}
          </Button>
        </div>
      </Dialog>
    );
  }
);

VersionHistoryModal.displayName = 'VersionHistoryModal';

function formatDate(date: Date | string): string {
  return formatDateTime(date, {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export default VersionHistoryModal;

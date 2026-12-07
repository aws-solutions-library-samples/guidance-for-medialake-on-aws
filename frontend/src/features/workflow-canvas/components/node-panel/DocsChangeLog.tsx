/**
 * DocsChangeLog — every version of the node, newest first. The version this step
 * uses is marked, and newer versions sit under "Update available".
 *
 * Read-only in this slice: "Update to x", which stages the version on every step of the
 * type, arrives with the update flow (P1.6).
 */

import { Button, Chip, Spinner } from '@/shared/components/ui/primitives';
import { compareSemver } from './panelText';
import { useI18n } from '@/i18n';
import { useNodeVersions } from '../../api/nodeHooks';
import { VersionHistoryList } from '../VersionHistoryList';

export interface DocsChangeLogProps {
  nodeId: string;
  /** The version the step uses (the draft's). */
  currentVersion: string;
  /** Stage a newer version for every step of the type; absent hides "Update to x". */
  onUpdate?: (version: string) => void;
  /** A version staged in the draft and not yet saved. */
  stagedVersion?: string;
  isBusy?: boolean;
}

export function DocsChangeLog({
  nodeId,
  currentVersion,
  onUpdate,
  stagedVersion,
  isBusy,
}: DocsChangeLogProps) {
  const { t } = useI18n('workflows');
  const { data, isLoading, isError, refetch } = useNodeVersions(nodeId);

  if (isLoading) {
    return (
      <div className="flex justify-center py-6">
        <Spinner />
      </div>
    );
  }
  if (isError) {
    return (
      <div role="alert" className="flex items-center gap-2 text-sm text-danger">
        {t('NODE_PANEL.CHANGELOG.LOAD_ERROR')}
        <Button variant="ghost" size="sm" onPress={() => void refetch()}>
          {t('NODE_PANEL.RETRY')}
        </Button>
      </div>
    );
  }
  const versions = [...(data ?? [])].sort((a, b) => compareSemver(b.version, a.version));
  if (versions.length === 0) {
    return (
      <p className="text-sm text-[var(--color-text-secondary)]">
        {t('NODE_PANEL.CHANGELOG.EMPTY')}
      </p>
    );
  }
  const newer = versions.filter((v) => compareSemver(v.version, currentVersion) > 0);
  const rest = versions.filter((v) => compareSemver(v.version, currentVersion) <= 0);
  const badges = (version: string) =>
    version === currentVersion ? (
      <Chip variant="primary" size="sm">
        {t('NODE_PANEL.CHANGELOG.CURRENT')}
      </Chip>
    ) : null;
  return (
    <div className="flex flex-col gap-4">
      {newer.length > 0 && (
        <section aria-labelledby="changelog-update">
          <h3 id="changelog-update" className="mb-2 text-sm font-semibold text-[var(--color-text)]">
            {t('NODE_PANEL.CHANGELOG.UPDATE_AVAILABLE')}
          </h3>
          {stagedVersion && (
            <p className="mb-2 text-sm text-[var(--color-text)]">
              {t('NODE_PANEL.CHANGELOG.STAGED', { version: stagedVersion })}
            </p>
          )}
          <VersionHistoryList
            versions={newer}
            badges={badges}
            action={
              onUpdate
                ? (version) => (
                    <Button
                      variant="outline"
                      size="sm"
                      isDisabled={isBusy}
                      onPress={() => onUpdate(version)}
                    >
                      {t('NODE_PANEL.CHANGELOG.UPDATE_TO', { version })}
                    </Button>
                  )
                : undefined
            }
          />
        </section>
      )}
      <VersionHistoryList versions={rest} badges={badges} />
    </div>
  );
}

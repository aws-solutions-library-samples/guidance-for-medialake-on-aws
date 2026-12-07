/**
 * UploadAccessControl — who may upload to one target (connector or alias).
 *
 * Open (the default): anyone whose role, teams or grants include
 * `uploads:create`. Restricted: only the users and teams granted on the target.
 * Closed: nobody, platform operators included. Shown only to holders of
 * `uploads.aliases:manage` (CASL `manage UploadTarget`).
 */

import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { toast } from '@/shared/toast';
import { Skeleton } from '@/shared/components/ui/primitives';
import {
  useConnectorAliases,
  useSetUploadAccess,
  useUploadAccess,
} from '../hooks/useUploadTargets';
import { UPLOAD_ACCESS_MODES, type UploadAccessMode, type UploadTarget } from '../config/types';

export interface UploadAccessControlProps {
  target: Pick<UploadTarget, 'type' | 'id'>;
}

export function UploadAccessControl({ target }: UploadAccessControlProps) {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const canManage = can('manage', 'UploadTarget');
  const access = useUploadAccess(target, canManage);
  const setAccess = useSetUploadAccess(target);

  if (!canManage) return null;
  if (access.isLoading) return <Skeleton className="h-9 w-48 rounded-lg" />;

  const mode = access.data?.mode ?? 'open';
  const granted = (access.data?.users.length ?? 0) + (access.data?.teams.length ?? 0);

  return (
    <div className="space-y-1">
      <select
        value={mode}
        onChange={(e) =>
          setAccess.mutate(e.target.value as UploadAccessMode, {
            onSuccess: () => toast.success(t('UPLOAD_ACCESS.SAVED')),
            onError: () => toast.error(t('UPLOAD_ACCESS.SAVE_FAILED')),
          })
        }
        disabled={setAccess.isPending}
        aria-label={t('UPLOAD_ACCESS.LABEL')}
        className="px-3 py-2 rounded-lg text-sm text-text bg-surface/50 border border-border"
      >
        {UPLOAD_ACCESS_MODES.map((m) => (
          <option key={m} value={m}>
            {t(`UPLOAD_ACCESS.MODE.${m.toUpperCase()}`)}
          </option>
        ))}
      </select>
      <p className="text-xs text-text-secondary">
        {t(`UPLOAD_ACCESS.HELP.${mode.toUpperCase()}`, { count: granted })}
      </p>
    </div>
  );
}

/**
 * The upload access of a connector's aliases, one control each. An alias is its
 * own target: closing the connector does not close an alias into it.
 */
export function ConnectorAliasesAccess({ connectorId }: { connectorId: string }) {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const canManage = can('manage', 'UploadTarget');
  const aliases = useConnectorAliases(connectorId, canManage);

  if (!canManage || !aliases.data?.length) return null;
  return (
    <div className="space-y-3">
      <h4 className="text-xs text-text-secondary">{t('UPLOAD_ACCESS.ALIASES')}</h4>
      {aliases.data.map((alias) => (
        <div key={alias.aliasId} className="flex flex-wrap items-start justify-between gap-2">
          <span className="text-sm text-text">{alias.displayName || alias.destinationPrefix}</span>
          <UploadAccessControl target={{ type: 'alias', id: alias.aliasId }} />
        </div>
      ))}
    </div>
  );
}

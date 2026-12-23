/**
 * ApiKeysPanel
 *
 * Settings → API keys: a list of the tenant's API keys (name, prefix, status
 * badge, expiry, allowed-action count) with a Create button and a per-row
 * overflow menu (Rotate / Revoke). Create and Rotate surface a one-time
 * plaintext secret; Revoke asks for confirmation first.
 *
 * Action affordances are gated by the authorization mirror (PermissionGate):
 * create/rotate/revoke require manage/create on the ApiKey subject. The gate is
 * affordance-only — the server remains authoritative.
 */

import { useState } from 'react';
import { KeyRound, MoreVertical, Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { PermissionGate } from '@/authorization';
import { Button, Badge, Menu, MenuItem, Skeleton, Dialog, toast } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { formatDate } from '@/features/asset-detail/utils/metadata-formatters';
import { useApiKeysAvailability } from '@/features/tenants/hooks/useApiKeysEnabled';
import { useApiKeys, useRevokeApiKey, type ApiKey, type ApiKeyStatus } from '../api/apiKeyHooks';
import { CreateApiKeyDialog } from './CreateApiKeyDialog';
import { RotateApiKeyDialog } from './RotateApiKeyDialog';

type BadgeVariant = 'default' | 'primary' | 'success' | 'warning' | 'danger';

const STATUS_META: Record<ApiKeyStatus, { variant: BadgeVariant; key: string }> = {
  active: { variant: 'success', key: 'ACTIVE' },
  expired: { variant: 'warning', key: 'EXPIRED' },
  revoked: { variant: 'danger', key: 'REVOKED' },
};

/** An active key while the tenant has API keys off: the server refuses it. */
const TURNED_OFF_META = { variant: 'default', key: 'TURNED_OFF' } as const;

export function ApiKeysPanel() {
  const { t } = useI18n(['settings', 'common']);
  const { data: apiKeys, isLoading } = useApiKeys();
  const revokeApiKey = useRevokeApiKey();
  // Create and Rotate wait for the answer, so they are never shown and then removed.
  // A failed read counts as "on": the panel shows as usual and the server decides.
  const availability = useApiKeysAvailability();
  const canMintKeys = availability === 'on';
  const apiKeysOff = availability === 'off';

  const [createOpen, setCreateOpen] = useState(false);
  const [rotateTarget, setRotateTarget] = useState<ApiKey | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<ApiKey | null>(null);

  const handleRevoke = async () => {
    if (!revokeTarget) return;
    try {
      await revokeApiKey.mutateAsync(revokeTarget.keyId);
      toast.success(t('API_KEYS.REVOKE.SUCCESS', { name: revokeTarget.name }));
    } catch (err) {
      logger.error('[ApiKeysPanel] Revoke failed', { error: err });
      toast.error(err instanceof Error ? err.message : t('API_KEYS.REVOKE.ERROR'));
    } finally {
      setRevokeTarget(null);
    }
  };

  const formatExpiry = (expiresAt: string | null): string => {
    if (!expiresAt) return t('API_KEYS.NO_EXPIRY');
    try {
      return formatDate(expiresAt);
    } catch {
      return expiresAt;
    }
  };

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className={`${surfaceClasses('card')} p-4`} data-onboarding="api-keys-header">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-2">
            <KeyRound className="h-5 w-5 text-primary" aria-hidden="true" />
            <div>
              <h3 className="text-base font-semibold text-text">{t('API_KEYS.TITLE')}</h3>
              <p className="text-sm text-text-secondary">{t('API_KEYS.DESC')}</p>
            </div>
          </div>
          {canMintKeys && (
            <PermissionGate action="create" subject="ApiKey">
              <Button variant="primary" onPress={() => setCreateOpen(true)}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                <span className="ml-1">{t('API_KEYS.CREATE.BUTTON')}</span>
              </Button>
            </PermissionGate>
          )}
        </div>
        {apiKeysOff && (
          <p
            role="status"
            className="mt-3 rounded-md bg-status-warning-bg px-3 py-2 text-sm text-status-warning-text"
          >
            {t('API_KEYS.DISABLED')}
          </p>
        )}
      </div>

      {/* List */}
      <div className={`${surfaceClasses('card')} p-4`}>
        {isLoading ? (
          <div className="space-y-2">
            <Skeleton className="h-12 w-full rounded-lg" />
            <Skeleton className="h-12 w-full rounded-lg" />
          </div>
        ) : !apiKeys || apiKeys.length === 0 ? (
          <p className="text-sm text-text-secondary">{t('API_KEYS.EMPTY')}</p>
        ) : (
          <ul className="divide-y divide-border">
            {apiKeys.map((key) => {
              const stored = STATUS_META[key.status] ?? STATUS_META.active;
              // Expired and revoked keep their own status: they say more than "off".
              const meta = apiKeysOff && stored === STATUS_META.active ? TURNED_OFF_META : stored;
              return (
                <li key={key.keyId} className="flex items-center gap-3 py-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium text-text">{key.name}</span>
                      <Badge variant={meta.variant}>{t(`API_KEYS.STATUS.${meta.key}`)}</Badge>
                    </div>
                    <div className="mt-0.5 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-text-secondary">
                      <code className="font-mono">{key.keyPrefix}</code>
                      <span>{t('API_KEYS.EXPIRES', { date: formatExpiry(key.expiresAt) })}</span>
                      <span>
                        {t('API_KEYS.ACTIONS_COUNT', { count: key.allowedActions.length })}
                      </span>
                    </div>
                  </div>
                  <PermissionGate action="manage" subject="ApiKey">
                    <Menu
                      aria-label={t('API_KEYS.ROW_ACTIONS')}
                      onAction={(action) => {
                        if (action === 'rotate') setRotateTarget(key);
                        else if (action === 'revoke') setRevokeTarget(key);
                      }}
                      menuChildren={[
                        // Rotate mints a new key, so it goes while API keys are off.
                        ...(canMintKeys
                          ? [
                              <MenuItem key="rotate" id="rotate">
                                {t('API_KEYS.ROTATE.MENU')}
                              </MenuItem>,
                            ]
                          : []),
                        <MenuItem key="revoke" id="revoke" variant="danger">
                          {t('API_KEYS.REVOKE.MENU')}
                        </MenuItem>,
                      ]}
                    >
                      <Button variant="ghost" size="icon" aria-label={t('API_KEYS.ROW_ACTIONS')}>
                        <MoreVertical className="h-4 w-4" aria-hidden="true" />
                      </Button>
                    </Menu>
                  </PermissionGate>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {/* Dialogs */}
      <CreateApiKeyDialog isOpen={createOpen} onClose={() => setCreateOpen(false)} />
      <RotateApiKeyDialog
        isOpen={rotateTarget !== null}
        onClose={() => setRotateTarget(null)}
        apiKey={rotateTarget}
      />

      {/* Revoke confirmation */}
      <Dialog
        isOpen={revokeTarget !== null}
        onClose={() => setRevokeTarget(null)}
        size="sm"
        aria-label={t('API_KEYS.REVOKE.TITLE')}
      >
        <h2 className="text-lg font-semibold text-text">{t('API_KEYS.REVOKE.TITLE')}</h2>
        <p className="mt-2 text-sm text-text-secondary">
          {t('API_KEYS.REVOKE.CONFIRM', { name: revokeTarget?.name ?? '' })}
        </p>
        <div className="flex justify-end gap-2 pt-6">
          <Button variant="ghost" onPress={() => setRevokeTarget(null)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button variant="danger" onPress={handleRevoke} isDisabled={revokeApiKey.isPending}>
            {revokeApiKey.isPending ? t('API_KEYS.REVOKE.SUBMITTING') : t('API_KEYS.REVOKE.SUBMIT')}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

/**
 * TenantResolutionGate
 *
 * Resolves the authenticated user's tenant before rendering app chrome.
 */

import { AppLayout } from '@/shared/components/layout/AppLayout';
import { useI18n } from '@/i18n';
import { Button, Spinner } from '@/config/design-system';
import { useTenantResolution } from '../hooks/useTenantResolution';
import { NoTenantLobby } from './NoTenantLobby';
import { TenantPicker } from './TenantPicker';

export function TenantResolutionGate() {
  const { t } = useI18n('settings');
  const resolution = useTenantResolution();

  switch (resolution.status) {
    case 'lobby':
      return <NoTenantLobby />;
    case 'picker':
      return <TenantPicker />;
    case 'error':
      return (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-overlay-backdrop p-6"
          role="alert"
        >
          <div className="max-w-md space-y-4 text-center">
            <h1 className="text-xl font-semibold text-text">
              {t('TENANTS.RESOLUTION_ERROR_TITLE')}
            </h1>
            <p className="text-sm text-text-secondary">
              {t(
                resolution.source === 'memberships'
                  ? 'TENANTS.MEMBERSHIP_LOAD_ERROR'
                  : 'TENANTS.AUTO_BIND_ERROR'
              )}
            </p>
            <Button variant="primary" onPress={resolution.retry}>
              {t('TENANTS.RETRY')}
            </Button>
          </div>
        </div>
      );
    case 'auto-binding':
    case 'loading':
      return (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-overlay-backdrop"
          role="status"
          aria-live="polite"
        >
          <span className="flex items-center gap-2 text-text-secondary">
            <Spinner size="md" aria-hidden="true" />
            {t('TENANTS.RESOLVING')}
          </span>
        </div>
      );
    case 'resolved':
    default:
      return <AppLayout />;
  }
}

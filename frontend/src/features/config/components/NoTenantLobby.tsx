/**
 * NoTenantLobby
 *
 * A calm, full-viewport dead-end shown when a signed-in user has NO tenant
 * membership. It is NOT an error or loading screen: it explains the state and
 * offers recoveries (ask an admin / switch account / sign out). Renders over
 * `bg-overlay-backdrop` with no app chrome, and moves focus to the heading on
 * mount for screen-reader users.
 */

import { useEffect, useRef } from 'react';
import { Building2, LogOut } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Surface } from '@/config/design-system';
import { useAuth } from '@/features/auth';

export function NoTenantLobby() {
  const { t } = useI18n(['settings', 'auth']);
  const { signOut } = useAuth();
  const headingRef = useRef<HTMLHeadingElement>(null);

  // Move focus to the heading on mount (orient the screen reader).
  useEffect(() => {
    headingRef.current?.focus();
  }, []);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-6 bg-overlay-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="no-tenant-lobby-heading"
    >
      <Surface className="max-w-md w-full p-8 text-center space-y-5">
        <div className="flex justify-center">
          <span className="inline-flex items-center justify-center w-14 h-14 rounded-full bg-primary/10">
            <Building2 className="w-7 h-7 text-primary" aria-hidden="true" />
          </span>
        </div>

        <h1
          id="no-tenant-lobby-heading"
          ref={headingRef}
          tabIndex={-1}
          className="text-xl font-semibold text-text outline-none"
        >
          {t('TENANTS.LOBBY_TITLE')}
        </h1>

        <p className="text-sm text-text-secondary">{t('TENANTS.LOBBY_BODY')}</p>

        <div className="flex flex-col gap-2 pt-2">
          <p className="text-xs text-text-secondary">{t('TENANTS.LOBBY_ASK_ADMIN')}</p>
          <Button variant="secondary" onPress={() => signOut()}>
            <LogOut className="w-4 h-4" aria-hidden="true" />
            {t('TENANTS.LOBBY_SWITCH_ACCOUNT')}
          </Button>
        </div>
      </Surface>
    </div>
  );
}

/**
 * RequirePermission Component
 *
 * Route protection component that requires specific permissions.
 */

import { useAbility } from '@casl/react';
import { useNavigate } from '@tanstack/react-router';
import { useEffect } from 'react';
import { AbilityContext } from '../ability';
import { useAuthorizationI18n } from '../hooks/useAuthorizationI18n';
import type { AppAbility, RequirePermissionProps } from '../types';

/**
 * Default access denied component shown when permission is denied.
 */
function DefaultAccessDenied({ action, subject }: { action: string; subject: string }) {
  const { getAccessDeniedMessage, translateError } = useAuthorizationI18n();

  return (
    <div className="flex min-h-[400px] flex-col items-center justify-center p-8">
      <div className="rounded-xl border border-border bg-surface/50 p-8 text-center surface-backdrop surface-noise">
        <div className="mb-4 text-6xl">🔒</div>
        <h2 className="mb-2 text-xl font-semibold text-text">{translateError('NOT_AUTHORIZED')}</h2>
        <p className="text-text-secondary">
          {getAccessDeniedMessage(action as never, subject as never)}
        </p>
      </div>
    </div>
  );
}

/**
 * Component that requires specific permissions to render children.
 * Redirects or shows access denied UI when permission is denied.
 *
 * @param props - Component props including action, subject, and denial handling
 *
 * @example
 * // With redirect
 * <RequirePermission action="manage" subject="User" redirectTo="/dashboard">
 *   <AdminPanel />
 * </RequirePermission>
 *
 * @example
 * // With custom access denied
 * <RequirePermission
 *   action="update"
 *   subject="Asset"
 *   accessDenied={<CustomDeniedPage />}
 * >
 *   <AssetEditor />
 * </RequirePermission>
 */
export function RequirePermission({
  action,
  subject,
  instance,
  redirectTo,
  accessDenied,
  children,
}: RequirePermissionProps) {
  const ability = useAbility(AbilityContext) as AppAbility;
  const navigate = useNavigate();

  // Determine if permission is allowed
  const allowed = instance
    ? ability.can(action, instance as unknown as typeof subject)
    : ability.can(action, subject);

  // Handle redirect when permission denied
  useEffect(() => {
    if (!allowed && redirectTo) {
      navigate({ to: redirectTo });
    }
  }, [allowed, redirectTo, navigate]);

  // Permission granted
  if (allowed) {
    return <>{children}</>;
  }

  // Redirect is being handled
  if (redirectTo) {
    return null;
  }

  // Show custom access denied component
  if (accessDenied) {
    return <>{accessDenied}</>;
  }

  // Show default access denied
  return <DefaultAccessDenied action={action} subject={subject} />;
}

/**
 * Utility Authorization Components
 *
 * Additional components for common permission patterns.
 */

import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import type { AppAbility, MultiPermissionGateProps, OwnerOnlyProps } from '../types';

/**
 * Component that checks multiple permissions with all or any mode.
 *
 * @example
 * <MultiPermissionGate
 *   permissions={[
 *     { action: 'read', subject: 'Asset' },
 *     { action: 'read', subject: 'Collection' },
 *   ]}
 *   mode="all"
 * >
 *   <Dashboard />
 * </MultiPermissionGate>
 */
export function MultiPermissionGate({
  permissions,
  mode,
  fallback = null,
  children,
}: MultiPermissionGateProps) {
  const ability = useAbility(AbilityContext) as AppAbility;

  const checkPermission = (perm: (typeof permissions)[0]): boolean => {
    if (perm.instance) {
      return ability.can(perm.action, perm.instance as unknown as typeof perm.subject);
    }
    return ability.can(perm.action, perm.subject);
  };

  const allowed =
    mode === 'all' ? permissions.every(checkPermission) : permissions.some(checkPermission);

  if (allowed) {
    return <>{children}</>;
  }

  return <>{fallback}</>;
}

/**
 * Component that shows content only to the resource owner.
 *
 * @example
 * <OwnerOnly resource={asset} userId={currentUser.userId}>
 *   <OwnerBadge />
 * </OwnerOnly>
 */
export function OwnerOnly({ resource, userId, fallback = null, children }: OwnerOnlyProps) {
  const isOwner = resource.ownerId === userId;

  if (isOwner) {
    return <>{children}</>;
  }

  return <>{fallback}</>;
}

/**
 * Higher-order component that wraps a component with permission requirements.
 *
 * @param WrappedComponent - Component to wrap
 * @param action - Required action
 * @param subject - Required subject
 * @param fallback - Optional fallback component
 *
 * @example
 * const ProtectedEditor = withRequirePermission(
 *   AssetEditor,
 *   'update',
 *   'Asset',
 *   <AccessDenied />
 * );
 */
export function withRequirePermission<P extends object>(
  WrappedComponent: React.ComponentType<P>,
  action: string,
  subject: string,
  fallback: React.ReactNode = null
) {
  return function WithPermissionComponent(props: P) {
    const ability = useAbility(AbilityContext) as AppAbility;
    const allowed = ability.can(action as never, subject as never);

    if (allowed) {
      return <WrappedComponent {...props} />;
    }

    return <>{fallback}</>;
  };
}

/**
 * PermissionGate Component
 *
 * Declarative component for showing/hiding content based on permissions.
 */

import { useAbility } from '@casl/react';
import { AbilityContext } from '../ability';
import type { AppAbility, PermissionGateProps } from '../types';

/**
 * Component that conditionally renders children based on permission checks.
 *
 * @param props - Gate props including action, subject, and render options
 *
 * @example
 * // Basic usage
 * <PermissionGate action="update" subject="Asset">
 *   <EditButton />
 * </PermissionGate>
 *
 * @example
 * // With instance check
 * <PermissionGate action="delete" subject="Asset" instance={asset}>
 *   <DeleteButton />
 * </PermissionGate>
 *
 * @example
 * // With passThrough for conditional styling
 * <PermissionGate action="update" subject="Asset" passThrough>
 *   {(allowed) => <Button disabled={!allowed}>Edit</Button>}
 * </PermissionGate>
 *
 * @example
 * // Inverse check (show when cannot)
 * <PermissionGate action="manage" subject="Asset" not>
 *   <ReadOnlyBadge />
 * </PermissionGate>
 */
export function PermissionGate({
  action,
  subject,
  instance,
  field,
  not = false,
  passThrough = false,
  fallback = null,
  showFallback = false,
  children,
}: PermissionGateProps) {
  const ability = useAbility(AbilityContext) as AppAbility;

  // Determine if permission is allowed
  let allowed: boolean;

  if (instance) {
    // Instance-based check (ABAC)
    allowed = field
      ? ability.can(action, instance as unknown as typeof subject, field)
      : ability.can(action, instance as unknown as typeof subject);
  } else {
    // Type-based check
    allowed = field ? ability.can(action, subject, field) : ability.can(action, subject);
  }

  // Apply inverse logic if not prop is set
  if (not) {
    allowed = !allowed;
  }

  // PassThrough mode: always render with allowed boolean
  if (passThrough) {
    if (typeof children === 'function') {
      return <>{children(allowed)}</>;
    }
    // If children is not a function in passThrough mode, just render it
    return <>{children}</>;
  }

  // Standard mode: show/hide based on permission
  if (allowed) {
    return <>{typeof children === 'function' ? children(true) : children}</>;
  }

  // Permission denied
  if (showFallback && fallback) {
    return <>{fallback}</>;
  }

  return null;
}

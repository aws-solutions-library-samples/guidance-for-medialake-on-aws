/**
 * A person's display name from their user id, for history surfaces (Activity, Trash).
 *
 * Reads the tenant directory once (only for a caller who may list users). Returns
 * `undefined` while unknown (no directory access, or still loading) and `''` for an id
 * the loaded directory does not have: a removed account, shown as "Former user".
 */

import { useMemo } from 'react';
import { usePermission } from '@/authorization';
import { useAllTenantUsers } from '@/features/users/api/usersHooks';

export function usePersonName(options?: {
  /** `false` skips the directory read; every id then resolves to `undefined`. */
  enabled?: boolean;
}): (id: string) => string | undefined {
  const { can } = usePermission();
  const users = useAllTenantUsers({ enabled: (options?.enabled ?? true) && can('list', 'User') });
  const items = users.data?.data.items;
  return useMemo(() => {
    const byId = new Map<string, string>();
    for (const user of items ?? []) {
      const name = [user.givenName, user.familyName].filter(Boolean).join(' ') || user.email;
      byId.set(user.userId, name);
    }
    return (id: string) => byId.get(id) ?? (items ? '' : undefined);
  }, [items]);
}

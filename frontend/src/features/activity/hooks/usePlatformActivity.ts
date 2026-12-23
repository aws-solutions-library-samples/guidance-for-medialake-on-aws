/**
 * Holders of `platform.activity` may toggle the cross-tenant activity view.
 *
 * The server is the real authority (the API rejects a platform-scope query
 * without the grant); this hook only decides whether to show the affordance.
 * Goes through CASL so wildcard grants (`platform.*:*`, `platform.activity:*`)
 * resolve the same way they do everywhere else in the app.
 */

import { usePermission } from '@/authorization';

export function usePlatformActivity(): boolean {
  const { can } = usePermission();
  return can('list', 'PlatformActivity');
}

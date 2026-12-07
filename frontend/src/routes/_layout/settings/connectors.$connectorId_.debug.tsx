/**
 * Legacy Connector Debug Console route — redirect.
 *
 * The Debug Console is now a first-class tab on the connector detail page
 * (Operations Hub). This route survives only to keep old bookmarks and deep
 * links working — including the ?storageUri= auto-trace contract used by the
 * Explorer's failed-registration link — forwarding both onto ?tab=debug.
 *
 * Route: /settings/connectors/$connectorId/debug → /settings/connectors/$connectorId?tab=debug
 */
import { createFileRoute, redirect } from '@tanstack/react-router';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- Route tree regeneration will resolve this type
export const Route = createFileRoute('/_layout/settings/connectors/$connectorId_/debug' as any)({
  validateSearch: (search: Record<string, unknown>): { storageUri?: string } => ({
    storageUri: typeof search.storageUri === 'string' ? search.storageUri : undefined,
  }),
  beforeLoad: ({ params, search }) => {
    throw redirect({
      to: '/settings/connectors/$connectorId',
      params: { connectorId: (params as { connectorId: string }).connectorId },
      search: {
        tab: 'debug',
        storageUri: (search as { storageUri?: string }).storageUri,
      },
      // eslint-disable-next-line @typescript-eslint/no-explicit-any -- Route tree regeneration will resolve this type
    } as any);
  },
  component: () => null,
});

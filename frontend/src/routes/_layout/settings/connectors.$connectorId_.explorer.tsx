/**
 * Legacy Connector S3 Explorer route — redirect.
 *
 * The Explorer is now a first-class tab on the connector detail page
 * (Operations Hub). This route survives only to keep old bookmarks and
 * deep links working: it forwards to the detail page's ?tab=explorer.
 *
 * Route: /settings/connectors/$connectorId/explorer → /settings/connectors/$connectorId?tab=explorer
 */
import { createFileRoute, redirect } from '@tanstack/react-router';

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- Route tree regeneration will resolve this type
export const Route = createFileRoute('/_layout/settings/connectors/$connectorId_/explorer' as any)({
  beforeLoad: ({ params }) => {
    throw redirect({
      to: '/settings/connectors/$connectorId',
      params: { connectorId: (params as { connectorId: string }).connectorId },
      search: { tab: 'explorer' },
      // eslint-disable-next-line @typescript-eslint/no-explicit-any -- Route tree regeneration will resolve this type
    } as any);
  },
  component: () => null,
});

/**
 * Storage Connectors Layout Route
 *
 * Parent route for /settings/connectors/* — renders child routes via Outlet.
 * The list page is at connectors.index.tsx, detail at connectors.$connectorId.tsx.
 *
 * Route: /settings/connectors
 */

import { createFileRoute, Outlet } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import {
  ConnectorLiveContext,
  useConnectorQueueLive,
} from '@/features/connectors/hooks/useConnectorQueueLive';

export const Route = createFileRoute('/_layout/settings/connectors')({
  component: ConnectorsLayout,
});

function ConnectorsLayout() {
  // Gate on the CONNECTORS resource — `connectors:list` is what the backend
  // requires for the fleet list (the entry surface of this subtree). Subject
  // `Integration` was wrong: integrations are a DISTINCT resource enforced at
  // /integrations/* (see custom_authorizer permissions.py) — gating on it
  // denied every user who legitimately held connectors:list/read.
  return (
    <RequirePermission action="list" subject="Connector">
      <ConnectorsLiveShell />
    </RequirePermission>
  );
}

function ConnectorsLiveShell() {
  // Live queue/DLQ gauges for the WHOLE subtree: subscribing here (not on the
  // list page) keeps the detail page live too — previously navigating
  // list → detail unmounted the only subscriber and the detail page fell back
  // to 30s polls. Children read the connection state from context to show the
  // "live paused" affordance.
  const live = useConnectorQueueLive();
  return (
    <ConnectorLiveContext.Provider value={live}>
      <Outlet />
    </ConnectorLiveContext.Provider>
  );
}

import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { IntegrationsPage } from '@/features/integrations/components/IntegrationsPage';

/**
 * Integrations — canonical home of the integrations manager
 * (Workflows › Library › Integrations).
 *
 * One noun: an *integration* is the typed connection record; the credential is the
 * auth configuration inside it (auth method + secret reference). The service was
 * briefly surfaced as "Credentials", which left users and code speaking different
 * languages; `/workflows/credentials` and `/settings/integrations` are gone.
 */
export const Route = createFileRoute('/_layout/workflows/integrations')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="read" subject="Integration">
      <IntegrationsPage />
    </RequirePermission>
  );
}

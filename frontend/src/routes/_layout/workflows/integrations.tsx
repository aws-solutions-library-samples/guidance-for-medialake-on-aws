import { createFileRoute, useNavigate } from '@tanstack/react-router';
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
 *
 * `?integration=<id>` opens one integration's detail, where Connect / Reconnect is.
 */
interface IntegrationsSearch {
  integration?: string;
}

export const Route = createFileRoute('/_layout/workflows/integrations')({
  component: RouteComponent,
  validateSearch: (search: Record<string, unknown>): IntegrationsSearch => ({
    integration:
      typeof search.integration === 'string' && search.integration.trim()
        ? search.integration.trim()
        : undefined,
  }),
});

function RouteComponent() {
  const { integration } = Route.useSearch();
  const navigate = useNavigate();
  return (
    <RequirePermission action="read" subject="Integration">
      <IntegrationsPage
        integrationId={integration}
        onIntegrationChange={(id) =>
          void navigate({
            to: '/workflows/integrations',
            search: id ? { integration: id } : {},
            replace: true,
          })
        }
      />
    </RequirePermission>
  );
}

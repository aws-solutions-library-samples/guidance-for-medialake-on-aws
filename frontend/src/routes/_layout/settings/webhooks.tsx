import { createFileRoute } from '@tanstack/react-router';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { RequirePermission } from '@/authorization';
import { WebhooksSettingsPage } from '@/features/webhooks';

export const Route = createFileRoute('/_layout/settings/webhooks')({
  component: RouteComponent,
});

function RouteComponent() {
  return (
    <RequirePermission action="list" subject="Webhook">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="WebhooksSettings" onReset={reset}>
            <WebhooksSettingsPage />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}

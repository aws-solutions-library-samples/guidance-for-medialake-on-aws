import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';
import { RequirePermission } from '@/authorization';
import { OrphanedCollectionsList } from '@/features/collections/admin/orphans';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { useI18n } from '@/i18n';

export const Route = createFileRoute('/_layout/collections/orphaned')({
  component: OrphanedCollectionsPage,
});

/** Tenant admin view: collections whose owner or owning team was deleted. */
function OrphanedCollectionsPage() {
  const { t } = useI18n(['collections', 'common']);
  return (
    <RequirePermission action="admin" subject="Collection">
      <div className="space-y-6 p-6">
        <PageHeader title={t('ORPHANS.TITLE')} description={t('ORPHANS.DESCRIPTION')} />
        <QueryErrorResetBoundary>
          {({ reset }) => (
            <FeatureErrorBoundary feature="OrphanedCollections" onReset={reset}>
              <OrphanedCollectionsList />
            </FeatureErrorBoundary>
          )}
        </QueryErrorResetBoundary>
      </div>
    </RequirePermission>
  );
}

import { createFileRoute } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { RequirePermission } from '@/authorization';
import { CorrelationView } from '@/features/pipelines/components/correlation';

interface CorrelationSearch {
  /** Deep-link: the run the reader came from — outlined in the chain, not opened. */
  executionId?: string;
  /** Deep-link: start in the graph or the table (unset: chosen by chain size). */
  view?: 'graph' | 'table';
}

export const Route = createFileRoute('/_layout/workflows/correlations/$correlationId')({
  component: CorrelationPage,
  validateSearch: (search: Record<string, unknown>): CorrelationSearch => ({
    executionId: typeof search.executionId === 'string' ? search.executionId : undefined,
    view: search.view === 'table' ? 'table' : search.view === 'graph' ? 'graph' : undefined,
  }),
});

function CorrelationPage() {
  const { t } = useI18n(['workflows', 'common']);
  const { correlationId } = Route.useParams();
  const { executionId, view } = Route.useSearch();

  return (
    <RequirePermission action="read" subject="Workflow">
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.3 }}
        className="space-y-6 p-6"
      >
        <PageHeader
          title={t('PIPELINES.CORRELATIONS.TITLE')}
          description={t('PIPELINES.CORRELATIONS.DESCRIPTION')}
        />
        <QueryErrorResetBoundary>
          {({ reset }) => (
            <FeatureErrorBoundary feature="Correlation" onReset={reset}>
              <CorrelationView
                key={correlationId}
                correlationId={correlationId}
                initialExecutionId={executionId}
                initialView={view}
              />
            </FeatureErrorBoundary>
          )}
        </QueryErrorResetBoundary>
      </motion.div>
    </RequirePermission>
  );
}

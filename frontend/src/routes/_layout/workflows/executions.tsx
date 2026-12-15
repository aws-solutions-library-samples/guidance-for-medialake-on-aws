import { createFileRoute } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import { useI18n } from '@/i18n';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { PageHeader } from '@/shared/components/layout';
import { ExecutionList } from '@/features/pipelines/components/ExecutionList';

interface ExecutionsSearch {
  /** Deep-link: open this execution's detail drawer on mount (dashboard widget rows). */
  executionId?: string;
  /** Deep-link: anchor this step in the timeline and open its inspector. */
  step?: string;
  /** Deep-link: which inspector tab to select (e.g. `logs`, `doc:output:0`). */
  tab?: string;
  /** Deep-link: the runs one Publish Event per Item step started (its output links here). */
  fanOutGroupId?: string;
  // The list mirrors its own controls here, so a filtered view survives a reload
  // and can be sent as a link. Lists are comma-separated.
  /** Free-text search (pipeline, file or error). */
  q?: string;
  /** Statuses to show, e.g. `failed,timed_out`. */
  status?: string;
  /** Pipeline ids to show. */
  pipelines?: string;
  /** Trigger sources to show. */
  trigger?: string;
  /** Environments to show. */
  environment?: string;
  /** A relative time window: `1h`, `24h`, `7d` or `30d`. */
  range?: string;
  /** Include test runs. */
  test?: boolean;
}

/** A non-empty string search value, else nothing. */
function text(value: unknown): string | undefined {
  return typeof value === 'string' && value ? value : undefined;
}

export const Route = createFileRoute('/_layout/workflows/executions')({
  component: ExecutionsPage,
  validateSearch: (search: Record<string, unknown>): ExecutionsSearch => ({
    executionId: typeof search.executionId === 'string' ? search.executionId : undefined,
    step: typeof search.step === 'string' ? search.step : undefined,
    tab: typeof search.tab === 'string' ? search.tab : undefined,
    fanOutGroupId:
      typeof search.fanOutGroupId === 'string' && search.fanOutGroupId
        ? search.fanOutGroupId
        : undefined,
    q: text(search.q),
    status: text(search.status),
    pipelines: text(search.pipelines),
    trigger: text(search.trigger),
    environment: text(search.environment),
    range: text(search.range),
    test: search.test === true || search.test === 'true' ? true : undefined,
  }),
});

function ExecutionsPage() {
  const { t } = useI18n(['workflows', 'common']);

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6 p-6"
    >
      <PageHeader
        title={t('PIPELINES.EXECUTIONS.TITLE')}
        description={t('PIPELINES.EXECUTIONS.DESCRIPTION')}
      />

      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="Executions" onReset={reset}>
            <ExecutionList />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </motion.div>
  );
}

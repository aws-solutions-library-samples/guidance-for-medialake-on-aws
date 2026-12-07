import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import { Plus } from 'lucide-react';
import { useState } from 'react';
import { Button } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { PipelineList } from '@/features/pipelines/components/PipelineList';
import { PageHeader } from '@/shared/components/layout';

interface PipelinesSearch {
  /**
   * "Which pipelines use this preset?" — the exact `presetId@origin` pair
   * the search projection stores. Declared here because `validateSearch` STRIPS
   * anything it does not return, so without it the preset library's deep link would
   * be dropped on arrival and the list would silently render unfiltered.
   */
  usesPreset?: string;
}

export const Route = createFileRoute('/_layout/workflows/pipelines')({
  validateSearch: (search: Record<string, unknown>): PipelinesSearch => ({
    usesPreset: typeof search.usesPreset === 'string' ? search.usesPreset : undefined,
  }),
  component: PipelinesPage,
});

function PipelinesPage() {
  const navigate = useNavigate();
  const { t } = useI18n(['workflows', 'common']);
  const [listState, setListState] = useState<{ loaded: number; hasMore: boolean }>({
    loaded: 0,
    hasMore: false,
  });

  const handleCreateWorkflow = () => {
    navigate({ to: '/workflows/canvas' });
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6 p-6"
    >
      <PageHeader
        // `PIPELINES.TITLE`, not the namespace's `TITLE`: this page is Pipelines, and
        // Workflows is the SECTION it sits in. The h1 read "Workflows" while the nav
        // item that reached it read "Pipelines".
        title={t('PIPELINES.TITLE')}
        description={t('PIPELINES.DESCRIPTION')}
        count={listState}
        actions={
          <PermissionGate action="create" subject="Workflow">
            <Button variant="primary" size="sm" onPress={handleCreateWorkflow}>
              <Plus className="w-4 h-4 mr-1" />
              {t('ACTIONS.CREATE')}
            </Button>
          </PermissionGate>
        }
      />

      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="Pipelines" onReset={reset}>
            <PipelineList onLoadedChange={setListState} />
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </motion.div>
  );
}

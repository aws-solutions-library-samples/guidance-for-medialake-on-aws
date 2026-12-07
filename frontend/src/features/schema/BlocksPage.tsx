/**
 * Block catalog — the second step of authoring: a namespaced group of fields on one plane.
 */

import { useCallback, useState } from 'react';
import { motion } from 'framer-motion';
import { Plus } from 'lucide-react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';

import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { PermissionGate } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { Button, toast } from '@/shared/components/ui/primitives';

import { useCreateSchemaBlock } from './api';
import { BlocksList } from './components/BlocksList';
import { CreateBlockDialog } from './components/CreateBlockDialog';
import type { CreateBlockInput } from './types';

export function BlocksPage() {
  const { t } = useI18n(['schema', 'common']);
  const navigate = useNavigate();

  const [listState, setListState] = useState<{ loaded: number; hasMore: boolean }>({
    loaded: 0,
    hasMore: false,
  });
  const [showCreate, setShowCreate] = useState(false);

  const createMutation = useCreateSchemaBlock();

  const handleCreate = useCallback(
    (input: CreateBlockInput) => {
      createMutation.mutate(input, {
        onSuccess: (created) => {
          setShowCreate(false);
          toast.success(t('BLOCKS.CREATED', { namespace: created.namespace }));
          logger.info('[Schema] Block created from UI', { blockId: created.blockId });
          // Straight into the detail: a block with no majors declares nothing yet, so the
          // next step is always drafting one, and that only exists on the detail page.
          navigate({
            to: '/metadata/schema/blocks/$blockId' as string,
            params: { blockId: created.blockId } as Record<string, string>,
          });
        },
        onError: (error) => {
          // The server refuses a namespace the platform already owns and names the owning
          // block plus the two supported routes forward (mount it, or extend its slot).
          toast.error(error instanceof Error ? error.message : t('BLOCKS.CREATE_FAILED'));
        },
      });
    },
    [createMutation, navigate, t]
  );

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="SchemaBlocks" onReset={reset}>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="space-y-6 p-6"
          >
            <PageHeader
              title={t('BLOCKS.TITLE')}
              description={t('BLOCKS.DESC')}
              count={listState}
              actions={
                <PermissionGate action="create" subject="Schema">
                  <Button
                    variant="primary"
                    size="sm"
                    onPress={() => setShowCreate(true)}
                    aria-label={t('BLOCKS.CREATE_BLOCK')}
                  >
                    <Plus className="mr-1 h-4 w-4" />
                    {t('BLOCKS.CREATE_BLOCK')}
                  </Button>
                </PermissionGate>
              }
            />

            <BlocksList onLoadedChange={setListState} />
          </motion.div>

          <CreateBlockDialog
            isOpen={showCreate}
            onClose={() => setShowCreate(false)}
            onSubmit={handleCreate}
            isPending={createMutation.isPending}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

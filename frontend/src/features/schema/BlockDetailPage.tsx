/**
 * One block: its identity and its majors.
 *
 * The lifecycle is the point of this page. A major goes `draft -> active -> deprecated ->
 * archived`, and three of those transitions have consequences a list cannot express:
 *
 * * **Publish is the immutability point.** Field references freeze, the resolved snapshot is
 *   written, the content hash is computed, and every referenced field becomes semantically
 *   immutable. It answers `200`; the indexes service then maps the major into every
 *   tenant's content index.
 * * **Archive is refused while a mount still pins the major** (`SCHEMA-049`), and the refusal
 *   names the mounts. That error is surfaced verbatim rather than replaced with a generic
 *   failure, because the mount list is the only actionable part of it.
 */

import { useCallback, useMemo, useState } from 'react';
import { motion } from 'framer-motion';
import { AlertCircle, Boxes, Plus } from 'lucide-react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { PermissionGate } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { Button, Chip, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid, type RowAction } from '@/shared/components/ui/data-grid';

import {
  useArchiveBlockVersion,
  useBlockVersions,
  useCreateBlockVersion,
  useDeprecateBlockVersion,
  usePublishBlockVersion,
  useSchemaBlock,
} from './api';
import { buildMajorColumns } from './components/majors-columns';
import { CreateMajorDialog } from './components/CreateMajorDialog';
import type { BlockVersion } from './types';

const MAJOR_ROW_ESTIMATE = 48;

interface BlockDetailPageProps {
  blockId: string;
}

export function BlockDetailPage({ blockId }: BlockDetailPageProps) {
  const { t } = useI18n(['schema', 'common']);

  const blockQuery = useSchemaBlock(blockId);
  const versionsQuery = useBlockVersions(blockId);

  const [showCreateMajor, setShowCreateMajor] = useState(false);

  const createMajor = useCreateBlockVersion(blockId);
  const publish = usePublishBlockVersion(blockId);
  const deprecate = useDeprecateBlockVersion(blockId);
  const archive = useArchiveBlockVersion(blockId);

  const block = blockQuery.data;
  const versions = versionsQuery.data ?? [];

  const handleCreateMajor = useCallback(
    (input: {
      fields: Array<{
        fieldId: string;
        name: string;
        required?: boolean;
        tightenings?: Record<string, unknown>;
      }>;
    }) => {
      createMajor.mutate(input, {
        onSuccess: (created) => {
          setShowCreateMajor(false);
          toast.success(t('MAJORS.CREATED', { major: created.major }));
        },
        onError: (error) => {
          // The server's message is the useful part — an unmappable field or an
          // unsatisfiable granularity policy both surface here and both name the cause.
          toast.error(error instanceof Error ? error.message : t('MAJORS.CREATE_FAILED'));
        },
      });
    },
    [createMajor, t]
  );

  const runLifecycle = useCallback(
    (action: 'publish' | 'deprecate' | 'archive', mutation: typeof publish, major: number) => {
      mutation.mutate(major, {
        onSuccess: () => {
          toast.success(t(`MAJORS.${action.toUpperCase()}_OK`, { major }));
          logger.info('[Schema] Major lifecycle applied', { blockId, major, action });
        },
        onError: (error) => {
          // `SCHEMA-049` names the mounts still pinning the major; a generic message would
          // throw away the only part a user can act on.
          toast.error(
            error instanceof Error ? error.message : t(`MAJORS.${action.toUpperCase()}_FAILED`)
          );
        },
      });
    },
    [blockId, t]
  );

  const columns = useMemo(() => buildMajorColumns(t), [t]);
  const features = useMemo(() => ({}), []);

  const lifecyclePending = publish.isPending || deprecate.isPending || archive.isPending;

  const rowActions = useMemo<RowAction<BlockVersion>[]>(
    () => [
      {
        id: 'publish',
        label: t('MAJORS.PUBLISH'),
        onAction: (version) => runLifecycle('publish', publish, version.major),
        isHidden: (version) => version.status !== 'draft',
        isDisabled: () => lifecyclePending,
      },
      {
        id: 'deprecate',
        label: t('MAJORS.DEPRECATE'),
        onAction: (version) => runLifecycle('deprecate', deprecate, version.major),
        isHidden: (version) => version.status !== 'active',
        isDisabled: () => lifecyclePending,
      },
      {
        id: 'archive',
        label: t('MAJORS.ARCHIVE'),
        variant: 'danger',
        onAction: (version) => runLifecycle('archive', archive, version.major),
        isHidden: (version) => version.status !== 'deprecated',
        isDisabled: () => lifecyclePending,
      },
    ],
    [t, runLifecycle, publish, deprecate, archive, lifecyclePending]
  );

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="py-10 text-center">
          <p className="text-text-secondary">{t('MAJORS.NO_MAJORS')}</p>
          <p className="mt-1 text-xs text-text-secondary">{t('MAJORS.NO_MAJORS_HINT')}</p>
        </div>
      ),
      error: ({ retry }: { error: unknown; retry?: () => void }) => (
        <div className="flex flex-col items-center justify-center px-4 py-10">
          <AlertCircle className="mb-2 h-6 w-6 text-danger" />
          <p className="mb-3 text-text-secondary">{t('MAJORS.LOAD_ERROR')}</p>
          {retry && (
            <Button variant="secondary" size="sm" onPress={() => retry()}>
              {t('common:ACTIONS.RETRY')}
            </Button>
          )}
        </div>
      ),
    }),
    [t]
  );

  const grid = useDataGrid<BlockVersion>({
    gridId: 'schema.block-majors',
    columns,
    getRowId: (version) => `${version.blockId}::${version.major}`,
    data: versions,
    isLoading: versionsQuery.isLoading,
    error: versionsQuery.error,
    onRetry: () => void versionsQuery.refetch(),
    rowActions,
    rowActionsVariant: 'menu',
    features,
    stateRenderers,
    rowEstimate: MAJOR_ROW_ESTIMATE,
    'aria-label': t('MAJORS.ARIA_LABEL'),
  });

  if (blockQuery.isLoading) {
    return (
      <div className="flex items-center justify-center gap-2 p-12 text-text-secondary">
        <Spinner size="md" />
        {t('BLOCKS.LOADING_DETAIL')}
      </div>
    );
  }

  if (!block) {
    return (
      <div className="flex flex-col items-center gap-3 p-12 text-center">
        <Boxes className="h-10 w-10 text-text-secondary opacity-50" />
        <h2 className="text-lg font-semibold text-text">{t('BLOCKS.NOT_FOUND_TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('BLOCKS.NOT_FOUND_DESC')}</p>
      </div>
    );
  }

  const nextMajor = (block.latestMajor ?? 0) + 1;

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="SchemaBlockDetail" onReset={reset}>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="space-y-6 p-6"
          >
            <PageHeader
              title={<span className="font-mono">{block.namespace}</span>}
              back={{ label: t('BLOCKS.BACK_TO_BLOCKS'), to: '/metadata/schema/blocks' }}
              badge={
                <div className="flex items-center gap-2">
                  <Chip size="sm" variant={block.plane === 'segment' ? 'primary' : 'soft'}>
                    {block.plane === 'segment'
                      ? t('BLOCKS.PLANE_SEGMENT')
                      : t('BLOCKS.PLANE_ASSET')}
                  </Chip>
                  <Chip size="sm" variant={block.origin === 'system' ? 'accent' : 'soft'}>
                    {block.origin === 'system' ? t('COMMON.PLATFORM') : t('COMMON.TENANT')}
                  </Chip>
                </div>
              }
              actions={
                <PermissionGate action="create" subject="Schema">
                  <Button
                    variant="primary"
                    size="sm"
                    onPress={() => setShowCreateMajor(true)}
                    aria-label={t('MAJORS.CREATE_MAJOR')}
                  >
                    <Plus className="mr-1 h-4 w-4" />
                    {t('MAJORS.CREATE_MAJOR')}
                  </Button>
                </PermissionGate>
              }
            />

            {/* Suppressed when it merely repeats the namespace, which every seeded block
                does — printing the title twice reads as a rendering bug. */}
            {block.displayName && block.displayName !== block.namespace && (
              <p className="text-sm text-text">{block.displayName}</p>
            )}
            {block.description && (
              <p className="text-sm text-text-secondary">{block.description}</p>
            )}

            <section className="space-y-2">
              <div className="flex items-baseline justify-between">
                <h3 className="text-sm font-semibold text-text">{t('MAJORS.SECTION_TITLE')}</h3>
                <p className="text-xs text-text-secondary">{t('MAJORS.SECTION_HINT')}</p>
              </div>
              <Surface variant="card">
                <DataGrid controller={grid} showToolbar={false} />
              </Surface>
            </section>
          </motion.div>

          <CreateMajorDialog
            isOpen={showCreateMajor}
            onClose={() => setShowCreateMajor(false)}
            onSubmit={handleCreateMajor}
            isPending={createMajor.isPending}
            nextMajor={nextMajor}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

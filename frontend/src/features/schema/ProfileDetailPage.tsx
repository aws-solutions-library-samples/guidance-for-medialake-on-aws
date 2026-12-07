/**
 * One profile and its mounts.
 *
 * **Mounts have no page of their own, and that is the design rather than a shortcut.** There
 * is no `GET /schemas/mounts`: a mount is addressed under its profile
 * (`schemas/profiles/{id}/mounts`) and is returned inline on the profile read. It is also
 * meaningless in isolation — a mount is the binding between a profile and a block major, so a
 * flat list of mounts across profiles would be a list of half-facts. Managing them here keeps
 * the mount next to the thing that gives it meaning.
 */

import { useCallback, useMemo, useState } from 'react';
import { motion } from 'framer-motion';
import { AlertCircle, Layers3, Plus } from 'lucide-react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { PermissionGate } from '@/authorization';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { Button, Chip, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { ConfirmationModal } from '@/shared/components/modals';
import { DataGrid, useDataGrid, type RowAction } from '@/shared/components/ui/data-grid';

import {
  preconditionFailure,
  useCreateMount,
  useDeleteMount,
  useSchemaAxes,
  useSchemaBlocksInfinite,
  useSchemaProfile,
} from './api';
import { AddMountDialog } from './components/AddMountDialog';
import { buildMountColumns, type MountRow } from './components/mounts-columns';
import type { CreateMountInput, SchemaMount } from './types';

const MOUNT_ROW_ESTIMATE = 52;

type TFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * The message for a refused profile/mount write.
 *
 * Every such write carries `If-Match`. A 412 means the profile moved underneath this page;
 * the hook has already refetched it, so the message says so and asks for a second look
 * rather than a blind retry. A 428 means no usable ETag reached the server. Anything else
 * keeps the server's own message, which names the cause (`SCHEMA-057`, plane/purposes).
 */
function writeErrorMessage(error: unknown, t: TFn, fallback: string): string {
  const failure = preconditionFailure(error);
  if (failure === 'stale') return t('PROFILES.STALE');
  if (failure === 'missing') return t('PROFILES.PRECONDITION_REQUIRED');
  return error instanceof Error && error.message ? error.message : fallback;
}

interface ProfileDetailPageProps {
  profileId: string;
}

export function ProfileDetailPage({ profileId }: ProfileDetailPageProps) {
  const { t } = useI18n(['schema', 'common']);

  const profileQuery = useSchemaProfile(profileId);
  const createMount = useCreateMount(profileId);
  const deleteMount = useDeleteMount(profileId);

  const [showAddMount, setShowAddMount] = useState(false);
  const [pendingRemoval, setPendingRemoval] = useState<SchemaMount | null>(null);

  // The catalog is loaded so a mount can show the block's NAMESPACE rather than its opaque
  // id. It is resolved INTO the rows rather than read through a closure in the cell: the grid
  // controller watches the table data, not the columns array, so a columns rebuild alone
  // would leave the already-rendered ids on screen. A mount whose block is not in the catalog
  // still renders — as the id — because a mount pointing at something unresolvable is
  // precisely the case worth surfacing.
  const blocksQuery = useSchemaBlocksInfinite({ pageSize: 200 });
  const namespaceByBlockId = useMemo(() => {
    const map = new Map<string, string>();
    for (const page of blocksQuery.data?.pages ?? []) {
      for (const block of page.data.items) map.set(block.blockId, block.namespace);
    }
    return map;
  }, [blocksQuery.data]);

  // Axes are resolved for their DISPLAY NAME: the profile carries only the opaque axis id
  // (`axs-…`), which says nothing to a reader. The id stays visible as secondary detail.
  const axesQuery = useSchemaAxes();

  const profile = profileQuery.data;
  const axisName = profile?.axisId
    ? axesQuery.data?.find((axis) => axis.axisId === profile.axisId)?.displayName
    : undefined;

  const mounts = useMemo<MountRow[]>(
    () =>
      (profile?.mounts ?? []).map((mount) => ({
        ...mount,
        blockNamespace: namespaceByBlockId.get(mount.blockId),
      })),
    [profile, namespaceByBlockId]
  );

  const handleAddMount = useCallback(
    (input: CreateMountInput) => {
      createMount.mutate(input, {
        onSuccess: (created) => {
          setShowAddMount(false);
          toast.success(t('MOUNTS.ADDED', { path: created.path ?? created.mountId }));
          logger.info('[Schema] Mount added from UI', { profileId, mountId: created.mountId });
        },
        onError: (error) => {
          // `SCHEMA-057` (no shape decision) and the plane/purposes rule both surface here
          // and both name the cause, so the server message is more useful than a generic one.
          toast.error(writeErrorMessage(error, t, t('MOUNTS.ADD_FAILED')));
        },
      });
    },
    [createMount, profileId, t]
  );

  const confirmRemoval = useCallback(() => {
    if (!pendingRemoval) return;
    deleteMount.mutate(pendingRemoval.mountId, {
      onSuccess: () => {
        setPendingRemoval(null);
        toast.success(t('MOUNTS.REMOVED'));
      },
      onError: (error) => toast.error(writeErrorMessage(error, t, t('MOUNTS.REMOVE_FAILED'))),
    });
  }, [deleteMount, pendingRemoval, t]);

  const columns = useMemo(() => buildMountColumns(t), [t]);

  const rowActions = useMemo<RowAction<MountRow>[]>(
    () => [
      {
        id: 'remove',
        label: t('MOUNTS.REMOVE'),
        variant: 'danger',
        onAction: (mount) => setPendingRemoval(mount),
        // A slot mount's absolute path is derived and it materialises at every mount of its
        // parent, so removing it here would silently change several paths at once.
        isDisabled: (mount) => mount.kind === 'slot',
      },
    ],
    [t]
  );

  const stateRenderers = useMemo(
    () => ({
      empty: (
        <div className="py-10 text-center">
          <p className="text-text-secondary">{t('MOUNTS.NO_MOUNTS')}</p>
          <p className="mt-1 text-xs text-text-secondary">{t('MOUNTS.NO_MOUNTS_HINT')}</p>
        </div>
      ),
      error: ({ retry }: { error: unknown; retry?: () => void }) => (
        <div className="flex flex-col items-center justify-center px-4 py-10">
          <AlertCircle className="mb-2 h-6 w-6 text-danger" />
          <p className="mb-3 text-text-secondary">{t('MOUNTS.LOAD_ERROR')}</p>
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

  const grid = useDataGrid<MountRow>({
    gridId: 'schema.profile-mounts',
    columns,
    getRowId: (mount) => mount.mountId,
    data: mounts,
    isLoading: profileQuery.isLoading,
    error: profileQuery.error,
    onRetry: () => void profileQuery.refetch(),
    rowActions,
    rowActionsVariant: 'menu',
    stateRenderers,
    rowEstimate: MOUNT_ROW_ESTIMATE,
    'aria-label': t('MOUNTS.ARIA_LABEL'),
  });

  if (profileQuery.isLoading) {
    return (
      <div className="flex items-center justify-center gap-2 p-12 text-text-secondary">
        <Spinner size="md" />
        {t('PROFILES.LOADING_DETAIL')}
      </div>
    );
  }

  if (!profile) {
    return (
      <div className="flex flex-col items-center gap-3 p-12 text-center">
        <Layers3 className="h-10 w-10 text-text-secondary opacity-50" />
        <h2 className="text-lg font-semibold text-text">{t('PROFILES.NOT_FOUND_TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('PROFILES.NOT_FOUND_DESC')}</p>
      </div>
    );
  }

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="SchemaProfileDetail" onReset={reset}>
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.3 }}
            className="space-y-6 p-6"
          >
            <PageHeader
              title={profile.displayName || profile.profileId}
              back={{ label: t('PROFILES.BACK_TO_PROFILES'), to: '/metadata/schema/profiles' }}
              badge={
                <div className="flex items-center gap-2">
                  <Chip size="sm" variant={profile.assignment === 'derived' ? 'primary' : 'soft'}>
                    {profile.assignment === 'derived'
                      ? t('PROFILES.ASSIGNMENT_DERIVED')
                      : t('PROFILES.ASSIGNMENT_ASSERTED')}
                  </Chip>
                  <Chip size="sm" variant={profile.origin === 'system' ? 'accent' : 'soft'}>
                    {profile.origin === 'system' ? t('COMMON.PLATFORM') : t('COMMON.TENANT')}
                  </Chip>
                </div>
              }
              actions={
                <PermissionGate action="update" subject="Schema">
                  <Button
                    variant="primary"
                    size="sm"
                    onPress={() => setShowAddMount(true)}
                    aria-label={t('MOUNTS.ADD_MOUNT')}
                  >
                    <Plus className="mr-1 h-4 w-4" />
                    {t('MOUNTS.ADD_MOUNT')}
                  </Button>
                </PermissionGate>
              }
            />

            {profile.axisId && (
              <div className="space-y-0.5">
                <p className="text-sm text-text">
                  {t('PROFILES.AXIS_DISPLAY', {
                    axis: axisName ?? profile.axisId,
                    value: profile.axisValue ?? '',
                  })}
                </p>
                {axisName && (
                  <p className="font-mono text-xs text-text-secondary">
                    {t('PROFILES.AXIS_ID_HINT', { axisId: profile.axisId })}
                  </p>
                )}
              </div>
            )}

            <section className="space-y-2">
              <div className="flex items-baseline justify-between">
                <h3 className="text-sm font-semibold text-text">{t('MOUNTS.SECTION_TITLE')}</h3>
                <p className="text-xs text-text-secondary">{t('MOUNTS.SECTION_HINT')}</p>
              </div>
              <Surface variant="card">
                <DataGrid controller={grid} showToolbar={false} />
              </Surface>
            </section>
          </motion.div>

          <AddMountDialog
            isOpen={showAddMount}
            onClose={() => setShowAddMount(false)}
            onSubmit={handleAddMount}
            isPending={createMount.isPending}
          />

          <ConfirmationModal
            isOpen={pendingRemoval !== null}
            onClose={() => setPendingRemoval(null)}
            onConfirm={confirmRemoval}
            variant="danger"
            title={t('MOUNTS.REMOVE_TITLE')}
            description={t('MOUNTS.REMOVE_MESSAGE', {
              path: pendingRemoval?.path ?? pendingRemoval?.mountId ?? '',
            })}
            confirmLabel={t('MOUNTS.REMOVE')}
            isLoading={deleteMount.isPending}
          />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

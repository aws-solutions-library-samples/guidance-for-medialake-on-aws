/**
 * NodeCatalogPage
 *
 * Node lifecycle admin UI at /settings/nodes.
 * Lists ALL catalog nodes (including deprecated — `include_deprecated=true`)
 * with per-row lifecycle actions: deprecate / un-deprecate (PATCH) and
 * delete with a force-confirm path when the node is in use (DELETE ± force).
 */

import { useMemo, useState } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { ArchiveRestore, Archive, Bookmark, History, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Surface, Spinner } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { DataGrid, useDataGrid, type RowAction } from '@/shared/components/ui/data-grid';
import { useApiError } from '@/shared/api';
import { logger } from '@/utils/logger';
import { useNodes, useUpdateNodeLifecycle } from '@/features/workflow-canvas/api/nodeHooks';
import type { NodeSummary } from '@/features/workflow-canvas/api/nodeTypes';
import { buildNodeColumns } from './components/node-columns';
import { DeprecateNodeDialog } from './components/DeprecateNodeDialog';
import { DeleteNodeDialog } from './components/DeleteNodeDialog';
import { NodeVersionHistoryDialog } from './components/NodeVersionHistoryDialog';

export function NodeCatalogPage() {
  const { t } = useI18n(['settings', 'common', 'workflows']);
  const { handleError } = useApiError({ showToast: true });
  const navigate = useNavigate();

  // Admin view: deprecated nodes are hidden from builders by default but
  // must be visible (and managed) here.
  const { data: nodes, isLoading, error } = useNodes({ includeDeprecated: true });
  // Destructure the STABLE mutate (the mutation object identity churns each
  // render) so rowActions' useMemo doesn't recreate every render.
  const { mutate: mutateLifecycle } = useUpdateNodeLifecycle();

  const [deprecateTarget, setDeprecateTarget] = useState<NodeSummary | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<NodeSummary | null>(null);
  const [historyTarget, setHistoryTarget] = useState<NodeSummary | null>(null);

  const rows = useMemo(() => (Array.isArray(nodes) ? nodes : []), [nodes]);
  const columns = useMemo(() => buildNodeColumns(t), [t]);

  const rowActions = useMemo<RowAction<NodeSummary>[]>(
    () => [
      {
        // The catalog is where someone is already thinking about a node type, so it
        // is the natural place to ask "what presets exist for this?". The library
        // has no per-node entry point otherwise: a user would land on the full
        // cross-node list and filter it back down to the node they came from.
        //
        // Both surfaces now gate on the same subject (`Node`), so this navigation
        // cannot strand a user who could see the catalog on a page they cannot
        // open — the permission asymmetry that existed while the catalog required
        // `Workflow:update` and the library `Pipeline:read` is gone.
        id: 'presets',
        label: t('NODES.PRESETS_ACTION'),
        icon: <Bookmark size={16} />,
        onAction: (node) => {
          void navigate({
            to: '/workflows/presets',
            // `nodeId` alone filters the library; it does NOT open the detail
            // drawer, which needs a presetId too.
            search: { nodeId: node.nodeId },
          });
        },
      },
      {
        // Every version with when it was released and what changed.
        id: 'history',
        label: t('NODES.VERSION_HISTORY_ACTION'),
        icon: <History size={16} />,
        onAction: (node) => setHistoryTarget(node),
      },
      {
        id: 'deprecate',
        label: t('NODES.DEPRECATE_ACTION'),
        icon: <Archive size={16} />,
        onAction: (node) => setDeprecateTarget(node),
        isHidden: (node) => node.deprecated,
      },
      {
        id: 'undeprecate',
        label: t('NODES.UNDEPRECATE_ACTION'),
        icon: <ArchiveRestore size={16} />,
        onAction: (node) => {
          mutateLifecycle(
            { nodeId: node.nodeId, data: { deprecated: false } },
            {
              onSuccess: () => {
                logger.info('[NodeCatalogPage] Node un-deprecated', { nodeId: node.nodeId });
              },
              onError: handleError,
            }
          );
        },
        isHidden: (node) => !node.deprecated,
      },
      {
        id: 'delete',
        label: t('NODES.DELETE_ACTION'),
        icon: <Trash2 size={16} />,
        variant: 'danger',
        onAction: (node) => setDeleteTarget(node),
      },
    ],
    [t, mutateLifecycle, handleError, navigate]
  );

  const grid = useDataGrid<NodeSummary>({
    gridId: 'settings.nodes',
    columns,
    getRowId: (node) => node.nodeId,
    data: rows,
    rowActions,
    'aria-label': t('NODES.ARIA_LABEL'),
  });

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="NodeCatalog" onReset={reset}>
          <div className="mx-auto max-w-screen-2xl px-6 py-6 space-y-6">
            <Surface variant="panel">
              <Surface.Header>
                <div>
                  <h1 className="text-2xl font-semibold text-[var(--color-text)]">
                    {t('NODES.TITLE')}
                  </h1>
                  <p className="text-sm text-[var(--color-text-secondary)] mt-1">
                    {t('NODES.DESC')}
                  </p>
                </div>
              </Surface.Header>
              <Surface.Body className="p-0">
                {isLoading ? (
                  <div className="flex items-center justify-center py-24">
                    <Spinner size="lg" />
                  </div>
                ) : error ? (
                  <div className="py-12 text-center text-status-error-text">
                    {t('common:ERRORS.LOAD_FAILED')}
                  </div>
                ) : rows.length === 0 ? (
                  <div className="py-16 text-center">
                    <p className="text-lg font-medium text-[var(--color-text)]">
                      {t('NODES.EMPTY_TITLE')}
                    </p>
                    <p className="text-sm text-[var(--color-text-secondary)] mt-1">
                      {t('NODES.EMPTY_DESC')}
                    </p>
                  </div>
                ) : (
                  <DataGrid controller={grid} />
                )}
              </Surface.Body>
            </Surface>
          </div>

          {deprecateTarget && (
            <DeprecateNodeDialog
              isOpen={!!deprecateTarget}
              onClose={() => setDeprecateTarget(null)}
              node={deprecateTarget}
            />
          )}

          {historyTarget && (
            <NodeVersionHistoryDialog
              node={historyTarget}
              isOpen
              onClose={() => setHistoryTarget(null)}
            />
          )}

          {deleteTarget && (
            <DeleteNodeDialog
              isOpen={!!deleteTarget}
              onClose={() => setDeleteTarget(null)}
              node={deleteTarget}
            />
          )}
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

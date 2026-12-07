/**
 * Node catalog table — data-grid column definitions.
 *
 * Renders title (with its summary, in the reader's language), nodeId, category, latest version, and lifecycle status
 * (deprecated badge with the deprecation message as a tooltip when present).
 */

import { Focusable } from 'react-aria-components';
import { Badge, Tooltip } from '@/shared/components/ui/primitives';
import type { DataGridColumnDef } from '@/shared/components/ui/data-grid';
import type { NodeSummary } from '@/features/workflow-canvas/api/nodeTypes';
import { NodeTitleCell } from './NodeTitleCell';

type TFn = (key: string, options?: Record<string, unknown>) => string;

/** Map a snake_case category to its workflows-namespace translation key. */
function categoryLabel(t: TFn, category: string): string {
  return t(`workflows:NODES.CATEGORIES.${category.toUpperCase()}`);
}

export function buildNodeColumns(t: TFn): DataGridColumnDef<NodeSummary>[] {
  return [
    {
      id: 'title',
      accessorKey: 'title',
      header: t('NODES.COLUMNS.TITLE'),
      cell: ({ row }) => <NodeTitleCell node={row.original} />,
    },
    {
      id: 'nodeId',
      accessorKey: 'nodeId',
      header: t('NODES.COLUMNS.NODE_ID'),
      cell: ({ row }) => (
        <span className="font-mono text-xs text-[var(--color-text-secondary)]">
          {row.original.nodeId}
        </span>
      ),
    },
    {
      id: 'category',
      accessorKey: 'category',
      header: t('NODES.COLUMNS.CATEGORY'),
      cell: ({ row }) => (
        <span className="text-[var(--color-text-secondary)]">
          {categoryLabel(t, row.original.category)}
        </span>
      ),
    },
    {
      id: 'latestVersion',
      accessorKey: 'latestVersion',
      header: t('NODES.COLUMNS.VERSION'),
      cell: ({ row }) => (
        <span className="font-mono text-xs text-[var(--color-text-secondary)]">
          {row.original.latestVersion}
        </span>
      ),
    },
    {
      id: 'status',
      accessorKey: 'deprecated',
      header: t('NODES.COLUMNS.STATUS'),
      cell: ({ row }) => {
        const { deprecated, deprecationMessage } = row.original;
        if (!deprecated) {
          return <Badge variant="success">{t('NODES.STATUS.ACTIVE')}</Badge>;
        }
        if (deprecationMessage) {
          return (
            <Tooltip content={deprecationMessage}>
              <Focusable>
                <Badge variant="warning" tabIndex={0}>
                  {t('NODES.STATUS.DEPRECATED')}
                </Badge>
              </Focusable>
            </Tooltip>
          );
        }
        return <Badge variant="warning">{t('NODES.STATUS.DEPRECATED')}</Badge>;
      },
    },
    {
      // The grid injects RowActions into this column when the page provides them —
      // without it the catalog's actions (version history, presets, deprecate,
      // delete) have nowhere to render, which is how the version history came to
      // exist with no way to open it.
      id: '__actions',
      header: '',
      enableSorting: false,
      meta: { align: 'right', ariaLabel: t('NODES.COLUMNS.ACTIONS'), width: 96 },
      cell: () => null,
    },
  ];
}

/**
 * What this tenant has installed — the `?view=installed` half of the Templates page.
 *
 * One row per installation: the entry, the version installed, how many resources it
 * uses, and its state. **Uninstall** is offered to anyone who can import (it is the
 * inverse of an install); the server removes only resources no other installation uses
 * and the tenant has not modified, and keeps the rest — the confirmation says so rather
 * than predicting which.
 */
import { useMemo, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { ExternalLink, Trash2 } from 'lucide-react';

import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import {
  DataGrid,
  useDataGrid,
  type DataGridColumnDef,
  type RowAction,
  type ServerAdapter,
} from '@/shared/components/ui/data-grid';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils';

import { useInstallations, useUninstall } from '../api/installations';
import type { Installation } from '../types';
import { EmptyCell } from './CatalogBadges';
import { JobStatusPill } from './JobStatusPill';

type Translate = (key: string, options?: Record<string, unknown>) => string;

export function InstallationsView() {
  const { t } = useI18n(['templates', 'common']);
  const navigate = useNavigate();
  const { data, isLoading, isError, refetch } = useInstallations();
  const uninstall = useUninstall();
  const [confirming, setConfirming] = useState<Installation | null>(null);

  const rows = useMemo(() => data ?? [], [data]);

  const server = useMemo<ServerAdapter<Installation>>(
    () => ({
      rows,
      isLoading,
      isFetchingNextPage: false,
      hasMore: false,
      isError,
      fetchNextPage: () => undefined,
      refetch: () => void refetch(),
    }),
    [rows, isLoading, isError, refetch]
  );

  const openJob = (installation: Installation) => {
    if (!installation.lastJobId) return;
    navigate({
      to: '/workflows/templates/imports/$jobId' as string,
      params: { jobId: installation.lastJobId } as Record<string, string>,
    });
  };

  const rowActions = useMemo<RowAction<Installation>[]>(
    () => [
      {
        id: 'open',
        label: t('templates:INSTALLATIONS_VIEW.OPEN_LAST_JOB'),
        icon: <ExternalLink size={16} />,
        onAction: openJob,
      },
      {
        id: 'uninstall',
        label: t('templates:INSTALLATIONS_VIEW.UNINSTALL'),
        icon: <Trash2 size={16} />,
        onAction: (installation: Installation) => setConfirming(installation),
      },
    ],
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [t, navigate]
  );

  const columns = useMemo(() => buildColumns(t), [t]);

  const controller = useDataGrid<Installation>({
    gridId: 'templates-installations',
    columns,
    getRowId: (installation) => installation.installation,
    server,
    features: { sorting: false },
    rowActions,
    rowActionsVariant: 'menu',
    stateRenderers: {
      empty: (
        <div className="flex flex-col items-center gap-1 py-10 text-center">
          <p className="text-text text-sm font-medium">
            {t('templates:INSTALLATIONS_VIEW.EMPTY_TITLE')}
          </p>
          <p className="text-text-secondary text-sm">
            {t('templates:INSTALLATIONS_VIEW.EMPTY_BODY')}
          </p>
        </div>
      ),
    },
    'aria-label': t('templates:INSTALLATIONS_VIEW.TABLE_CAPTION'),
  });

  const onConfirm = () => {
    if (!confirming) return;
    uninstall.mutate(
      { plane: confirming.plane, entryId: confirming.entryId },
      {
        onSuccess: (job) => {
          setConfirming(null);
          if (job.jobId) {
            navigate({
              to: '/workflows/templates/imports/$jobId' as string,
              params: { jobId: job.jobId } as Record<string, string>,
            });
          }
        },
      }
    );
  };

  return (
    <div className="space-y-4">
      <div className={surfaceClasses('card')}>
        <DataGrid controller={controller} />
      </div>

      <Dialog
        isOpen={confirming !== null}
        onClose={() => setConfirming(null)}
        size="md"
        aria-label={t('templates:INSTALLATIONS_VIEW.CONFIRM_TITLE', {
          entry: confirming?.entryId ?? '',
        })}
      >
        <div className="flex flex-col gap-4">
          <header className="flex flex-col gap-1">
            <h2 className="text-text text-base font-semibold">
              {t('templates:INSTALLATIONS_VIEW.CONFIRM_TITLE', {
                entry: confirming?.entryId ?? '',
              })}
            </h2>
            <p className="text-text-secondary text-sm">
              {t('templates:INSTALLATIONS_VIEW.CONFIRM_INTRO')}
            </p>
          </header>
          <ul className="text-text-secondary flex list-disc flex-col gap-1 pl-5 text-sm">
            <li>{t('templates:INSTALLATIONS_VIEW.CONFIRM_SHARED')}</li>
            <li>{t('templates:INSTALLATIONS_VIEW.CONFIRM_MODIFIED')}</li>
          </ul>
          {uninstall.isError && (
            <p role="alert" className="text-sm" style={{ color: 'var(--tier-danger-ink)' }}>
              {uninstall.error instanceof Error
                ? uninstall.error.message
                : t('templates:INSTALLATIONS_VIEW.FAILED')}
            </p>
          )}
          <footer className="flex justify-end gap-2">
            <Button autoFocus size="sm" variant="secondary" onPress={() => setConfirming(null)}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button size="sm" variant="danger" isDisabled={uninstall.isPending} onPress={onConfirm}>
              {t('templates:INSTALLATIONS_VIEW.CONFIRM')}
            </Button>
          </footer>
        </div>
      </Dialog>
    </div>
  );
}

function buildColumns(t: Translate): DataGridColumnDef<Installation>[] {
  return [
    {
      id: 'entry',
      header: t('templates:INSTALLATIONS_VIEW.COLUMNS.ENTRY'),
      cell: ({ row }) => (
        <div className="min-w-0">
          <span className="font-mono text-xs">
            {row.original.entryId}@{row.original.version}
          </span>
          <span className="text-text-secondary block text-xs">
            {t(`templates:IMPORTS_VIEW.PLANE.${row.original.plane.toUpperCase()}`, {
              defaultValue: row.original.plane,
            })}
            {row.original.systemInstalled && (
              <span className="ml-1">{t('templates:INSTALLATIONS_VIEW.SYSTEM_INSTALLED')}</span>
            )}
          </span>
        </div>
      ),
      meta: { width: 300 },
    },
    {
      id: 'state',
      header: t('templates:INSTALLATIONS_VIEW.COLUMNS.STATE'),
      cell: ({ row }) => <JobStatusPill state={row.original.state} level="job" />,
    },
    {
      id: 'resources',
      header: t('templates:INSTALLATIONS_VIEW.COLUMNS.RESOURCES'),
      cell: ({ row }) => (
        <span className="text-sm tabular-nums">{row.original.liveResourceCount}</span>
      ),
    },
    {
      id: 'installedAt',
      header: t('templates:INSTALLATIONS_VIEW.COLUMNS.INSTALLED'),
      cell: ({ row }) =>
        row.original.lastImportedAt ? (
          <span className="text-text-secondary text-sm whitespace-nowrap">
            {formatDateTime(row.original.lastImportedAt)}
          </span>
        ) : (
          <EmptyCell />
        ),
    },
    {
      id: '__actions',
      header: '',
      cell: () => null,
      meta: { align: 'right', ariaLabel: t('templates:IMPORTS_VIEW.COLUMNS.ACTIONS') },
    },
  ];
}

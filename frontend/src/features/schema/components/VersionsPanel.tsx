/**
 * A block's versions: one row per major, showing that major's live version.
 *
 * A minor or patch replaces the live row of its major and leaves the old row `superseded`;
 * those rows are history and show only when the major is expanded. Deprecate withdraws a
 * major from new use while it still resolves; archive ends it. Archive shows what depends on
 * the major first, and archiving the block's last live major needs the namespace typed in,
 * because nothing resolves afterwards and writes to the namespace are refused (`SCHEMA-073`).
 */

import { useMemo, useState } from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';

import { useI18n } from '@/i18n';
import {
  Button,
  Chip,
  Dialog,
  Input,
  Spinner,
  Surface,
  toast,
} from '@/shared/components/ui/primitives';

import {
  SCHEMA_ERRORS,
  schemaErrorCode,
  schemaErrorMessage,
  useArchiveBlockVersion,
  useBlockImpact,
  useDeprecateBlockVersion,
} from '../api';
import type { BlockVersion, SchemaBlock, VersionStatus } from '../types';
import { groupByMajor } from '../versions';
import { ImpactList } from './PublishDialog';

const STATUS_VARIANT: Record<VersionStatus, 'default' | 'success' | 'warning'> = {
  draft: 'default',
  active: 'success',
  superseded: 'default',
  deprecated: 'warning',
  archived: 'default',
};

interface VersionsPanelProps {
  block: SchemaBlock;
  versions: BlockVersion[];
  isLoading: boolean;
  canDeprecate: boolean;
  canArchive: boolean;
}

export function VersionsPanel({
  block,
  versions,
  isLoading,
  canDeprecate,
  canArchive,
}: VersionsPanelProps) {
  const { t } = useI18n(['schema', 'common']);
  const rows = useMemo(() => groupByMajor(versions), [versions]);
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [archiving, setArchiving] = useState<number | null>(null);
  const deprecate = useDeprecateBlockVersion(block.blockId);

  const liveMajors = rows.filter(
    (row) => row.current.status === 'active' || row.current.status === 'deprecated'
  );

  if (isLoading) return <Spinner size="sm" />;
  if (rows.length === 0) {
    return (
      <div className="py-10 text-center">
        <p className="text-text-secondary">{t('MAJORS.NO_MAJORS')}</p>
        <p className="mt-1 text-xs text-text-secondary">{t('MAJORS.NO_MAJORS_HINT')}</p>
      </div>
    );
  }

  const toggle = (major: number) =>
    setExpanded((previous) => {
      const next = new Set(previous);
      if (next.has(major)) next.delete(major);
      else next.add(major);
      return next;
    });

  return (
    <Surface variant="card" className="p-2">
      <table className="w-full text-sm" aria-label={t('MAJORS.ARIA_LABEL')}>
        <thead>
          <tr className="text-left text-xs text-text-secondary">
            <th className="w-8 py-2" aria-label={t('MAJORS.COLUMNS.HISTORY')} />
            <th className="py-2 font-medium">{t('MAJORS.COLUMNS.MAJOR')}</th>
            <th className="py-2 font-medium">{t('MAJORS.COLUMNS.STATUS')}</th>
            <th className="py-2 font-medium">{t('MAJORS.COLUMNS.FIELDS')}</th>
            <th className="py-2 font-medium">{t('MAJORS.COLUMNS.PUBLISHED')}</th>
            <th className="py-2 text-right font-medium">{t('MAJORS.COLUMNS.ACTIONS')}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const open = expanded.has(row.major);
            return [
              <tr key={`major-${row.major}`} className="border-t border-border">
                <td className="py-2">
                  {row.history.length > 0 && (
                    <Button
                      variant="ghost"
                      size="sm"
                      aria-expanded={open}
                      aria-label={t(open ? 'MAJORS.HIDE_HISTORY' : 'MAJORS.SHOW_HISTORY', {
                        major: row.major,
                      })}
                      onPress={() => toggle(row.major)}
                    >
                      {open ? (
                        <ChevronDown className="h-4 w-4" aria-hidden="true" />
                      ) : (
                        <ChevronRight className="h-4 w-4" aria-hidden="true" />
                      )}
                    </Button>
                  )}
                </td>
                <VersionCells version={row.current} />
                <td className="py-2 text-right">
                  <div className="flex justify-end gap-1">
                    {row.current.status === 'active' && canDeprecate && (
                      <Button
                        variant="ghost"
                        size="sm"
                        isDisabled={deprecate.isPending}
                        onPress={() =>
                          deprecate.mutate(
                            { major: row.major },
                            {
                              onSuccess: () =>
                                toast.success(t('MAJORS.DEPRECATE_OK', { major: row.major })),
                              onError: (error) =>
                                toast.error(
                                  schemaErrorMessage(error, t('MAJORS.DEPRECATE_FAILED'))
                                ),
                            }
                          )
                        }
                      >
                        {t('MAJORS.DEPRECATE_MAJOR', { major: row.major })}
                      </Button>
                    )}
                    {row.current.status === 'deprecated' && canArchive && (
                      <Button variant="danger" size="sm" onPress={() => setArchiving(row.major)}>
                        {t('MAJORS.ARCHIVE_MAJOR', { major: row.major })}
                      </Button>
                    )}
                  </div>
                </td>
              </tr>,
              ...(open
                ? row.history.map((version) => (
                    <tr
                      key={`row-${version.version}`}
                      className="bg-surface/40 text-text-secondary"
                    >
                      <td />
                      <VersionCells version={version} />
                      <td />
                    </tr>
                  ))
                : []),
            ];
          })}
        </tbody>
      </table>

      <ArchiveDialog
        block={block}
        major={archiving}
        isLast={archiving !== null && liveMajors.length === 1 && liveMajors[0].major === archiving}
        onClose={() => setArchiving(null)}
      />
    </Surface>
  );
}

function VersionCells({ version }: { version: BlockVersion }) {
  const { t } = useI18n(['schema', 'common']);
  const names = version.fields?.map((reference) => reference.name).join(', ') ?? '';
  return (
    <>
      <td className="py-2 font-mono text-sm text-text">
        {t('MAJORS.VERSION_LABEL', { version: version.version ?? '' })}
      </td>
      <td className="py-2">
        <Chip size="sm" variant={STATUS_VARIANT[version.status] ?? 'default'}>
          {t(`MAJORS.STATUS_${version.status.toUpperCase()}`)}
        </Chip>
      </td>
      <td className="max-w-[20rem] truncate py-2 font-mono text-xs" title={names}>
        {names || '—'}
      </td>
      <td className="py-2 text-xs">
        {version.publishedAt ? new Date(version.publishedAt).toLocaleString() : '—'}
      </td>
    </>
  );
}

function ArchiveDialog({
  block,
  major,
  isLast,
  onClose,
}: {
  block: SchemaBlock;
  major: number | null;
  isLast: boolean;
  onClose: () => void;
}) {
  const { t } = useI18n(['schema', 'common']);
  const archive = useArchiveBlockVersion(block.blockId);
  const impact = useBlockImpact(block.blockId, major ?? undefined, major !== null);
  const [typed, setTyped] = useState('');
  // The server is the authority on "last": a 409 SCHEMA-073 turns the typed confirm on even
  // when the list read here said another major was still live.
  const [serverSaysLast, setServerSaysLast] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const needsConfirm = isLast || serverSaysLast;
  const confirmed = !needsConfirm || typed.trim() === block.namespace;

  const close = () => {
    setTyped('');
    setServerSaysLast(false);
    setError(null);
    onClose();
  };

  const run = () => {
    if (major === null) return;
    setError(null);
    archive.mutate(
      { major, confirm: needsConfirm },
      {
        onSuccess: () => {
          toast.success(t('MAJORS.ARCHIVE_OK', { major }));
          close();
        },
        onError: (failure) => {
          if (schemaErrorCode(failure) === SCHEMA_ERRORS.LAST_LIVE_MAJOR) {
            setServerSaysLast(true);
          }
          setError(schemaErrorMessage(failure, t('MAJORS.ARCHIVE_FAILED')));
        },
      }
    );
  };

  const title = needsConfirm
    ? t('MAJORS.ARCHIVE_LAST_TITLE', { major: major ?? 0 })
    : t('MAJORS.ARCHIVE_TITLE', { major: major ?? 0 });

  return (
    <Dialog isOpen={major !== null} onClose={close} size="md" aria-label={title}>
      <h2 className="text-lg font-semibold text-text">{title}</h2>
      <p className="mt-1 text-sm text-text-secondary">
        {needsConfirm ? t('MAJORS.ARCHIVE_LAST_DESC') : t('MAJORS.ARCHIVE_DESC')}
      </p>
      <section className="mt-4" aria-label={t('MAJORS.IMPACT_TITLE')}>
        <h3 className="mb-1 text-sm font-semibold text-text">{t('MAJORS.IMPACT_TITLE')}</h3>
        {impact.isLoading ? (
          <Spinner size="sm" />
        ) : impact.data ? (
          <ImpactList impact={impact.data} />
        ) : (
          <p className="text-xs text-text-secondary">{t('MAJORS.IMPACT_UNAVAILABLE')}</p>
        )}
      </section>
      {needsConfirm && (
        <div className="mt-4">
          <Input
            label={t('MAJORS.ARCHIVE_TYPE_NAMESPACE', { namespace: block.namespace })}
            value={typed}
            onChange={setTyped}
            autoFocus
          />
        </div>
      )}
      {error && (
        <p className="mt-3 rounded-md bg-danger/10 px-3 py-2 text-sm text-danger" role="alert">
          {error}
        </p>
      )}
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={close}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="danger" onPress={run} isDisabled={!confirmed || archive.isPending}>
          {t('MAJORS.ARCHIVE')}
        </Button>
      </div>
    </Dialog>
  );
}

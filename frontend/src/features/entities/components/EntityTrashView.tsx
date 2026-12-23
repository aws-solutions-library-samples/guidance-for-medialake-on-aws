/**
 * Trash — the entities list's `?view=trash`.
 *
 * Soonest purge first (the server's order). Each row shows name, type, who deleted
 * it, when, and "purges in N days" with a warning under three days; an entry being
 * purged reads "Deleting…" with its actions disabled. Multi-select Restore and, with
 * `entities:purge`, Delete permanently; Empty trash previews the count and asks to
 * confirm. A partial failure names the entities it affected.
 *
 * The name search is the server's (`GET /entities/trash?q=`, debounced), because Trash
 * pages by cursor and a client filter would miss matches on pages not yet loaded. The
 * type filter narrows the loaded rows client-side.
 */

import { useEffect, useMemo, useState } from 'react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { AlertTriangle, Clock } from 'lucide-react';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { confirm, prompt } from '@/shared/components/feedback';
import { Button, Checkbox, Spinner, toast } from '@/shared/components/ui/primitives';
import { formatDate, formatDateTime } from '@/shared/utils';
import {
  ENTITY_LIFECYCLE_ERRORS,
  errorCode,
  useEmptyTrash,
  useEmptyTrashPreview,
  useEntityTrash,
  isPurgeStalled,
  usePurgeEntities,
  usePurgeJob,
  useRestoreEntities,
  type TrashActionOutcome,
} from '../api/lifecycle';
import { daysUntil, filterTrash, isPurgeSoon, sortByPurge } from '../model/activityModel';
import { usePersonName } from '../api/people';
import { useAuthUser } from '@/features/auth';
import type { Entity } from '../types';

export interface EntityTrashViewProps {
  /** Entity types selected in the list's filters; empty means all. */
  entityTypes: readonly string[];
  /** The list's search text; sent to the server (debounced) as the name search. */
  search: string;
  typeLabel: (entityTypeId: string) => string;
}

/** Wait for a pause in typing before asking the server; the first value applies at once. */
export const TRASH_SEARCH_DEBOUNCE_MS = 300;

export function EntityTrashView({ entityTypes, search, typeLabel }: EntityTrashViewProps) {
  const { t } = useI18n(['entities', 'common']);
  const { can } = usePermission();
  const canPurge = can('purge', 'Entity');
  const [debouncedSearch, setDebouncedSearch] = useState(search.trim());
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedSearch(search.trim()), TRASH_SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [search]);
  const trash = useEntityTrash({ q: debouncedSearch });
  const restore = useRestoreEntities();
  const purge = usePurgeEntities();
  const preview = useEmptyTrashPreview();
  const empty = useEmptyTrash();
  const [selected, setSelected] = useState<Set<string>>(new Set());

  const all = useMemo(() => (trash.data?.pages ?? []).flatMap((p) => p.items), [trash.data]);
  // Soonest purge first: the server's order, re-asserted here so a late page cannot reorder it.
  const rows = useMemo(() => sortByPurge(filterTrash(all, entityTypes, '')), [all, entityTypes]);
  // The last multi-select action's failures, kept on screen (a toast would be gone).
  const [failures, setFailures] = useState<
    { entityId: string; name: string; cause: string; action: 'restore' | 'purge' }[]
  >([]);
  const actionable = rows.filter((r) => r.status === 'deleted');
  const chosen = actionable.filter((r) => selected.has(r.id));
  const busy = restore.isPending || purge.isPending || preview.isPending || empty.isPending;

  const toggle = (id: string, on: boolean) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });

  const report = (
    outcomes: TrashActionOutcome[],
    okKey: string,
    failKey: string,
    action: 'restore' | 'purge'
  ) => {
    const failed = outcomes.filter((o) => !o.ok);
    const done = outcomes.length - failed.length;
    if (done) toast.success(t(okKey, { count: done }));
    if (failed.length) toast.error(t(failKey, { count: failed.length }));
    setFailures(
      failed.map((f) => ({
        entityId: f.entityId,
        name: all.find((e) => e.id === f.entityId)?.name || f.entityId,
        cause: f.code ?? f.message ?? '',
        action,
      }))
    );
    setSelected(new Set(failed.map((f) => f.entityId)));
  };

  const onRestore = async () => {
    report(
      await restore.mutateAsync(chosen.map((e) => e.id)),
      'TRASH.RESTORED',
      'TRASH.RESTORE_FAILED',
      'restore'
    );
  };

  const onPurge = async () => {
    if (chosen.length === 1) {
      const [entity] = chosen;
      const typed = await prompt({
        title: t('TRASH.PURGE_TITLE'),
        message: t('TRASH.PURGE_CONFIRM_ONE', { name: entity.name }),
        // A hint, not the name itself: a pre-filled-looking name read as already typed.
        placeholder: t('TRASH.PURGE_NAME_PLACEHOLDER'),
        confirmLabel: t('TRASH.PURGE'),
        tone: 'danger',
      });
      if (typed === null) return;
      if (typed.trim() !== entity.name.trim()) {
        toast.error(t('TRASH.PURGE_NAME_MISMATCH'));
        return;
      }
    } else {
      // Several at once: type the number, so one stray click cannot delete a selection.
      const typed = await prompt({
        title: t('TRASH.PURGE_TITLE'),
        message: t('TRASH.PURGE_CONFIRM_MANY', {
          count: chosen.length,
          names: chosen.map((e) => e.name).join(', '),
        }),
        placeholder: t('TRASH.PURGE_COUNT_PLACEHOLDER'),
        confirmLabel: t('TRASH.PURGE'),
        tone: 'danger',
      });
      if (typed === null) return;
      if (typed.trim() !== String(chosen.length)) {
        toast.error(t('TRASH.PURGE_COUNT_MISMATCH'));
        return;
      }
    }
    report(
      await purge.mutateAsync(chosen.map((e) => e.id)),
      'TRASH.PURGE_STARTED',
      'TRASH.PURGE_FAILED',
      'purge'
    );
  };

  const onEmpty = async () => {
    let found: Awaited<ReturnType<typeof preview.mutateAsync>>;
    try {
      found = await preview.mutateAsync();
    } catch {
      toast.error(t('TRASH.EMPTY_FAILED'));
      return;
    }
    if (!found.count || !found.token) {
      toast.success(t('TRASH.EMPTY'));
      return;
    }
    // The time the preview counted Trash: entries trashed after it are not included.
    const asOfDate = found.asOf ? new Date(found.asOf) : new Date();
    const asOf = formatDateTime(Number.isNaN(asOfDate.getTime()) ? new Date() : asOfDate);
    const ok = await confirm({
      title: t('TRASH.EMPTY_TITLE'),
      message: t('TRASH.EMPTY_CONFIRM', { count: found.count, asOf }),
      tone: 'danger',
      confirmLabel: t('TRASH.EMPTY_ACTION'),
    });
    if (!ok) return;
    try {
      const result = await empty.mutateAsync(found.token);
      toast.success(t('TRASH.EMPTY_STARTED', { count: result.count }));
    } catch (error) {
      toast.error(
        errorCode(error) === ENTITY_LIFECYCLE_ERRORS.TRASH_CHANGED
          ? t('TRASH.EMPTY_CHANGED')
          : t('TRASH.EMPTY_FAILED')
      );
    }
  };

  if (trash.isPending) return <Spinner size="md" />;
  if (trash.isError) {
    return (
      <div role="alert" className="space-y-2 py-8 text-center">
        <p>{t('TRASH.LOAD_FAILED')}</p>
        <Button size="sm" variant="secondary" onPress={() => void trash.refetch()}>
          {t('common:ACTIONS.RETRY')}
        </Button>
      </div>
    );
  }

  return (
    <section aria-label={t('TRASH.TITLE')} className="space-y-3" data-testid="entity-trash-view">
      <div
        className="flex flex-wrap items-center gap-2"
        role="toolbar"
        aria-label={t('TRASH.TITLE')}
      >
        <Button
          size="sm"
          variant="secondary"
          isDisabled={!chosen.length || busy}
          onPress={() => void onRestore()}
          data-testid="trash-restore"
        >
          {t('TRASH.RESTORE_SELECTED', { count: chosen.length })}
        </Button>
        {canPurge ? (
          <>
            <Button
              size="sm"
              // Solid red only when it can act; at half opacity red still read as enabled.
              variant={chosen.length && !busy ? 'danger' : 'outline'}
              isDisabled={!chosen.length || busy}
              onPress={() => void onPurge()}
              data-testid="trash-purge"
            >
              {t('TRASH.PURGE_SELECTED', { count: chosen.length })}
            </Button>
            <Button
              size="sm"
              variant="ghost"
              isDisabled={!all.length || busy}
              onPress={() => void onEmpty()}
              data-testid="trash-empty"
              className="ml-auto"
            >
              {t('TRASH.EMPTY_ACTION')}
            </Button>
          </>
        ) : null}
      </div>

      {failures.length ? (
        <div
          role="alert"
          className="rounded-lg border border-status-error-border bg-status-error-bg p-3 text-sm text-status-error-text"
          data-testid="trash-failures"
        >
          <p className="font-semibold">
            {t(failures[0].action === 'restore' ? 'TRASH.RESTORE_FAILED' : 'TRASH.PURGE_FAILED', {
              count: failures.length,
            })}
          </p>
          <ul className="mt-1 list-disc pl-5">
            {failures.map((f) => (
              <li key={f.entityId} data-testid="trash-failure">
                <strong>{f.name}</strong>
                {f.cause ? ` · ${f.cause}` : ''}
              </li>
            ))}
          </ul>
          <Button size="sm" variant="ghost" onPress={() => setFailures([])}>
            {t('TRASH.DISMISS')}
          </Button>
        </div>
      ) : null}

      {rows.length === 0 ? (
        <p className="py-12 text-center text-text-secondary" data-testid="trash-empty-state">
          {t('TRASH.EMPTY')}
        </p>
      ) : (
        // Scrolls sideways on a narrow screen: at phone width the later columns ran off
        // the edge with no way to reach them.
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <caption className="sr-only">{t('TRASH.SUBTITLE')}</caption>
            <thead className="text-left text-xs text-text-tertiary">
              <tr>
                <th className="w-8 py-1">
                  <Checkbox
                    aria-label={t('TRASH.SELECT_ALL')}
                    isSelected={chosen.length > 0 && chosen.length === actionable.length}
                    isIndeterminate={chosen.length > 0 && chosen.length < actionable.length}
                    onChange={(on) =>
                      setSelected(on ? new Set(actionable.map((e) => e.id)) : new Set())
                    }
                  />
                </th>
                <th className="py-1">{t('TRASH.COLUMN_NAME')}</th>
                <th className="py-1">{t('TRASH.COLUMN_TYPE')}</th>
                <th className="py-1">{t('TRASH.COLUMN_DELETED')}</th>
                <th className="py-1">{t('TRASH.COLUMN_DELETED_BY')}</th>
                <th className="py-1">{t('TRASH.COLUMN_PURGES')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((entity) => (
                <TrashRow
                  key={entity.id}
                  entity={entity}
                  typeLabel={typeLabel(entity.entityTypeId)}
                  canPurge={canPurge}
                  selected={selected.has(entity.id)}
                  onSelect={(on) => toggle(entity.id, on)}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {trash.hasNextPage ? (
        <Button size="sm" variant="ghost" onPress={() => void trash.fetchNextPage()}>
          {t('TRASH.LOAD_MORE')}
        </Button>
      ) : null}
    </section>
  );
}

function TrashRow({
  entity,
  typeLabel,
  canPurge,
  selected,
  onSelect,
}: {
  entity: Entity;
  typeLabel: string;
  canPurge: boolean;
  selected: boolean;
  onSelect: (on: boolean) => void;
}) {
  const { t } = useI18n('entities');
  const resolvePerson = usePersonName();
  const me = useAuthUser()?.id;
  const purging = entity.status === 'purging';
  const deleter = entity.deletedBy ? resolvePerson(entity.deletedBy) : undefined;
  // A caller who may not list users (an editor) gets no names: say who in general terms
  // rather than leave the cell blank.
  const deletedBy = !entity.deletedBy
    ? ''
    : entity.deletedBy === me
      ? t('ACTIVITY.ACTOR_YOU')
      : deleter === ''
        ? t('ACTIVITY.ACTOR_FORMER_USER')
        : deleter || t('ACTIVITY.ACTOR_PERSON');
  const days = daysUntil(entity.purgeAt);
  const soon = days !== null && isPurgeSoon(entity.purgeAt);
  // Admins (entities:purge) see a stuck purge, with the job id; others see nothing more.
  const job = usePurgeJob(entity.id, { enabled: purging && canPurge });
  const stalled =
    purging && canPurge && job.data ? isPurgeStalled(job.data, job.dataUpdatedAt) : false;
  return (
    <tr
      className="border-t border-[var(--surface-border)]"
      data-testid="trash-row"
      data-purging={purging}
    >
      <td className="py-1.5">
        <Checkbox
          aria-label={t('TRASH.SELECT_ONE', { name: entity.name })}
          isSelected={selected}
          isDisabled={purging}
          onChange={onSelect}
        />
      </td>
      <td className="py-1.5">
        <Link
          to="/metadata/entities/$entityId"
          params={{ entityId: entity.id }}
          className="hover:underline"
        >
          {entity.name}
        </Link>
      </td>
      <td className="py-1.5 text-text-secondary">{typeLabel}</td>
      <td className="py-1.5 text-text-secondary">
        {entity.deletedAt ? formatDate(entity.deletedAt) : ''}
      </td>
      <td className="py-1.5 text-text-secondary" data-testid="trash-deleted-by">
        {deletedBy}
      </td>
      <td className="py-1.5">
        {purging ? (
          <span className="text-text-secondary">
            {t('TRASH.DELETING')}
            {stalled && job.data ? (
              <span
                className="mt-0.5 block text-xs font-semibold text-status-error-text"
                role="status"
                data-testid="trash-purge-stalled"
              >
                {t('TRASH.PURGE_STALLED', {
                  since: job.data.updatedAt ? formatDateTime(job.data.updatedAt) : '',
                  id: job.data.entityId,
                  done: job.data.completedSteps.length,
                })}
              </span>
            ) : null}
          </span>
        ) : days === null ? null : (
          <span
            className={
              soon
                ? 'inline-flex items-center gap-1 text-status-warning-text'
                : 'inline-flex items-center gap-1'
            }
            data-testid={soon ? 'trash-purge-soon' : undefined}
          >
            {soon ? (
              <AlertTriangle aria-hidden="true" className="size-3.5" />
            ) : (
              <Clock aria-hidden="true" className="size-3.5" />
            )}
            {soon ? t('TRASH.PURGES_SOON', { count: days }) : t('TRASH.PURGES_IN', { count: days })}
          </span>
        )}
      </td>
    </tr>
  );
}

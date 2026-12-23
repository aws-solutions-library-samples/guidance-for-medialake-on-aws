/**
 * `EntityVersionHistoryPanel` — the namespace version history and two-version diff.
 *
 * **A SIDE PANEL, not a modal**. `SlidePanel` is the shared
 * platform surface and is reused as-is.
 *
 * **Exactly ONE per page.** `EntityViewRoute` owns it and hoists the `{namespace,
 * activeVersion}` state; sections reach it through `ViewSurfaceContext`. Two
 * metadata sections on one page therefore cannot open two panels — the topology
 * `AssetMetadataTab` already proves on the asset side.
 *
 * `VersionHistoryPanel.tsx` in asset-detail is the anatomy reference, with two
 * deliberate divergences:
 *
 * 1. **`authorLabel` is not reused.** It reads snake_case (`v.model_id`,
 *    `v.created_by_run_id`, `v.created_by`) because that is the ASSET route's wire
 *    shape; the entity route's payload is camelCased by `json_response`, so copying
 *    it verbatim would print "unknown" for every author. `versionAuthorLabel` in
 *    `metadataSectionModel.ts` reads the entity shape.
 * 2. **The rows are sorted here.** `GET …/{ns}/versions` returns ASCENDING order
 *    (`list_meta_versions` sorts by version), so rendering the array verbatim would
 *    put v1 at the top — the opposite of the newest-first review anatomy.
 *
 * ## Three gates, none of them faked
 *
 * - **The diff is grant-gated.** It carries field VALUES, so a plain reader
 *   gets a **403** — a designed explanatory state, not an error. The version LIST is
 *   still readable, and the panel says so.
 * - **Promote and rollback are DISTINCT grants** and gate independently.
 * - **Four-eyes cannot be pre-disabled.** `requireDistinctPromoter` is resolved from
 *   the namespace CONFIG server-side and is not on `MetadataNamespaceRecord`, so the
 *   client has nothing to read. Its 403 message is surfaced VERBATIM after the fact.
 */

import { useId, useMemo, useState } from 'react';
import { clsx } from 'clsx';
import { ArrowRight } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useEffectiveEditability } from '@/shared/api/capabilities';
import { SlidePanel } from '@/shared/components/SlidePanel';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { formatDate } from '@/shared/utils';
import { logger } from '@/utils/logger';
// See `MetadataCard` for why this stays where it is rather than moving.
import {
  forbiddenMessage,
  isForbidden,
} from '@/features/asset-detail/components/panels/asset-metadata/metadata-edit-model';
import {
  useEntityMetadataDiff,
  useEntityNamespaceVersions,
  usePromoteEntityMetadataVersion,
  useRollbackEntityMetadataVersion,
  type EntityMetadataDiffChange,
} from '../../api';
import { formatMetadataValue } from '../../components/entity-metadata-model';
import { versionAuthorLabel, versionsNewestFirst } from './metadataSectionModel';
import { usePersonName } from '../../api/people';
import { VersionPrompt, VersionWriter } from './VersionWriter';

/** Explicit map rather than an interpolated key, so every string is greppable. */
const DIFF_KIND_KEY: Record<EntityMetadataDiffChange['change'], string> = {
  added: 'VIEW_RENDERER.DIFF_KIND_ADDED',
  removed: 'VIEW_RENDERER.DIFF_KIND_REMOVED',
  modified: 'VIEW_RENDERER.DIFF_KIND_MODIFIED',
};

const DIFF_KIND_TONE: Record<EntityMetadataDiffChange['change'], string> = {
  added: 'bg-status-success-bg text-status-success-text',
  removed: 'bg-status-error-bg text-status-error-text',
  modified: 'bg-status-warning-bg text-status-warning-text',
};

export interface EntityVersionHistoryPanelProps {
  entityId: string;
  /** The namespace to show history for. `null` → the panel is closed. */
  namespace: string | null;
  /** The production version the calling card was showing. */
  activeVersion: number | null;
  onClose: () => void;
}

/**
 * The controlled wrapper. It renders NOTHING while closed — deliberately, rather
 * than rendering a hidden panel whose hooks still run: the capabilities document is
 * a real network read, and a page nobody has opened a panel on must not issue it
 * (`EntityViewRoute.parallel.test.tsx` pins the page-open read set exactly, and
 * would have caught this as a fourth page-open read).
 */
export function EntityVersionHistoryPanel({ namespace, ...rest }: EntityVersionHistoryPanelProps) {
  if (namespace === null) return null;
  // `key={namespace}` is load-bearing. Closing the panel
  // unmounts it, so Decision 3's "the selection cannot leak" holds for CLOSING —
  // but SWITCHING is the path that matters on a page with two governed namespaces
  // (the design system's Episode reference is one), and a `namespace` prop change at the same
  // position in the tree re-renders this component rather than remounting it. The
  // two-version `selected` state then survived into the new namespace and
  // immediately requested a diff for versions it does not have — confirmed:
  // `…/sch-rights/diff?from=1&to=2` on a chain whose only version is 7, answered
  // 404 and rendered as `DIFF_ERROR` under a phantom "v1 → v2" header. Keying on
  // the subject makes the reset structural instead of remembered.
  return <OpenVersionHistoryPanel key={namespace} namespace={namespace} {...rest} />;
}

function OpenVersionHistoryPanel({
  entityId,
  namespace,
  activeVersion,
  onClose,
}: EntityVersionHistoryPanelProps & { namespace: string }) {
  const { t } = useI18n('entities');

  /** Two-version selection. `from` is the older, `to` the newer. */
  const [selected, setSelected] = useState<number[]>([]);
  // One shared `aria-describedby` target for every row's grant-less marker — the
  // explanation is the same sentence for all of them, and a hover `title` alone is
  // unreachable without a pointer (review).
  const grantlessHintId = useId();

  const versionsQuery = useEntityNamespaceVersions(entityId, namespace);
  const rows = useMemo(() => versionsNewestFirst(versionsQuery.data), [versionsQuery.data]);

  // A human author is named from the directory, never shown as their id. Read only when
  // some row was written by a person; a workflow row names its pipeline instead.
  const hasHumanAuthor = rows.some((row) => !row.createdByRunId && Boolean(row.createdBy));
  const resolvePerson = usePersonName({ enabled: hasHumanAuthor });
  const personLabel = (id: string) => {
    const name = resolvePerson(id);
    return name === '' ? t('ACTIVITY.ACTOR_FORMER_USER') : (name ?? t('ACTIVITY.ACTOR_PERSON'));
  };

  const { canPromoteNamespace, canRollbackNamespace } = useEffectiveEditability();
  // Promote and rollback are DISTINCT grants and gate independently; the
  // grant-less marker shows only when the caller holds neither.
  const canPromote = canPromoteNamespace(namespace);
  const canRollback = canRollbackNamespace(namespace);
  const canRepoint = canPromote || canRollback;

  const [from, to] = useMemo<[number | null, number | null]>(() => {
    if (selected.length !== 2) return [null, null];
    const sorted = [...selected].sort((a, b) => a - b);
    return [sorted[0], sorted[1]];
  }, [selected]);

  const diff = useEntityMetadataDiff(entityId, namespace, from, to);
  const promote = usePromoteEntityMetadataVersion(entityId);
  const rollback = useRollbackEntityMetadataVersion(entityId);
  const repointBusy = promote.isPending || rollback.isPending;

  const toggleSelect = (version: number) => {
    setSelected((previous) => {
      if (previous.includes(version)) return previous.filter((entry) => entry !== version);
      // At most two; picking a third drops the oldest selection.
      return [...previous, version].slice(-2);
    });
  };

  // Closing unmounts this component AND the wrapper keys it on `namespace`, so the
  // selection resets by construction on both paths — closing and switching. See the
  // wrapper for why the second one needed saying.
  const closePanel = () => onClose();

  const runRepoint = (
    mutation: typeof promote | typeof rollback,
    version: number,
    successKey: string,
    failKey: string
  ) => {
    mutation.mutate(
      { namespace, version },
      {
        onSuccess: () => toast.success(t(successKey, { version })),
        onError: (error) => {
          logger.error('[EntityView] namespace repoint failed', { entityId, namespace, version });
          // `DistinctPromoterRequired` (four-eyes) arrives here, as a 403 carrying
          // its own message — surfaced verbatim, because it could not have been
          // pre-disabled.
          toast.error(isForbidden(error) ? forbiddenMessage(error, t(failKey)) : t(failKey));
        },
      }
    );
  };

  return (
    <SlidePanel
      isOpen
      onClose={closePanel}
      title={t('VIEW_RENDERER.HISTORY_TITLE')}
      subtitle={namespace}
      ariaLabel={t('VIEW_RENDERER.HISTORY_TITLE')}
    >
      <div className="flex flex-col gap-4 p-4" data-testid="entity-view-version-history">
        {versionsQuery.isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner size="md" label={t('VIEW_RENDERER.LOADING')} />
          </div>
        ) : null}

        {/* A FAILED read is not an empty chain. Both states arrive here with
            `rows.length === 0`, so without this branch a namespace whose history
            could not be read told the reader it has no history — a claim about the
            data made from a fact about the network (review). Ahead of the
            empty branch, and with a retry, because a read that failed is the one
            state a reader can do something about. */}
        {!versionsQuery.isLoading && versionsQuery.isError ? (
          <div className="flex flex-col items-start gap-2" data-testid="history-error">
            <p className="text-[12px] text-danger">{t('VIEW_RENDERER.HISTORY_LOAD_FAILED')}</p>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => void versionsQuery.refetch()}
              data-testid="history-retry"
              className="h-6 min-w-0 px-2 text-micro-1"
            >
              {t('common:ACTIONS.RETRY')}
            </Button>
          </div>
        ) : null}

        {!versionsQuery.isLoading && !versionsQuery.isError && rows.length === 0 ? (
          <p className="text-[12px] text-text-secondary" data-testid="history-empty">
            {t('VIEW_RENDERER.HISTORY_EMPTY')}
          </p>
        ) : null}

        {!versionsQuery.isLoading && !versionsQuery.isError && rows.length > 0 ? (
          <>
            <p className="text-micro-1 text-ev-micro-muted">
              {t('VIEW_RENDERER.HISTORY_SELECT_HINT')}
            </p>
            {/* The `title` above is for a pointer; this is the same explanation on a
                non-hover path. Declared once and shared, because every row's marker
                means the same thing. */}
            <span
              id={grantlessHintId}
              data-testid="history-repoint-grantless-hint"
              className="sr-only"
            >
              {t('VIEW_RENDERER.HISTORY_REPOINT_GRANTLESS_TOOLTIP')}
            </span>
            <ul className="flex flex-col gap-1.5" data-testid="history-version-list">
              {rows.map((version) => {
                const isSelected = selected.includes(version.version);
                const isActive = version.version === activeVersion;
                return (
                  <li key={version.version}>
                    <div
                      data-testid={`history-version-row-${version.version}`}
                      className={clsx(
                        'flex flex-col gap-1 rounded-lg border px-2.5 py-2',
                        isSelected
                          ? 'border-primary bg-[var(--surface-bg)]'
                          : 'border-[var(--surface-border)] bg-[var(--surface-bg)]'
                      )}
                    >
                      <div className="flex items-center gap-2">
                        <Button
                          variant="unstyled"
                          onPress={() => toggleSelect(version.version)}
                          aria-pressed={isSelected}
                          aria-label={t('VIEW_RENDERER.HISTORY_SELECT_VERSION', {
                            version: version.version,
                          })}
                          data-testid={`history-select-${version.version}`}
                          className="flex items-center gap-2 rounded-sm text-left"
                        >
                          <span className="font-mono text-[11px] font-bold text-text">
                            {t('VIEW_RENDERER.VERSION_LABEL', { version: version.version })}
                          </span>
                          {isActive ? (
                            <span
                              data-testid={`history-production-chip-${version.version}`}
                              className="inline-flex items-center rounded-full bg-status-success-bg px-1.5 py-0.5 text-micro-1 font-bold text-status-success-text"
                            >
                              {t('VIEW_RENDERER.HISTORY_PRODUCTION_CHIP')}
                            </span>
                          ) : null}
                          {version.origin ? (
                            <span className="inline-flex items-center rounded-full border border-[var(--surface-border)] px-1.5 py-0.5 text-micro-1 font-semibold text-ev-micro-muted">
                              {version.origin}
                            </span>
                          ) : null}
                        </Button>
                        {canRepoint && !isActive ? (
                          <span className="ml-auto flex items-center gap-1">
                            {canPromote ? (
                              <Button
                                variant="ghost"
                                size="sm"
                                isDisabled={repointBusy}
                                data-testid={`history-promote-${version.version}`}
                                onPress={() =>
                                  runRepoint(
                                    promote,
                                    version.version,
                                    'VIEW_RENDERER.METADATA_PROMOTED_TOAST',
                                    'VIEW_RENDERER.METADATA_PROMOTE_FAILED'
                                  )
                                }
                                className="h-6 min-w-0 px-2 text-micro-1"
                              >
                                {t('VIEW_RENDERER.HISTORY_PROMOTE')}
                              </Button>
                            ) : null}
                            {canRollback ? (
                              <Button
                                variant="ghost"
                                size="sm"
                                isDisabled={repointBusy}
                                data-testid={`history-rollback-${version.version}`}
                                onPress={() =>
                                  runRepoint(
                                    rollback,
                                    version.version,
                                    'VIEW_RENDERER.METADATA_ROLLED_BACK_TOAST',
                                    'VIEW_RENDERER.METADATA_ROLLBACK_FAILED'
                                  )
                                }
                                className="h-6 min-w-0 px-2 text-micro-1"
                              >
                                {t('VIEW_RENDERER.HISTORY_ROLLBACK')}
                              </Button>
                            ) : null}
                          </span>
                        ) : null}
                        {!canRepoint && !isActive ? (
                          <span
                            data-testid={`history-repoint-grantless-${version.version}`}
                            title={t('VIEW_RENDERER.HISTORY_REPOINT_GRANTLESS_TOOLTIP')}
                            aria-describedby={grantlessHintId}
                            className="ml-auto text-micro-1 text-ev-micro-muted"
                          >
                            {t('VIEW_RENDERER.HISTORY_REPOINT_GRANTLESS')}
                          </span>
                        ) : null}
                      </div>
                      <div className="flex items-center gap-2 text-micro-1 text-ev-micro-muted">
                        <VersionWriter
                          version={version}
                          fallback={versionAuthorLabel(version, {
                            unknownLabel: t('VIEW_RENDERER.METADATA_UNKNOWN_AUTHOR'),
                            runLabel: (ref) => t('VIEW_RENDERER.METADATA_WRITTEN_BY_RUN', { ref }),
                            personLabel,
                          })}
                          testIdPrefix={`history-writer-${version.version}`}
                        />
                        {/* Locale-aware and timezone-correct: a version row is audit
                            evidence, so it must read in the reader's own calendar. */}
                        {version.createdAt ? (
                          <span className="ml-auto">{formatDate(version.createdAt)}</span>
                        ) : null}
                      </div>
                      <VersionPrompt
                        version={version}
                        subtitle={`${namespace} · v${version.version}`}
                        testId={`history-generation-${version.version}`}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>

            {from !== null && to !== null ? (
              <div
                data-testid="history-diff"
                className="rounded-lg border border-[var(--surface-border)] bg-[var(--surface-bg)] p-3"
              >
                <div className="mb-2 flex items-center gap-1.5 text-[11px] font-semibold text-text">
                  <span className="font-mono">
                    {t('VIEW_RENDERER.VERSION_LABEL', { version: from })}
                  </span>
                  <ArrowRight aria-hidden="true" className="size-3 text-ev-micro-muted" />
                  <span className="font-mono">
                    {t('VIEW_RENDERER.VERSION_LABEL', { version: to })}
                  </span>
                </div>

                {diff.isLoading ? (
                  <div className="flex justify-center py-3">
                    <Spinner size="sm" label={t('VIEW_RENDERER.LOADING')} />
                  </div>
                ) : null}

                {/* A plain reader's 403 is a DESIGNED state, not a fault. */}
                {!diff.isLoading && diff.isError && isForbidden(diff.error) ? (
                  <p
                    className="text-[11px] text-text-secondary"
                    data-testid="history-diff-forbidden"
                  >
                    {t('VIEW_RENDERER.DIFF_FORBIDDEN')}
                  </p>
                ) : null}

                {!diff.isLoading && diff.isError && !isForbidden(diff.error) ? (
                  <p className="text-[11px] text-danger" data-testid="history-diff-error">
                    {t('VIEW_RENDERER.DIFF_ERROR')}
                  </p>
                ) : null}

                {!diff.isLoading && diff.data && diff.data.changes.length === 0 ? (
                  <p
                    className="text-[11px] text-text-secondary"
                    data-testid="history-diff-no-changes"
                  >
                    {t('VIEW_RENDERER.DIFF_NO_CHANGES')}
                  </p>
                ) : null}

                {!diff.isLoading && diff.data && diff.data.changes.length > 0 ? (
                  <table className="w-full text-micro-1" data-testid="history-diff-table">
                    <thead>
                      <tr className="text-left text-ev-micro-muted">
                        <th className="pb-1 font-semibold">{t('VIEW_RENDERER.DIFF_FIELD')}</th>
                        <th className="pb-1 font-semibold">{t('VIEW_RENDERER.DIFF_CHANGE')}</th>
                        <th className="pb-1 font-semibold">{t('VIEW_RENDERER.DIFF_VALUE')}</th>
                      </tr>
                    </thead>
                    <tbody className="align-top">
                      {diff.data.changes.map((change) => (
                        <tr
                          key={change.field}
                          className="border-t border-[var(--surface-border)]"
                          data-testid={`history-diff-row-${change.field}`}
                        >
                          <td className="py-1 pr-2 font-mono text-text-secondary">
                            {change.field}
                          </td>
                          <td className="py-1 pr-2">
                            <span
                              className={clsx(
                                'rounded-full px-1.5 py-0.5 font-bold',
                                DIFF_KIND_TONE[change.change]
                              )}
                            >
                              {t(DIFF_KIND_KEY[change.change])}
                            </span>
                          </td>
                          <td className="py-1 text-text-secondary">
                            {change.change === 'modified' ? (
                              <span className="flex flex-wrap items-center gap-1">
                                <span className="text-ev-micro-muted line-through">
                                  {formatMetadataValue(change.oldValue)}
                                </span>
                                <ArrowRight
                                  aria-hidden="true"
                                  className="size-2.5 text-ev-micro-muted"
                                />
                                <span>{formatMetadataValue(change.newValue)}</span>
                              </span>
                            ) : change.change === 'added' ? (
                              <span>{formatMetadataValue(change.newValue)}</span>
                            ) : (
                              <span className="text-ev-micro-muted line-through">
                                {formatMetadataValue(change.oldValue)}
                              </span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : null}
              </div>
            ) : null}
          </>
        ) : null}
      </div>
    </SlidePanel>
  );
}

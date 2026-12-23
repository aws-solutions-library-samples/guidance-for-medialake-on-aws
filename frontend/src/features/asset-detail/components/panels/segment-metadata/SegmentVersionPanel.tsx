/**
 * SegmentVersionPanel — a lane's pending versions, edit history and two-version diff.
 *
 * The segment sibling of `VersionHistoryPanel` (on the uniform plane)
 * on the chunk-keyed lane. A lane is a
 * moving thing: windows append to it while edits, promotes, restores and reverts
 * patch ranges of it. So the panel has two lists, both paged newest-first:
 *
 * 1. **Pending** — versions a gate held for review. Several producers may propose
 *    into one lane and promoting one does not clear the others, so each row offers
 *    promote and reject, and several can be promoted at once. A promote is a
 *    compare-and-swap on the rows the version was built on; one whose rows changed
 *    underneath is reported with the ranges, and the rest still apply.
 * 2. **History** — the applied edits (window appends are a separate, far longer
 *    list the panel does not show). Each row offers `revert` (a new version undoing
 *    what this one changed, in its range only) and `restore` (a new version setting
 *    its range back to the content at this version). Both are forward-only: history
 *    is never rewritten, and the lane keeps the windows written since.
 *
 * Two deliberate differences from the asset-whole panel:
 *
 * 1. **The diff is ID-level, not field-level.** What changed between two lane
 *    versions is *which segments* changed — the server returns `{added, removed,
 *    changed}` id lists. Rendering a field table here would invent a shape the API
 *    does not have.
 * 2. **There is no "roll back" to a version.** A live lane has no single version
 *    the whole lane is "at"; production is the sum of applied ranges. Restore is the
 *    honest form of it: this range, as it was at that version.
 *
 * Grants gate the actions exactly as they do on the asset-whole plane
 * (`canPromoteNamespace` for promote and reject, `canRollbackNamespace` for revert
 * and restore); a caller with neither sees an explanatory marker instead of
 * buttons, and the server stays the boundary.
 *
 * Provenance and lineage live here, per row, as on the asset-whole panel: each
 * version's own stamp behind its "Provenance & lineage" disclosure, and on the
 * version the lane was showing, the distinct sources of its rows. The lane keeps
 * a one-line attribution that opens this panel on that version, expanded.
 */

import { memo, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { modelLabels } from '@/shared/provenance/types';
import { SlidePanel } from '@/shared/components/SlidePanel';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { formatDate } from '@/shared/utils';
import { formatTimecode } from '@/shared/utils/format';
import { logger } from '@/utils/logger';
import {
  conflictRanges,
  usePromoteSegmentVersions,
  useRejectSegmentVersion,
  useRestoreSegmentRange,
  useRevertSegmentVersion,
  segmentsFromPages,
  useNamespaceSegments,
  useSegmentDiff,
  useSegmentPendingVersions,
  useSegmentVersions,
  type LaneRangeMs,
  type SegmentAlias,
  type SegmentVersionRecord,
} from '../../../api/segments';
import { useEffectiveEditability } from '@/shared/api/capabilities';
import { useUserLabels } from '@/shared/hooks/useUserLabels';
import { forbiddenMessage, isForbidden } from '../asset-metadata/metadata-edit-model';
import { LaneCompareView } from './LaneCompareView';
import { shortModelId } from '../asset-metadata/metadata-model';
import { useWorkflowWriter } from '../../../api/writer-label';
import { OpenRunLink } from '../asset-metadata/OpenRunLink';
import { GenerationSource } from '../../metadata/GenerationSource';
import { useAssetTimeFormat } from '../../../hooks/useAssetTimeFormat';
import { ProvenanceBadge, ProvenanceDisclosure } from '../../metadata/ProvenanceDisclosure';
import { VersionProvenanceDetails } from '../../metadata/VersionProvenanceDetails';
import {
  buildVersionProvenanceFacts,
  hasVersionProvenance,
  versionModels,
} from '../../metadata/versionProvenance';
import { LaneSegmentSources } from './LaneSegmentSources';
import { useSegmentSources, type SegmentSource } from './useSegmentSources';

export interface SegmentVersionPanelProps {
  assetId: string;
  /** The lane's namespace; `null` → panel closed. */
  namespace: string | null;
  /** The lane's display name, for the panel subtitle. */
  laneName?: string;
  /** The asset's other lanes, offered as "compare with" targets (A/B across lanes). */
  otherLanes?: Array<{ namespace: string; label: string }>;
  /**
   * The version to open on: brought into view with its provenance expanded.
   * `null` or absent opens on production (else the newest version).
   */
  focusVersion?: number | null;
  /**
   * The alias the lane was read through when the panel was opened. Its rows
   * supply the segment sources shown on that version's row; `null` shows none.
   */
  displayedAlias?: SegmentAlias | null;
  onClose: () => void;
}

/**
 * Who wrote a lane version, and from which prompt — the segment sibling of a
 * namespace history row.
 *
 * A pipeline-written version names its PIPELINE (resolved from the execution)
 * as a link to that run on the canvas with the writing step selected, then the
 * model, then the prompt — recorded on the version, or resolved from the run
 * graph when the prompt ran steps upstream of the writer. This used to be
 * `run #1a2b3c4d`: the tail of a node-run id that named nothing and linked
 * nowhere. A person's version names the person.
 */
export function SegmentVersionAuthor({
  version,
  subtitle,
  testIdPrefix = 'segment-version',
}: {
  version: SegmentVersionRecord;
  subtitle?: string;
  testIdPrefix?: string;
}) {
  const { t } = useI18n(['assets']);
  const { resolveUser } = useUserLabels();
  const isWorkflow = Boolean(version.createdByRunId || version.executionId);
  const writer = useWorkflowWriter(
    isWorkflow ? { executionId: version.executionId, createdByRunId: version.createdByRunId } : null
  );
  const runRef = (version.createdByRunId ?? version.executionId ?? '').slice(-8);
  // Projections of the version's stamp: the first model, by its name at write time.
  const modelId = version.modelId ?? modelLabels(version.provenance)[0] ?? undefined;

  // The METHOD that wrote the version (A/B) — what a reviewer comparing producers of
  // one lane reads first; the run, model and prompt follow.
  const producer = version.producerLabel ? (
    <span
      className="truncate font-semibold text-text-secondary"
      data-testid={`${testIdPrefix}-producer-${version.version}`}
    >
      {version.producerLabel}
    </span>
  ) : null;

  if (!isWorkflow) {
    return (
      <span className="flex min-w-0 flex-col gap-0.5">
        {producer}
        <span className="truncate">
          {version.createdBy
            ? resolveUser(version.createdBy)
            : t('DETAIL.SHELL.SEGMENTS.ACTOR_UNKNOWN')}
        </span>
      </span>
    );
  }
  return (
    <span className="flex min-w-0 flex-col gap-0.5">
      {producer}
      <span className="flex min-w-0 items-center gap-1">
        <OpenRunLink
          writer={writer}
          fallback={t('DETAIL.SHELL.METADATA.WRITTEN_BY_RUN', { ref: runRef })}
          stopPropagation
          data-testid={`${testIdPrefix}-run-${version.version}`}
        />
        {modelId && (
          <span className="truncate font-mono" title={modelId}>
            · {shortModelId(modelId)}
          </span>
        )}
      </span>
      <GenerationSource
        provenance={version.provenance}
        executionId={version.executionId}
        subtitle={subtitle}
        data-testid={`${testIdPrefix}-generation-${version.version}`}
      />
    </span>
  );
}

/** `00:10–01:00`; a whole-lane version has no range. */
function formatRange(
  range: LaneRangeMs | null | undefined,
  formatTime: (ms: number) => string = formatTimecode
): string | null {
  if (!range) return null;
  return `${formatTime(range.fromMs)}–${formatTime(range.toMs)}`;
}

/** The conflict ranges a 409 names, as one readable list. */
function formatRanges(
  ranges: LaneRangeMs[],
  formatTime: (ms: number) => string = formatTimecode
): string {
  return ranges.map((r) => formatRange(r, formatTime)).join(', ');
}

/**
 * A lane version's "Provenance & lineage" disclosure: the stamp's origin, writing
 * step and write time, every model, the source artifacts, and, on the version the
 * lane is showing, the distinct sources of its rows.
 */
function SegmentVersionProvenance({
  version,
  sources,
  isOpen,
  onOpenChange,
}: {
  version: SegmentVersionRecord;
  /** Distinct row sources; only passed for the version the lane is showing. */
  sources: readonly SegmentSource[];
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n(['assets']);
  const isWorkflow = Boolean(version.createdByRunId || version.executionId);
  const writer = useWorkflowWriter(
    isWorkflow ? { executionId: version.executionId, createdByRunId: version.createdByRunId } : null
  );
  const stamp = version.provenance;
  const facts = buildVersionProvenanceFacts(t, {
    origin: stamp?.origin,
    stepName: writer.stepName,
    writtenAt: stamp?.writtenAt,
  });
  const models = versionModels(version.modelId, stamp);
  const lineage = stamp?.derivedFrom ?? [];
  if (!hasVersionProvenance(facts, models, lineage, sources.length > 0)) return null;

  const hasStamp = facts.length > 0 || models.length > 0 || lineage.length > 0;
  return (
    <ProvenanceDisclosure
      className="mt-1"
      isOpen={isOpen}
      onOpenChange={onOpenChange}
      meta={
        sources.length > 0 || lineage.length > 0 ? (
          <ProvenanceBadge kind="sources">
            {t('DETAIL.SHELL.METADATA.PROVENANCE_SOURCES_COUNT', {
              count: lineage.length + sources.length,
            })}
          </ProvenanceBadge>
        ) : undefined
      }
      data-testid={`segment-version-provenance-${version.version}`}
    >
      <VersionProvenanceDetails
        facts={facts}
        models={models}
        lineage={lineage}
        testIdPrefix={`segment-version-provenance-${version.version}`}
      >
        <LaneSegmentSources
          sources={sources}
          className={hasStamp ? 'border-t border-primary/20 pt-2' : undefined}
        />
      </VersionProvenanceDetails>
    </ProvenanceDisclosure>
  );
}

export const SegmentVersionPanel = memo(function SegmentVersionPanel({
  assetId,
  namespace,
  laneName,
  otherLanes = [],
  focusVersion = null,
  displayedAlias = null,
  onClose,
}: SegmentVersionPanelProps) {
  const { t } = useI18n(['assets']);
  // Wall-clock time of day for a live source on a real clock.
  const formatTime = useAssetTimeFormat(assetId, formatTimecode);
  const isOpen = namespace != null;

  const [selected, setSelected] = useState<number[]>([]);
  const [checkedPending, setCheckedPending] = useState<number[]>([]);
  const [compareLane, setCompareLane] = useState<string>('');

  const history = useSegmentVersions(assetId, namespace, isOpen);
  const pendingList = useSegmentPendingVersions(assetId, namespace, isOpen);
  const { canPromoteNamespace, canRollbackNamespace } = useEffectiveEditability();
  const canPromote = namespace != null && canPromoteNamespace(namespace);
  const canRollback = namespace != null && canRollbackNamespace(namespace);

  const [from, to] = useMemo(() => {
    if (selected.length !== 2) return [null, null];
    return [...selected].sort((a, b) => a - b);
  }, [selected]);

  const diff = useSegmentDiff(assetId, namespace, from, to);
  const promote = usePromoteSegmentVersions(assetId);
  const reject = useRejectSegmentVersion(assetId);
  const revert = useRevertSegmentVersion(assetId);
  const restore = useRestoreSegmentRange(assetId);

  // The rows the lane was showing, from the same shared cache the lane reads, so
  // their sources here are exactly the ones behind the lane on screen.
  const { resolveUser } = useUserLabels();
  const { data: displayedPages } = useNamespaceSegments(
    assetId,
    namespace ?? '',
    isOpen ? displayedAlias : null,
    { autoFetchAll: false }
  );
  const displayedSources = useSegmentSources(segmentsFromPages(displayedPages), resolveUser);

  const toggleSelect = (version: number) => {
    setSelected((prev) => {
      if (prev.includes(version)) return prev.filter((v) => v !== version);
      return [...prev, version].slice(-2); // keep at most two
    });
  };

  const closePanel = () => {
    setSelected([]);
    setCheckedPending([]);
    setCompareLane('');
    onClose();
  };

  // One failure path for every production move. A four-eyes (requireDistinctPromoter)
  // denial is a 403 carrying its own message — surface it verbatim; a 409 names the
  // ranges whose rows changed since the version was built — say which.
  const onMoveError = (error: unknown, failKey: string) => {
    logger.error('[SegmentVersionPanel] production move failed', { error });
    const ranges = conflictRanges(error);
    if (ranges.length > 0) {
      toast.error(
        t('DETAIL.SHELL.SEGMENTS.CONFLICT_RANGES', { ranges: formatRanges(ranges, formatTime) })
      );
      return;
    }
    toast.error(isForbidden(error) ? forbiddenMessage(error, t(failKey)) : t(failKey));
  };

  const runPromote = (versions: number[]) => {
    if (!namespace || versions.length === 0) return;
    promote.mutate(
      { namespace, versions },
      {
        onSuccess: (data) => {
          setCheckedPending((prev) => prev.filter((v) => !versions.includes(v)));
          const applied = data.applied ?? [];
          if (applied.length > 0) {
            toast.success(
              applied.length === 1
                ? t('DETAIL.SHELL.SEGMENTS.PROMOTED_TOAST', { version: applied[0].pendingVersion })
                : t('DETAIL.SHELL.SEGMENTS.PROMOTED_MANY_TOAST', { count: applied.length })
            );
          }
          for (const conflict of data.conflicts ?? []) {
            toast.error(
              t('DETAIL.SHELL.SEGMENTS.PROMOTE_CONFLICT', {
                version: conflict.pendingVersion,
                ranges: formatRanges(conflict.ranges, formatTime),
              })
            );
          }
        },
        onError: (error) => onMoveError(error, 'DETAIL.SHELL.SEGMENTS.PROMOTE_FAILED'),
      }
    );
  };

  const runReject = (version: number) => {
    if (!namespace) return;
    reject.mutate(
      { namespace, version },
      {
        onSuccess: () => {
          setCheckedPending((prev) => prev.filter((v) => v !== version));
          toast.success(t('DETAIL.SHELL.SEGMENTS.REJECTED_TOAST', { version }));
        },
        onError: (error) => onMoveError(error, 'DETAIL.SHELL.SEGMENTS.REJECT_FAILED'),
      }
    );
  };

  const runRevert = (version: number) => {
    if (!namespace) return;
    revert.mutate(
      { namespace, version },
      {
        onSuccess: (data) =>
          toast.success(
            t('DETAIL.SHELL.SEGMENTS.REVERTED_TOAST', { version, production: data.production })
          ),
        onError: (error) => onMoveError(error, 'DETAIL.SHELL.SEGMENTS.REVERT_FAILED'),
      }
    );
  };

  const runRestore = (record: SegmentVersionRecord) => {
    if (!namespace) return;
    // A ranged version restores its own range; a whole-lane version restores the lane —
    // which a live or long lane refuses, and the server says so.
    const body = record.range
      ? {
          namespace,
          toVersion: record.version,
          fromMs: record.range.fromMs,
          toMs: record.range.toMs,
        }
      : { namespace, toVersion: record.version };
    restore.mutate(body, {
      onSuccess: (data) =>
        toast.success(
          t('DETAIL.SHELL.SEGMENTS.RESTORED_TOAST', {
            version: record.version,
            production: data.production,
          })
        ),
      onError: (error) => onMoveError(error, 'DETAIL.SHELL.SEGMENTS.RESTORE_FAILED'),
    });
  };

  const moveBusy = promote.isPending || reject.isPending || revert.isPending || restore.isPending;
  const production = history.data?.production ?? null;
  const pending = pendingList.data?.items ?? [];
  // The history route lists every edit, held ones included; the pending section above
  // owns those, so the history shows what was applied (and what was rejected, for the
  // record).
  const versions = (history.data?.items ?? []).filter(
    (v) => v.outcome !== 'pending' && v.outcome !== 'open'
  );
  const byVersion = new Map([...pending, ...versions].map((v) => [v.version, v]));
  // The version the lane was showing, which carries its rows' sources.
  const displayedVersion =
    displayedAlias === 'candidate'
      ? (pending[0]?.version ?? null)
      : displayedAlias === 'production'
        ? production
        : null;

  // Which rows have their provenance expanded. Seeded once per opening with the
  // version the reader came for, so they land on its provenance rather than on a
  // list of collapsed rows; after that the reader owns it. Seeded while rendering
  // (React's "adjust state when a prop changes"), not in an effect, so the first
  // paint already shows the row expanded.
  const landingVersion = focusVersion ?? production;
  const scrollTarget = byVersion.has(landingVersion ?? NaN)
    ? landingVersion
    : (versions[0]?.version ?? null);
  const seedKey = isOpen && scrollTarget != null ? `${namespace}:${landingVersion}` : null;
  const [openProvenance, setOpenProvenance] = useState<Set<number>>(() => new Set());
  const [seededFor, setSeededFor] = useState<string | null>(null);
  if (seedKey !== seededFor) {
    setSeededFor(seedKey);
    setOpenProvenance(
      seedKey != null && scrollTarget != null ? new Set([scrollTarget]) : new Set()
    );
  }
  // Bring the landing row into view once it is expanded. jsdom has no scrollIntoView.
  const focusRowRef = useRef<HTMLLIElement | null>(null);
  useEffect(() => {
    if (seededFor == null) return;
    const frame = requestAnimationFrame(() =>
      focusRowRef.current?.scrollIntoView?.({ block: 'nearest' })
    );
    return () => cancelAnimationFrame(frame);
  }, [seededFor]);
  const setRowProvenanceOpen = (version: number, open: boolean) => {
    setOpenProvenance((prev) => {
      if (prev.has(version) === open) return prev;
      const next = new Set(prev);
      if (open) next.add(version);
      else next.delete(version);
      return next;
    });
  };

  const sideName = (version: number) =>
    byVersion.get(version)?.producerLabel ?? t('DETAIL.SHELL.SEGMENTS.VERSION_LABEL', { version });
  const isLoading = history.isLoading || pendingList.isLoading;
  const empty = !isLoading && versions.length === 0 && pending.length === 0;

  const toggleChecked = (version: number) =>
    setCheckedPending((prev) =>
      prev.includes(version) ? prev.filter((v) => v !== version) : [...prev, version]
    );

  const authorRow = (v: SegmentVersionRecord, when: string | null | undefined) => (
    <div className="flex items-start gap-2 text-[10px] text-text-tertiary">
      <SegmentVersionAuthor version={v} subtitle={`${laneName ?? namespace} · v${v.version}`} />
      {v.gateReason && <span className="truncate italic">{v.gateReason}</span>}
      {/* Locale-aware and in the reader's own zone — a version row is audit
          evidence, so raw UTC would misread. */}
      {when && <span className="ml-auto flex-shrink-0">{formatDate(when)}</span>}
    </div>
  );

  const loadMore = (
    list: { hasNextPage: boolean; isFetchingNextPage: boolean; fetchNextPage: () => void },
    testId: string
  ) =>
    list.hasNextPage ? (
      <Button
        variant="ghost"
        size="sm"
        isDisabled={list.isFetchingNextPage}
        onPress={list.fetchNextPage}
        className="h-6 self-start px-2 text-[10px]"
        data-testid={testId}
      >
        {list.isFetchingNextPage ? t('APP.LOADING') : t('DETAIL.SHELL.SEGMENTS.HISTORY_LOAD_MORE')}
      </Button>
    ) : null;

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={closePanel}
      title={t('DETAIL.SHELL.SEGMENTS.HISTORY_TITLE')}
      subtitle={laneName ?? namespace ?? undefined}
      ariaLabel={t('DETAIL.SHELL.SEGMENTS.HISTORY_TITLE')}
    >
      <div className="flex flex-col gap-4 p-4">
        {isLoading && (
          <div className="flex justify-center py-6">
            <Spinner size="md" label={t('APP.LOADING')} />
          </div>
        )}

        {empty && (
          <p className="text-[12px] text-text-tertiary" data-testid="segment-history-empty">
            {/* A live lane is written window by window: production moves with every
                append and there may be nothing to review or revert yet. That is not
                "no versions" — say what the lane is at. */}
            {production != null
              ? t('DETAIL.SHELL.SEGMENTS.HISTORY_NO_EDITS', { version: production })
              : t('DETAIL.SHELL.SEGMENTS.HISTORY_EMPTY')}
          </p>
        )}

        {!isLoading && pending.length > 0 && (
          <section className="flex flex-col gap-1.5" data-testid="segment-pending-section">
            <div className="flex items-center gap-2">
              <h3 className="text-[11px] font-semibold text-text">
                {t('DETAIL.SHELL.SEGMENTS.PENDING_TITLE', { count: pending.length })}
              </h3>
              {canPromote && checkedPending.length > 1 && (
                <Button
                  variant="primary"
                  size="sm"
                  isDisabled={moveBusy}
                  onPress={() => runPromote([...checkedPending].sort((a, b) => a - b))}
                  className="ml-auto h-6 min-w-0 px-2 text-[10px]"
                  data-testid="segment-promote-selected"
                >
                  {t('DETAIL.SHELL.SEGMENTS.PROMOTE_SELECTED', { count: checkedPending.length })}
                </Button>
              )}
            </div>
            <ul className="flex flex-col gap-1.5" data-testid="segment-pending-list">
              {pending.map((v) => {
                const range = formatRange(v.range, formatTime);
                return (
                  <li key={v.version} ref={v.version === scrollTarget ? focusRowRef : undefined}>
                    <div
                      className="flex flex-col gap-1 rounded-lg border border-warning/40 bg-warning/5 px-2.5 py-2"
                      data-testid={`segment-pending-row-${v.version}`}
                    >
                      <div className="flex items-center gap-2">
                        {canPromote && (
                          <input
                            type="checkbox"
                            className="h-3 w-3 accent-primary"
                            checked={checkedPending.includes(v.version)}
                            onChange={() => toggleChecked(v.version)}
                            aria-label={t('DETAIL.SHELL.SEGMENTS.PENDING_CHECK', {
                              version: v.version,
                            })}
                            data-testid={`segment-pending-check-${v.version}`}
                          />
                        )}
                        <span className="font-mono text-[11px] font-bold text-text">
                          {t('DETAIL.SHELL.SEGMENTS.VERSION_LABEL', { version: v.version })}
                        </span>
                        <span className="inline-flex items-center rounded-full border border-warning/40 bg-warning/10 px-1.5 py-0.5 text-[9px] font-bold text-warning">
                          {t('DETAIL.SHELL.SEGMENTS.HISTORY_PENDING_CHIP')}
                        </span>
                        <span className="text-[10px] text-text-tertiary">
                          {t('DETAIL.SHELL.SEGMENTS.HISTORY_COUNT', { count: v.segmentCount })}
                        </span>
                        {range && (
                          <span
                            className="font-mono text-[10px] text-text-tertiary"
                            data-testid={`segment-pending-range-${v.version}`}
                          >
                            {range}
                          </span>
                        )}
                        {canPromote ? (
                          <span className="ml-auto flex flex-shrink-0 items-center gap-1">
                            <Button
                              variant="ghost"
                              size="sm"
                              isDisabled={moveBusy}
                              onPress={() => runPromote([v.version])}
                              className="h-6 min-w-0 px-2 text-[10px]"
                              data-testid={`segment-promote-${v.version}`}
                            >
                              {t('DETAIL.SHELL.SEGMENTS.PROMOTE')}
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              isDisabled={moveBusy}
                              onPress={() => runReject(v.version)}
                              className="h-6 min-w-0 px-2 text-[10px] text-danger"
                              data-testid={`segment-reject-${v.version}`}
                            >
                              {t('DETAIL.SHELL.SEGMENTS.REJECT')}
                            </Button>
                          </span>
                        ) : (
                          <span
                            className="ml-auto flex-shrink-0 text-[9px] text-text-tertiary"
                            title={t('DETAIL.SHELL.SEGMENTS.REPOINT_GRANTLESS_TOOLTIP')}
                            data-testid={`segment-repoint-grantless-${v.version}`}
                          >
                            {t('DETAIL.SHELL.SEGMENTS.REPOINT_GRANTLESS')}
                          </span>
                        )}
                      </div>
                      {authorRow(v, v.heldAt ?? v.createdAt)}
                      <SegmentVersionProvenance
                        version={v}
                        sources={v.version === displayedVersion ? displayedSources : []}
                        isOpen={openProvenance.has(v.version)}
                        onOpenChange={(open) => setRowProvenanceOpen(v.version, open)}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
            {loadMore(pendingList, 'segment-pending-more')}
          </section>
        )}

        {!isLoading && versions.length > 0 && (
          <>
            <p className="text-[11px] text-text-tertiary">
              {t('DETAIL.SHELL.SEGMENTS.HISTORY_SELECT_HINT')}
            </p>
            <ul className="flex flex-col gap-1.5" data-testid="segment-version-list">
              {versions.map((v) => {
                const isSelected = selected.includes(v.version);
                const isProduction = v.version === production;
                const isRejected = v.outcome === 'rejected';
                const isFailed = v.outcome === 'failed';
                const range = formatRange(v.range, formatTime);
                // Revert undoes this version's change, so it reads true only for an applied
                // one; restore puts a range back to how it was at this version, so it reads
                // true for every applied version but the one production is already at.
                const showRevert = canRollback && !isRejected && !isFailed;
                const showRestore = canRollback && !isRejected && !isFailed && !isProduction;
                return (
                  <li key={v.version} ref={v.version === scrollTarget ? focusRowRef : undefined}>
                    <div
                      className={clsx(
                        'flex flex-col gap-1 rounded-lg border px-2.5 py-2',
                        isSelected ? 'border-primary bg-primary/5' : 'border-border bg-surface/60',
                        (isRejected || isFailed) && 'opacity-60'
                      )}
                      data-testid={`segment-version-row-${v.version}`}
                    >
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => toggleSelect(v.version)}
                          aria-pressed={isSelected}
                          aria-label={t('DETAIL.SHELL.SEGMENTS.HISTORY_SELECT_VERSION', {
                            version: v.version,
                          })}
                          className={clsx(
                            'flex min-w-0 flex-1 items-center gap-2 text-left',
                            'rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
                          )}
                        >
                          <span className="font-mono text-[11px] font-bold text-text">
                            {t('DETAIL.SHELL.SEGMENTS.VERSION_LABEL', { version: v.version })}
                          </span>
                          {isProduction && (
                            <span className="inline-flex items-center rounded-full border border-success/40 bg-success/10 px-1.5 py-0.5 text-[9px] font-bold text-success">
                              {t('DETAIL.SHELL.SEGMENTS.HISTORY_PRODUCTION_CHIP')}
                            </span>
                          )}
                          {isRejected && (
                            <span className="inline-flex items-center rounded-full border border-border bg-surface px-1.5 py-0.5 text-[9px] font-bold text-text-tertiary">
                              {t('DETAIL.SHELL.SEGMENTS.HISTORY_REJECTED_CHIP')}
                            </span>
                          )}
                          {isFailed && (
                            <span
                              className="inline-flex items-center rounded-full border border-error/40 bg-error/10 px-1.5 py-0.5 text-[9px] font-bold text-error"
                              title={v.failedReason ?? undefined}
                              data-testid={`segment-version-failed-${v.version}`}
                            >
                              {t('DETAIL.SHELL.SEGMENTS.HISTORY_FAILED_CHIP')}
                            </span>
                          )}
                          {v.kind && v.kind !== 'edit' && v.kind !== 'replace' && (
                            <span className="text-[9px] uppercase tracking-wide text-text-tertiary">
                              {t(`DETAIL.SHELL.SEGMENTS.KIND_${v.kind.toUpperCase()}`)}
                            </span>
                          )}
                          <span className="text-[10px] text-text-tertiary">
                            {t('DETAIL.SHELL.SEGMENTS.HISTORY_COUNT', { count: v.segmentCount })}
                          </span>
                          {range && (
                            <span
                              className="font-mono text-[10px] text-text-tertiary"
                              data-testid={`segment-version-range-${v.version}`}
                            >
                              {range}
                            </span>
                          )}
                        </button>
                        {(showRevert || showRestore) && (
                          <span className="flex flex-shrink-0 items-center gap-1">
                            {showRevert && (
                              <span title={t('DETAIL.SHELL.SEGMENTS.REVERT_TOOLTIP')}>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  isDisabled={moveBusy}
                                  onPress={() => runRevert(v.version)}
                                  className="h-6 min-w-0 px-2 text-[10px]"
                                  data-testid={`segment-revert-${v.version}`}
                                >
                                  {t('DETAIL.SHELL.SEGMENTS.REVERT')}
                                </Button>
                              </span>
                            )}
                            {showRestore && (
                              <span
                                title={t(
                                  v.range
                                    ? 'DETAIL.SHELL.SEGMENTS.RESTORE_RANGE_TOOLTIP'
                                    : 'DETAIL.SHELL.SEGMENTS.RESTORE_LANE_TOOLTIP'
                                )}
                              >
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  isDisabled={moveBusy}
                                  onPress={() => runRestore(v)}
                                  className="h-6 min-w-0 px-2 text-[10px]"
                                  data-testid={`segment-restore-${v.version}`}
                                >
                                  {t('DETAIL.SHELL.SEGMENTS.RESTORE')}
                                </Button>
                              </span>
                            )}
                          </span>
                        )}
                        {!canRollback && !isRejected && (
                          <span
                            className="flex-shrink-0 text-[9px] text-text-tertiary"
                            title={t('DETAIL.SHELL.SEGMENTS.REPOINT_GRANTLESS_TOOLTIP')}
                            data-testid={`segment-repoint-grantless-${v.version}`}
                          >
                            {t('DETAIL.SHELL.SEGMENTS.REPOINT_GRANTLESS')}
                          </span>
                        )}
                      </div>
                      {authorRow(v, v.committedAt ?? v.rejectedAt ?? v.createdAt ?? v.allocatedAt)}
                      <SegmentVersionProvenance
                        version={v}
                        sources={v.version === displayedVersion ? displayedSources : []}
                        isOpen={openProvenance.has(v.version)}
                        onOpenChange={(open) => setRowProvenanceOpen(v.version, open)}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
            {loadMore(history, 'segment-history-more')}

            {/* Diff — only once two versions are selected. */}
            {from != null && to != null && (
              <div
                className="rounded-lg border border-border bg-surface/40 p-3"
                data-testid="segment-diff-view"
              >
                <div className="mb-2 text-[11px] font-semibold text-text">
                  {t('DETAIL.SHELL.SEGMENTS.DIFF_TITLE', { from, to })}
                </div>
                <dl
                  className="mb-2 grid grid-cols-[auto_1fr] gap-x-2 gap-y-1 text-[10px] text-text-tertiary"
                  data-testid="segment-diff-authors"
                >
                  {[from, to].map((n) => {
                    const record = versions.find((v) => v.version === n);
                    if (!record) return null;
                    return (
                      <div key={n} className="contents">
                        <dt className="font-mono font-bold text-text">
                          {t('DETAIL.SHELL.SEGMENTS.VERSION_LABEL', { version: n })}
                        </dt>
                        <dd className="min-w-0">
                          <SegmentVersionAuthor
                            version={record}
                            subtitle={`${laneName ?? namespace} · v${n}`}
                            testIdPrefix="segment-diff"
                          />
                        </dd>
                      </div>
                    );
                  })}
                </dl>
                {namespace ? (
                  <div className="mb-3">
                    <LaneCompareView
                      assetId={assetId}
                      a={{ namespace, version: from }}
                      b={{ namespace, version: to }}
                      aName={sideName(from)}
                      bName={sideName(to)}
                    />
                  </div>
                ) : null}

                {diff.isLoading && (
                  <div className="flex justify-center py-3">
                    <Spinner size="sm" label={t('APP.LOADING')} />
                  </div>
                )}

                {!diff.isLoading && diff.isError && isForbidden(diff.error) && (
                  <p
                    className="text-[11px] text-text-tertiary"
                    data-testid="segment-diff-forbidden"
                  >
                    {t('DETAIL.SHELL.SEGMENTS.DIFF_FORBIDDEN')}
                  </p>
                )}

                {!diff.isLoading && diff.isError && !isForbidden(diff.error) && (
                  <p className="text-[11px] text-danger" data-testid="segment-diff-error">
                    {t('DETAIL.SHELL.SEGMENTS.DIFF_ERROR')}
                  </p>
                )}

                {!diff.isLoading &&
                  diff.data &&
                  diff.data.added.length === 0 &&
                  diff.data.removed.length === 0 &&
                  diff.data.changed.length === 0 && (
                    <p className="text-[11px] text-text-tertiary">
                      {t('DETAIL.SHELL.SEGMENTS.DIFF_NO_CHANGES')}
                    </p>
                  )}

                {!diff.isLoading && diff.data && (
                  <div className="flex flex-wrap gap-1.5" data-testid="segment-diff-counts">
                    {(
                      [
                        ['added', diff.data.added.length, 'bg-success/10 text-success'],
                        ['removed', diff.data.removed.length, 'bg-danger/10 text-danger'],
                        ['changed', diff.data.changed.length, 'bg-warning/10 text-warning'],
                      ] as const
                    )
                      .filter(([, count]) => count > 0)
                      .map(([kind, count, tone]) => (
                        <span
                          key={kind}
                          className={clsx('rounded-full px-2 py-0.5 text-[10px] font-bold', tone)}
                          data-testid={`segment-diff-${kind}`}
                        >
                          {t(`DETAIL.SHELL.SEGMENTS.DIFF_${kind.toUpperCase()}`, { count })}
                        </span>
                      ))}
                  </div>
                )}
              </div>
            )}
            {namespace && otherLanes.length > 0 ? (
              <div
                className="flex flex-col gap-2 rounded-lg border border-border bg-surface/40 p-3"
                data-testid="lane-compare-other"
              >
                <label className="flex flex-col gap-1 text-[11px] font-semibold text-text">
                  {t('DETAIL.SHELL.SEGMENTS.COMPARE_WITH_LANE')}
                  <select
                    className="rounded-md border border-border bg-surface px-2 py-1 text-[11px] font-normal text-text"
                    value={compareLane}
                    onChange={(event) => setCompareLane(event.target.value)}
                    data-testid="lane-compare-select"
                  >
                    <option value="">{t('DETAIL.SHELL.SEGMENTS.COMPARE_PICK_LANE')}</option>
                    {otherLanes.map((lane) => (
                      <option key={lane.namespace} value={lane.namespace}>
                        {lane.label} ({lane.namespace})
                      </option>
                    ))}
                  </select>
                </label>
                <p className="text-[10px] text-text-tertiary">
                  {t('DETAIL.SHELL.SEGMENTS.COMPARE_WITH_LANE_HINT')}
                </p>
                {compareLane ? (
                  <LaneCompareView
                    assetId={assetId}
                    a={{ namespace, version: selected.length === 1 ? selected[0] : null }}
                    b={{ namespace: compareLane }}
                    // Two lanes of one kind share a display name ("Story"), so name the
                    // side by the version picked (its producer), else as this lane's live one.
                    aName={
                      selected.length === 1
                        ? `${laneName ?? namespace} · ${sideName(selected[0])}`
                        : (laneName ?? namespace)
                    }
                    bName={
                      otherLanes.find((l) => l.namespace === compareLane)?.label ?? compareLane
                    }
                  />
                ) : null}
              </div>
            ) : null}
          </>
        )}
      </div>
    </SlidePanel>
  );
});

/**
 * VersionHistoryPanel — a namespace's committed versions, and how they differ.
 *
 * Each row says who wrote the version and, for an AI write, which prompt and
 * model. That is the reason the list exists: a reviewer asked to promote v7 over
 * v4 needs to see at a glance that v4 is a person's edit and v7 came from
 * `image-topic-summary v1` on Claude — and a bare UUID told them neither.
 *
 * Compare is 2..4 versions, computed client-side from the values this list
 * already holds (the versions read carries every version's full value), on the
 * shared {@link StructuredDiffGrid}. It opens in a wide dialog because four
 * columns do not fit a 380px slide-over, and the grid owns the baseline toggle,
 * the changed-only filter and column reordering — this panel only chooses which
 * versions take part.
 *
 * The old server-side two-version diff (`useMetadataDiff`) is gone from here. It
 * answered "what changed between exactly two", which is a subset of what the
 * grid answers with no extra request.
 *
 * Provenance and lineage live here, per row. Each version carries its own stamp,
 * so each row has its own "Provenance & lineage" disclosure; the namespace card
 * keeps only a one-line attribution that opens this panel on its version. The
 * focused version (or production, when none is named) opens expanded and is
 * scrolled into view.
 */

import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Bot, KeyRound, Server, User, GitCompare, Sparkles } from 'lucide-react';
import { useI18n } from '@/i18n';
import { SlidePanel } from '@/shared/components/SlidePanel';
import { Button, Dialog, Spinner, toast } from '@/shared/components/ui/primitives';
import { StructuredDiffGrid } from '@/shared/components/diff';
import type { DiffVersion } from '@/shared/diff/structuredDiff';
import { formatDate } from '@/shared/utils';
import { logger } from '@/utils/logger';
import { useUserLabels } from '@/features/review/hooks/useUserLabels';
import { GenerationSource } from '../../metadata/GenerationSource';
import { ProvenanceBadge, ProvenanceDisclosure } from '../../metadata/ProvenanceDisclosure';
import { VersionProvenanceDetails } from '../../metadata/VersionProvenanceDetails';
import {
  buildVersionProvenanceFacts,
  hasVersionProvenance,
  versionModels,
} from '../../metadata/versionProvenance';
import {
  useMetadataNamespaceVersions,
  usePromoteMetadataVersion,
  useRollbackMetadataVersion,
  type MetadataVersionRecord,
} from '../../../api/metadata';
import { useWorkflowWriter, type WorkflowWriter } from '../../../api/writer-label';
import { OpenRunLink } from './OpenRunLink';
import { useEffectiveEditability } from '@/shared/api/capabilities';
import { forbiddenMessage, isForbidden } from './metadata-edit-model';
import { shortModelId, versionAttribution, type VersionAttribution } from './metadata-model';

/** Most versions a compare can hold: four columns is the widest that stays legible. */
export const MAX_COMPARE = 4;

export interface VersionHistoryPanelProps {
  assetId: string;
  /** Namespace whose history to show; `null` closes the panel. */
  namespace: string | null;
  /** The version currently promoted to production, marked in the list. */
  activeVersion: number | null;
  /**
   * The version to open on: brought into view with its provenance expanded.
   * `null` or absent opens on {@link activeVersion}.
   */
  focusVersion?: number | null;
  /** Schema the namespace validates against, shown in each version's provenance. */
  schemaLabel?: string;
  onClose: () => void;
}

/** Icon for the kind of actor that wrote a version. */
function ActorIcon({ kind }: { kind: VersionAttribution['kind'] }) {
  const cls = 'h-3 w-3 shrink-0 text-text-tertiary';
  switch (kind) {
    case 'person':
      return <User aria-hidden className={cls} />;
    case 'workflow':
      return <Bot aria-hidden className={cls} />;
    case 'agent':
      return <Sparkles aria-hidden className={cls} />;
    case 'service':
      return <Server aria-hidden className={cls} />;
    case 'api_key':
      return <KeyRound aria-hidden className={cls} />;
    default:
      return null;
  }
}

/**
 * The pipeline name on a row, as a link to the run on the canvas.
 *
 * Its own component because each row resolves its own execution (a hook per
 * row), and reports the result up so the compare headers — rendered by the
 * panel, not the row — can link the same way without a second lookup.
 */
function RowRunLink({
  version,
  fallback,
  onResolved,
}: {
  version: MetadataVersionRecord;
  fallback: string;
  onResolved: (version: number, writer: WorkflowWriter) => void;
}) {
  const writer = useWorkflowWriter({
    executionId: version.executionId,
    createdByRunId: version.createdByRunId,
  });
  useEffect(() => {
    if (writer.link || writer.pipelineName) onResolved(version.version, writer);
  }, [writer, version.version, onResolved]);
  return (
    <OpenRunLink
      writer={writer}
      fallback={fallback}
      stopPropagation
      data-testid={`open-run-${version.version}`}
    />
  );
}

/**
 * A version's "Provenance & lineage" disclosure: the facts the row header does
 * not already show, every model, and the source artifacts it was made from.
 *
 * Resolves its own run for the writing step; the row's run link resolves the
 * same execution, and the query is shared, so this costs no extra request.
 */
function VersionRowProvenance({
  version,
  schemaLabel,
  isOpen,
  onOpenChange,
}: {
  version: MetadataVersionRecord;
  schemaLabel?: string;
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n(['assets']);
  const writer = useWorkflowWriter({
    executionId: version.executionId,
    createdByRunId: version.createdByRunId,
  });
  const stamp = version.provenance;
  const facts = buildVersionProvenanceFacts(t, {
    origin: stamp?.origin ?? version.origin,
    schemaLabel,
    confidence: version.confidence,
    stepName: writer.stepName,
    writtenAt: stamp?.writtenAt,
  });
  const models = versionModels(undefined, stamp);
  const lineage = stamp?.derivedFrom ?? [];
  if (!hasVersionProvenance(facts, models, lineage)) return null;

  return (
    <ProvenanceDisclosure
      className="mt-1"
      isOpen={isOpen}
      onOpenChange={onOpenChange}
      meta={
        lineage.length > 0 ? (
          <ProvenanceBadge kind="sources">
            {t('DETAIL.SHELL.METADATA.PROVENANCE_SOURCES_COUNT', { count: lineage.length })}
          </ProvenanceBadge>
        ) : undefined
      }
      data-testid={`version-provenance-${version.version}`}
    >
      <VersionProvenanceDetails
        facts={facts}
        models={models}
        lineage={lineage}
        testIdPrefix={`version-provenance-${version.version}`}
      />
    </ProvenanceDisclosure>
  );
}

/** Header for a compare column: version, actor, date. Built once for the grid. */
interface ColumnMeta {
  version: number;
  isActive: boolean;
  attribution: VersionAttribution;
  createdAt: string | null;
  /** The version itself — the compare header resolves its prompt from it. */
  record: MetadataVersionRecord;
}

export const VersionHistoryPanel = memo(function VersionHistoryPanel({
  assetId,
  namespace,
  activeVersion,
  focusVersion = null,
  schemaLabel,
  onClose,
}: VersionHistoryPanelProps) {
  const { t } = useI18n(['assets', 'common']);
  const isOpen = namespace != null;

  const [selected, setSelected] = useState<number[]>([]);
  const [compareOpen, setCompareOpen] = useState(false);

  const { data: versions, isLoading } = useMetadataNamespaceVersions(assetId, namespace, isOpen);
  const { resolveUser } = useUserLabels();
  const { canPromoteNamespace, canRollbackNamespace } = useEffectiveEditability();
  const canPromote = namespace != null && canPromoteNamespace(namespace);
  const canRollback = namespace != null && canRollbackNamespace(namespace);
  const canRepoint = canPromote || canRollback;

  const promote = usePromoteMetadataVersion(assetId);
  const rollback = useRollbackMetadataVersion(assetId);

  // Which rows have their provenance expanded. Seeded once per opening with the
  // version the reader came for, so they land on its provenance rather than on a
  // list of collapsed rows; after that the reader owns it. Seeded while rendering
  // (React's "adjust state when a prop changes"), not in an effect, so the first
  // paint already shows the row expanded.
  const landingVersion = focusVersion ?? activeVersion;
  const scrollTarget =
    versions?.some((v) => v.version === landingVersion) === true
      ? landingVersion
      : (versions?.[0]?.version ?? null);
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

  // Each row resolves its own run: two versions in one history routinely come
  // from different executions, and a shared lookup would mislabel one of them.
  // Rows report their resolved writer up so the compare headers can link too.
  const [writers, setWriters] = useState<Record<number, WorkflowWriter>>({});
  const reportWriter = useCallback((version: number, writer: WorkflowWriter) => {
    setWriters((prev) => {
      // Compare by value, not identity. A row re-renders → its hook returns a
      // fresh object → this fires again; an identity check would store the new
      // object, re-render the panel, re-render the row, and loop. Same content
      // means nothing to do.
      const cur = prev[version];
      if (
        cur &&
        cur.pipelineName === writer.pipelineName &&
        cur.stepName === writer.stepName &&
        cur.link?.pipelineId === writer.link?.pipelineId &&
        cur.link?.executionId === writer.link?.executionId &&
        cur.link?.step === writer.link?.step
      ) {
        return prev;
      }
      return { ...prev, [version]: writer };
    });
  }, []);

  const attributions = useMemo(() => {
    const map = new Map<number, VersionAttribution>();
    for (const v of versions ?? []) {
      map.set(v.version, versionAttribution(v, resolveUser, writers[v.version]?.pipelineName));
    }
    return map;
  }, [versions, resolveUser, writers]);

  const toggleSelect = (version: number) => {
    setSelected((prev) => {
      if (prev.includes(version)) return prev.filter((x) => x !== version);
      if (prev.length >= MAX_COMPARE) return prev;
      return [...prev, version];
    });
  };

  // Oldest first, so the leftmost column is the earliest version and both
  // baseline modes read chronologically until the reader reorders.
  const compareVersionsList = useMemo<DiffVersion<ColumnMeta>[]>(() => {
    if (!versions) return [];
    return [...selected]
      .sort((a, b) => a - b)
      .map((n) => versions.find((v) => v.version === n))
      .filter((v): v is MetadataVersionRecord => !!v)
      .map((v) => ({
        id: String(v.version),
        value: v.value ?? {},
        meta: {
          version: v.version,
          isActive: v.version === activeVersion,
          attribution: attributions.get(v.version)!,
          createdAt: v.createdAt,
          record: v,
        },
      }));
  }, [selected, versions, activeVersion, attributions]);

  const closePanel = () => {
    setSelected([]);
    setCompareOpen(false);
    onClose();
  };

  const runRepoint = (
    mutation: typeof promote | typeof rollback,
    version: number,
    successKey: string,
    failKey: string
  ) => {
    if (!namespace) return;
    mutation.mutate(
      { namespace, version },
      {
        onSuccess: () => toast.success(t(successKey, { version })),
        onError: (error) => {
          logger.error('[VersionHistoryPanel] repoint failed', { error });
          // DistinctPromoterRequired (four-eyes) is a 403 carrying its own
          // message; surface it verbatim so the reviewer sees why.
          if (isForbidden(error)) toast.error(forbiddenMessage(error, t(failKey)));
          else toast.error(t(failKey));
        },
      }
    );
  };
  const repointBusy = promote.isPending || rollback.isPending;

  const renderHeader = (meta: ColumnMeta) => (
    <div className="flex flex-col gap-0.5">
      <div className="flex items-center gap-1.5">
        <span className="font-mono text-[12px] font-bold text-text">
          {t('DETAIL.SHELL.METADATA.VERSION_LABEL', { version: meta.version })}
        </span>
        {meta.isActive && (
          <span className="rounded-full border border-success/40 bg-success/10 px-1.5 py-0.5 text-[9px] font-bold text-success">
            {t('DETAIL.SHELL.METADATA.HISTORY_PRODUCTION_CHIP')}
          </span>
        )}
      </div>
      <div className="flex items-center gap-1 text-[10px] text-text-secondary">
        <ActorIcon kind={meta.attribution.kind} />
        {meta.attribution.kind === 'workflow' && writers[meta.version]?.link ? (
          <OpenRunLink writer={writers[meta.version]} fallback={meta.attribution.who} />
        ) : (
          <span className="truncate">{meta.attribution.who}</span>
        )}
      </div>
      {/* Clickable — comparing v4 against v7 is exactly when a reader needs to
          open the prompt behind each column. */}
      {meta.attribution.prompt && (
        <GenerationSource
          provenance={meta.record.provenance}
          executionId={meta.record.executionId}
          subtitle={`${namespace} · v${meta.version}`}
          data-testid={`compare-prompt-${meta.version}`}
        />
      )}
      {meta.createdAt && (
        <span className="text-[10px] text-text-tertiary">{formatDate(meta.createdAt)}</span>
      )}
    </div>
  );

  return (
    <SlidePanel
      isOpen={isOpen}
      onClose={closePanel}
      title={t('DETAIL.SHELL.METADATA.HISTORY_TITLE')}
      subtitle={namespace ?? undefined}
      ariaLabel={t('DETAIL.SHELL.METADATA.HISTORY_TITLE')}
      footer={
        versions && versions.length > 1 ? (
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] text-text-tertiary" data-testid="compare-count">
              {t('DETAIL.SHELL.METADATA.HISTORY_SELECTED', {
                count: selected.length,
                max: MAX_COMPARE,
              })}
            </span>
            <Button
              variant="primary"
              size="sm"
              isDisabled={selected.length < 2}
              onPress={() => setCompareOpen(true)}
              data-testid="compare-button"
            >
              <GitCompare aria-hidden className="mr-1 h-3.5 w-3.5" />
              {t('DETAIL.SHELL.METADATA.HISTORY_COMPARE', { count: selected.length })}
            </Button>
          </div>
        ) : undefined
      }
    >
      <div className="flex flex-col gap-4 p-4">
        {isLoading && (
          <div className="flex justify-center py-6">
            <Spinner size="md" label={t('APP.LOADING')} />
          </div>
        )}

        {!isLoading && (!versions || versions.length === 0) && (
          <p className="text-[12px] text-text-tertiary" data-testid="history-empty">
            {t('DETAIL.SHELL.METADATA.HISTORY_EMPTY')}
          </p>
        )}

        {!isLoading && versions && versions.length > 0 && (
          <>
            <p className="text-[11px] text-text-tertiary">
              {t('DETAIL.SHELL.METADATA.HISTORY_SELECT_HINT', { max: MAX_COMPARE })}
            </p>
            <ul className="flex flex-col gap-1.5" data-testid="version-list">
              {versions.map((v) => {
                const isSelected = selected.includes(v.version);
                const isActive = v.version === activeVersion;
                const atFull = !isSelected && selected.length >= MAX_COMPARE;
                const who = attributions.get(v.version)!;
                return (
                  <li key={v.version} ref={v.version === scrollTarget ? focusRowRef : undefined}>
                    <div
                      className={clsx(
                        'flex flex-col gap-1 rounded-lg border px-2.5 py-2',
                        isSelected ? 'border-primary bg-primary/5' : 'border-border bg-surface/60',
                        atFull && 'opacity-60'
                      )}
                      data-testid={`version-row-${v.version}`}
                    >
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => toggleSelect(v.version)}
                          aria-pressed={isSelected}
                          disabled={atFull}
                          aria-label={t('DETAIL.SHELL.METADATA.HISTORY_SELECT_VERSION', {
                            version: v.version,
                          })}
                          className={clsx(
                            'flex items-center gap-2 text-left',
                            'rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                            atFull && 'cursor-not-allowed'
                          )}
                        >
                          <span
                            aria-hidden
                            className={clsx(
                              'inline-flex h-3.5 w-3.5 items-center justify-center rounded border text-[9px] font-bold',
                              isSelected
                                ? 'border-primary bg-primary text-white'
                                : 'border-border bg-surface'
                            )}
                          >
                            {isSelected ? selected.indexOf(v.version) + 1 : ''}
                          </span>
                          <span className="font-mono text-[11px] font-bold text-text">
                            {t('DETAIL.SHELL.METADATA.VERSION_LABEL', { version: v.version })}
                          </span>
                          {isActive && (
                            <span className="inline-flex items-center rounded-full border border-success/40 bg-success/10 px-1.5 py-0.5 text-[9px] font-bold text-success">
                              {t('DETAIL.SHELL.METADATA.HISTORY_PRODUCTION_CHIP')}
                            </span>
                          )}
                          {v.origin && (
                            <span className="inline-flex items-center rounded-full border border-border px-1.5 py-0.5 text-[9px] font-semibold text-text-tertiary">
                              {v.origin}
                            </span>
                          )}
                        </button>
                        {canRepoint && !isActive && (
                          <span className="ml-auto flex items-center gap-1">
                            {canPromote && (
                              <Button
                                variant="ghost"
                                size="sm"
                                isDisabled={repointBusy}
                                onPress={() =>
                                  runRepoint(
                                    promote,
                                    v.version,
                                    'DETAIL.SHELL.METADATA.PROMOTED_TOAST',
                                    'DETAIL.SHELL.METADATA.PROMOTE_FAILED'
                                  )
                                }
                                className="h-6 min-w-0 px-2 text-[10px]"
                              >
                                {t('DETAIL.SHELL.METADATA.PROMOTE')}
                              </Button>
                            )}
                            {canRollback && (
                              <Button
                                variant="ghost"
                                size="sm"
                                isDisabled={repointBusy}
                                onPress={() =>
                                  runRepoint(
                                    rollback,
                                    v.version,
                                    'DETAIL.SHELL.METADATA.ROLLED_BACK_TOAST',
                                    'DETAIL.SHELL.METADATA.ROLLBACK_FAILED'
                                  )
                                }
                                className="h-6 min-w-0 px-2 text-[10px]"
                              >
                                {t('DETAIL.SHELL.METADATA.ROLLBACK')}
                              </Button>
                            )}
                          </span>
                        )}
                        {!canRepoint && !isActive && (
                          <span
                            className="ml-auto text-[9px] text-text-tertiary"
                            title={t('DETAIL.SHELL.METADATA.REPOINT_GRANTLESS_TOOLTIP')}
                            data-testid={`repoint-grantless-${v.version}`}
                          >
                            {t('DETAIL.SHELL.METADATA.REPOINT_GRANTLESS')}
                          </span>
                        )}
                      </div>

                      {/* Who, and for an AI write, which prompt on which model. */}
                      <div
                        className="flex items-center gap-1.5 text-[10px] text-text-tertiary"
                        data-testid={`version-author-${v.version}`}
                      >
                        <ActorIcon kind={who.kind} />
                        {who.kind === 'workflow' ? (
                          <RowRunLink version={v} fallback={who.who} onResolved={reportWriter} />
                        ) : (
                          <span className="truncate">{who.who}</span>
                        )}
                        {who.onBehalfOf && (
                          <span className="truncate" data-testid={`version-on-behalf-${v.version}`}>
                            {t('DETAIL.SHELL.METADATA.AGENT_ON_BEHALF_OF', {
                              user: who.onBehalfOf,
                            })}
                          </span>
                        )}
                        {who.modelId && (
                          <span className="truncate font-mono" title={who.modelId}>
                            · {shortModelId(who.modelId)}
                          </span>
                        )}
                        {/* A version row is audit evidence: it must read in the
                            user's own calendar, not raw UTC. */}
                        {v.createdAt && (
                          <span className="ml-auto shrink-0">{formatDate(v.createdAt)}</span>
                        )}
                      </div>
                      {who.prompt && (
                        <GenerationSource
                          provenance={v.provenance}
                          executionId={v.executionId}
                          subtitle={`${namespace} · v${v.version}`}
                          data-testid={`version-generation-${v.version}`}
                          pillTestId={`version-prompt-${v.version}`}
                        />
                      )}
                      <VersionRowProvenance
                        version={v}
                        schemaLabel={schemaLabel}
                        isOpen={openProvenance.has(v.version)}
                        onOpenChange={(open) => setRowProvenanceOpen(v.version, open)}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </div>

      {/* The compare: wide, because four columns do not fit a slide-over. */}
      {compareOpen && compareVersionsList.length >= 2 && (
        <Dialog
          isOpen
          onClose={() => setCompareOpen(false)}
          size="full"
          aria-label={t('DETAIL.SHELL.METADATA.HISTORY_COMPARE_TITLE', { namespace })}
        >
          <div className="flex h-full flex-col" data-testid="compare-dialog">
            <div className="flex items-start justify-between gap-4 border-b border-border pb-4">
              <div>
                <h2 className="text-lg font-semibold text-text">
                  {t('DETAIL.SHELL.METADATA.HISTORY_COMPARE_TITLE', { namespace })}
                </h2>
                <p className="mt-0.5 text-xs text-text-secondary">
                  {t('DETAIL.SHELL.METADATA.HISTORY_COMPARE_DESC', {
                    count: compareVersionsList.length,
                  })}
                </p>
              </div>
              <Button variant="ghost" size="sm" onPress={() => setCompareOpen(false)}>
                {t('ACTIONS.CLOSE')}
              </Button>
            </div>
            <div className="min-h-0 flex-1 overflow-auto pt-4">
              <StructuredDiffGrid
                versions={compareVersionsList}
                renderHeader={renderHeader}
                // Re-sync the selection order to the reader's column order, so
                // reopening the compare keeps the arrangement they chose.
                onReorder={(ids) => setSelected(ids.map(Number))}
              />
            </div>
          </div>
        </Dialog>
      )}
    </SlidePanel>
  );
});

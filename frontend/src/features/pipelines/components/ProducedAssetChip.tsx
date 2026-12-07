/**
 * ProducedAssetChip — one catalog artifact a run produced.
 *
 * Answers three things a bare asset link could not: WHAT kind of artifact this
 * is (a net-new asset, a new representation, or a new version of one), WHICH
 * representation it is by name, and WHERE it came from (the step that made it).
 *
 * Deliberately labelled as a CATALOG registration. The step inspector on the
 * same screen lists a step's raw S3 outputs, and the counts legitimately differ —
 * a node can write three files and register two of them as components of one
 * representation. Presenting either as "the outputs" would make the two look
 * like they disagree.
 *
 * Structure note: the chip is a non-interactive container holding two or three
 * discrete links, rather than a clickable row with links inside it. Nesting
 * interactive elements is an accessibility trap, and it is also ambiguous for
 * pointer users — clicking "somewhere on the chip" would have no single obvious
 * meaning.
 */

import { clsx } from 'clsx';
import { ChevronRight, FilePlus2, Layers, RotateCcw, Workflow } from 'lucide-react';
import { useId, useState, type ReactNode } from 'react';
import { useI18n } from '@/i18n';
import { Chip } from '@/shared/components/ui/primitives';
import { formatBytes } from './stepInspectorModel';
import {
  producedAssetHref,
  producedByStepHref,
  producedRefKey,
  producedRepName,
} from './producedAssetModel';
import type { ProducedAssetRef, ProducedComponentRef, ProducedKind } from '../types';

/** Deck-standard micro pill (shared vocabulary with the Files rail). */
const pillClass =
  'inline-flex items-center rounded-full border border-border bg-surface px-1.5 py-px ' +
  'font-mono text-[9px] font-bold text-text-secondary whitespace-nowrap';

/** Icon + i18n key per kind. The icon repeats what the label says, never replaces it. */
const KIND_META: Record<ProducedKind, { Icon: typeof Layers; key: string }> = {
  asset: { Icon: FilePlus2, key: 'PIPELINES.EXECUTIONS.DETAIL.PRODUCED_KINDS.ASSET' },
  representation: {
    Icon: Layers,
    key: 'PIPELINES.EXECUTIONS.DETAIL.PRODUCED_KINDS.REPRESENTATION',
  },
  version: { Icon: RotateCcw, key: 'PIPELINES.EXECUTIONS.DETAIL.PRODUCED_KINDS.VERSION' },
};

function ComponentRow({
  componentRef,
  href,
}: {
  componentRef: ProducedComponentRef;
  href: string;
}) {
  const { t } = useI18n('workflows');
  return (
    <a
      href={href}
      data-testid={`produced-component-${componentRef.componentId}`}
      className={clsx(
        'flex items-center gap-2 rounded-md px-1.5 py-0.5 text-[10px]',
        'text-text-secondary transition-colors duration-150 hover:bg-primary/10 hover:text-primary',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
      )}
    >
      <span className="min-w-0 truncate">
        {componentRef.kind ?? t('PIPELINES.EXECUTIONS.DETAIL.PRODUCED_COMPONENT_KIND')}
      </span>
      {componentRef.format && <span className={pillClass}>{componentRef.format}</span>}
      {/* `whitespace-nowrap`: the id is the one thing on this row that must never
          wrap — it is a single token, and broken across two lines it stops being
          copyable at a glance. The kind label to its left truncates first, so the
          id keeps its full text rather than gaining an ellipsis. */}
      <span className="ml-auto shrink-0 whitespace-nowrap font-mono text-text-tertiary">
        {componentRef.componentId}
      </span>
    </a>
  );
}

export interface ProducedAssetChipProps {
  producedRef: ProducedAssetRef;
  /** Owning execution — needed for the "made by <step>" link target. */
  executionId?: string;
  /**
   * Hide the asset link when the surface is already scoped to that asset (the
   * asset-detail Pipelines tab), where repeating its name adds nothing.
   */
  hideAssetLink?: boolean;
  /** Expand the component list. Collapsed by default to keep chips scannable. */
  defaultExpanded?: boolean;
  /**
   * Extra content for this artifact, rendered as the chip's last row.
   *
   * A slot rather than more props because what belongs here depends on the host
   * surface, and the executions API does not have it. The asset-detail Pipelines
   * lens fills it with the per-representation provenance facts (produced-at, its
   * lineage) that used to sit in a separate stack of cards below the run list,
   * repeating the run's own pipeline name once per representation. Keeping it a
   * slot is what lets asset-detail own that fetch without this feature importing
   * from it.
   */
  detail?: ReactNode;
}

export function ProducedAssetChip({
  producedRef,
  executionId,
  hideAssetLink = false,
  defaultExpanded = false,
  detail,
}: ProducedAssetChipProps) {
  const { t } = useI18n('workflows');
  const { Icon, key: kindKey } = KIND_META[producedRef.kind] ?? KIND_META.representation;
  const components = producedRef.components ?? [];
  const [filesOpen, setFilesOpen] = useState(defaultExpanded);
  const filesListId = useId();
  // `permitted` is unpopulated today, so `undefined` must not read as denied —
  // that would hide every chip. It is honoured the moment something sets it.
  const denied = producedRef.permitted === false;

  const repName = producedRepName(producedRef);

  return (
    <div
      className="flex flex-col gap-1 rounded-lg border border-border bg-surface/60 px-2 py-1.5"
      data-testid="produced-asset-chip"
      data-kind={producedRef.kind}
    >
      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span
          className="inline-flex items-center gap-1 text-[10px] font-semibold uppercase tracking-wide text-text-tertiary"
          data-testid="produced-kind"
        >
          <Icon size={11} aria-hidden="true" />
          {t(kindKey)}
        </span>

        {!hideAssetLink &&
          (denied ? (
            // No link when the ACL denies it — an affordance that always fails
            // teaches an operator to distrust the UI.
            <span className="text-text-secondary">{producedRef.assetId}</span>
          ) : (
            <a
              href={`/assets/${encodeURIComponent(producedRef.assetId)}`}
              className="text-primary hover:underline"
            >
              {producedRef.assetId}
            </a>
          ))}

        {producedRef.representationId && !denied && (
          <a
            href={producedAssetHref(producedRef)}
            data-testid="produced-rep-link"
            className={clsx(
              'inline-flex items-center gap-1 rounded-full border border-primary/40 bg-primary/10',
              'px-2 py-0.5 text-[10px] font-bold text-primary',
              'transition-colors duration-150 hover:bg-primary/20',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
            )}
          >
            {producedRef.kind === 'version'
              ? t('PIPELINES.EXECUTIONS.DETAIL.PRODUCED_REP_VERSION', { rep: repName })
              : t('PIPELINES.EXECUTIONS.DETAIL.PRODUCED_REP', { rep: repName })}
          </a>
        )}

        {producedRef.sizeBytes != null && (
          <span className="text-[10px] text-text-tertiary">
            {formatBytes(producedRef.sizeBytes)}
          </span>
        )}
      </div>

      {/* Footer: the files TOGGLE and "made by <step>" share one row — each on
          its own row they right-aligned into two extra lines of padding under
          every chip. The file LIST is a sibling below that row, at the chip's
          full width.

          That split is the whole point. While the list lived inside the row it
          shared the width with "made by register_stem", which left it 103px in a
          320px rail — enough to squeeze `comp-7ed3863f` onto two lines. It was
          invisible only because the list started collapsed. */}
      {((components.length > 0 && !denied) || (producedRef.stepName && executionId)) && (
        <div className="flex min-w-0 items-center gap-2">
          {components.length > 0 && !denied && (
            <button
              type="button"
              onClick={() => setFilesOpen((open) => !open)}
              aria-expanded={filesOpen}
              aria-controls={filesListId}
              className={clsx(
                'inline-flex min-w-0 items-center gap-1 rounded text-[10px] font-semibold',
                'text-text-secondary hover:text-text',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
              data-testid="produced-components-toggle"
            >
              <ChevronRight
                aria-hidden="true"
                size={10}
                className={clsx(
                  'shrink-0 transition-transform duration-150',
                  filesOpen && 'rotate-90'
                )}
              />
              <span className="truncate">
                {t('PIPELINES.EXECUTIONS.DETAIL.PRODUCED_FILES', { count: components.length })}
              </span>
            </button>
          )}
          {/* "made by <step>" — only when the ingest resolved the node run to a
              step name. Absent means unresolved, so no link rather than a dead
              one. */}
          {producedRef.stepName && executionId && (
            <a
              href={producedByStepHref(executionId, producedRef.stepName)}
              data-testid="produced-step-link"
              className="ml-auto inline-flex shrink-0 items-center gap-1 text-[10px] text-text-secondary hover:text-primary hover:underline"
              title={
                producedRef.nodeRunId
                  ? t('PIPELINES.EXECUTIONS.DETAIL.PRODUCED_NODE_RUN', {
                      run: producedRef.nodeRunId,
                    })
                  : undefined
              }
            >
              <Workflow size={10} aria-hidden="true" />
              {t('PIPELINES.EXECUTIONS.DETAIL.PRODUCED_MADE_BY', { step: producedRef.stepName })}
            </a>
          )}
        </div>
      )}

      {/* The list, at the chip's FULL width — this is what keeps a component id
          on one line. */}
      {components.length > 0 && !denied && filesOpen && (
        <div id={filesListId} className="flex flex-col gap-0.5" data-testid="produced-components">
          {components.map((component) => (
            <ComponentRow
              key={component.componentId}
              componentRef={component}
              href={producedAssetHref(producedRef, component.componentId)}
            />
          ))}
        </div>
      )}

      {detail}
    </div>
  );
}

export interface ProducedAssetListProps {
  producedAssets: ProducedAssetRef[];
  executionId?: string;
  hideAssetLink?: boolean;
  /** Still settling → show a resolving affordance, not an empty state. */
  resolving?: boolean;
  /** Start every artifact's component list expanded. See {@link ProducedAssetChipProps.defaultExpanded}. */
  defaultExpanded?: boolean;
  /** Per-artifact slot — see {@link ProducedAssetChipProps.detail}. */
  renderDetail?: (producedRef: ProducedAssetRef) => ReactNode;
}

export function ProducedAssetList({
  producedAssets,
  executionId,
  hideAssetLink,
  resolving = false,
  defaultExpanded,
  renderDetail,
}: ProducedAssetListProps) {
  const { t } = useI18n('workflows');

  return (
    <div className="flex flex-col gap-1.5" data-testid="produced-asset-list">
      {producedAssets.map((producedRef) => (
        <ProducedAssetChip
          key={producedRefKey(producedRef)}
          producedRef={producedRef}
          executionId={executionId}
          hideAssetLink={hideAssetLink}
          defaultExpanded={defaultExpanded}
          detail={renderDetail?.(producedRef)}
        />
      ))}
      {resolving && (
        <Chip
          variant="soft"
          size="sm"
          className="animate-pulse border-dashed"
          data-testid="produced-resolving"
        >
          {t('PIPELINES.EXECUTIONS.DETAIL.PRODUCED_RESOLVING')}
        </Chip>
      )}
      {!resolving && producedAssets.length === 0 && (
        <span className="text-xs text-text-secondary">—</span>
      )}
    </div>
  );
}

/**
 * LeftObjectPanel — the object world (locked axis).
 *
 * Files · Embedded · Pipelines · Related. Anything that is a file, a
 * representation of a file, or a workflow that acts on files lives here.
 * Pipelines reuses the executions feature module (`AssetPipelinesTab` +
 * `ExecutionDetail`) — one implementation, two lenses.
 *
 * Interim bodies: Files lists real representation rows (the deck
 * build is separate); Embedded and Related render honest chrome + empty
 * states until their stories land. Never fake data.
 */

import { memo, useEffect, useMemo, useState } from 'react';
import { DEGRADED_POLL_MS } from '@/shared/realtime';
import { Files, Tags, Workflow, Network } from 'lucide-react';
import { useI18n } from '@/i18n';
import { TabbedSidePanel, type PanelTabDescriptor } from '@/shared/components/panel';
import {
  AssetPipelinesTab,
  ExecutionDetail,
  useAssetExecutions,
  useExecutionWebSocket,
} from '@/features/pipelines';
import { Dialog } from '@/shared/components/ui/primitives';
import { ProducedRepProvenance } from '../metadata/ProducedRepProvenance';
import { ProvenanceLine } from '../metadata/ProvenanceLine';
import { EmbeddedTab } from './embedded/EmbeddedTab';
import { FilesTab } from './files/FilesTab';
import { inPlayerRepresentationId } from './files/deck-utils';
import { RelatedTab } from './related/RelatedTab';
import { displayPurpose, humanizePurpose } from './files/deck-utils';
import { useAssetPlayback } from '../../api/playback';
import { isLiveSourceAsset } from '../../utils/liveSource';
import {
  useLeftPanelOpen,
  useLeftPanelWidth,
  useActiveLeftTab,
  useAssetFocus,
  useAssetDetailActions,
  usePlaybackSelection,
} from '../../store/assetDetailStore';
import { normalizeLeftPanelTab, type LeftPanelTabId } from '../../constants';
import { useSegmentEditorGuard } from '../../context/SegmentEditorGuardContext';
import type { Asset } from '../../types';

export interface LeftObjectPanelProps {
  asset: Asset;
  /** Route-aware selection handler; omitted in non-asset-detail consumers. */
  onTabChange?: (tab: LeftPanelTabId) => void;
  /** Fill a stacked tablet row without changing the stored desktop width. */
  fillWidth?: boolean;
  className?: string;
}

export const LeftObjectPanel = memo(function LeftObjectPanel({
  asset,
  onTabChange,
  fillWidth = false,
  className,
}: LeftObjectPanelProps) {
  const { t } = useI18n(['assets', 'common']);
  const isOpen = useLeftPanelOpen();
  const width = useLeftPanelWidth();
  const activeTab = useActiveLeftTab();
  // Deep-link target from `?rep=&comp=&v=` (set by the route).
  const focus = useAssetFocus();
  const { toggleLeftPanel, setLeftPanelWidth, setActiveLeftTab } = useAssetDetailActions();
  const { requestTransition } = useSegmentEditorGuard();
  const selectTab = onTabChange ?? setActiveLeftTab;

  // Per-asset Pipelines lens (one run, two lenses — DR-5). Live updates via
  // the tenant executions channel; detail opens in a drawer.
  const { data: assetExecutions = [], refetch: refetchAssetExecutions } = useAssetExecutions(
    asset.assetId
  );
  // Degrades to polling while the socket is not delivering, as the other
  // executions surfaces do (a private deployment has no reachable socket).
  const executionsLive = useExecutionWebSocket();
  useEffect(() => {
    if (!executionsLive.refetching) return;
    const id = setInterval(() => void refetchAssetExecutions(), DEGRADED_POLL_MS);
    return () => clearInterval(id);
  }, [executionsLive.refetching, refetchAssetExecutions]);
  const [openExecutionId, setOpenExecutionId] = useState<string | null>(null);
  // The rep the player resolved (▶ In player pill) — shares the playback cache.
  // A live source has no viewing proxy to resolve (it plays an HLS stream).
  const { data: playback } = useAssetPlayback(isLiveSourceAsset(asset) ? undefined : asset.assetId);
  // A file loaded from this panel overrides that. The pill answers "what am I looking at",
  // so it has to name whatever the player is ACTUALLY on: reading the resolve alone left it
  // pinned to the viewing proxy while a stem was playing, which is worse than having no pill
  // — it points confidently at the wrong deck.
  const selection = usePlaybackSelection(asset.assetId);
  const inPlayerRepId = inPlayerRepresentationId(
    selection?.representationId,
    playback?.representationId
  );

  // Friendly pipeline names for the provenance lines. The provenance graph
  // stores only a pipeline id, and these runs are already loaded for the
  // history above, so this needs no extra request. Plain derivation — the
  // React Compiler handles memoization.
  const pipelineNamesById = useMemo(() => {
    const names = new Map<string, string>();
    for (const execution of assetExecutions) {
      if (execution.pipelineId && execution.pipelineName) {
        names.set(execution.pipelineId, execution.pipelineName);
      }
    }
    return names;
  }, [assetExecutions]);

  // Which runs are ON SCREEN as run cards. A representation whose producer is in
  // here gets no standalone provenance card: the run card already names the
  // pipeline, its version, its status and the step that made the representation,
  // so the card below the list was a weaker second telling of the same thing.
  const visibleExecutionIds = useMemo(
    () => new Set(assetExecutions.map((execution) => execution.executionId)),
    [assetExecutions]
  );

  const tabs = useMemo<PanelTabDescriptor[]>(
    () => [
      {
        id: 'files',
        label: t('DETAIL.SHELL.TABS.FILES'),
        icon: Files,
        render: () => (
          <FilesTab
            asset={asset}
            inPlayerRepId={inPlayerRepId}
            focus={focus}
            executions={assetExecutions}
            onOpenPipelines={() => void requestTransition(() => selectTab('pipelines'))}
          />
        ),
      },
      {
        id: 'embedded',
        label: t('DETAIL.SHELL.TABS.EMBEDDED'),
        icon: Tags,
        render: () => <EmbeddedTab assetId={asset.assetId} inPlayerRepId={inPlayerRepId} />,
      },
      {
        id: 'pipelines',
        label: t('DETAIL.SHELL.TABS.PIPELINES'),
        icon: Workflow,
        render: () => (
          <>
            {/* Produced chips label themselves from the ref's own purposes and
                navigate by URL, so there is no rep-name map to build here and no
                open-produced callback to plumb. Each chip carries its
                representation's provenance INLINE — when it was produced and its
                lineage — because those are the only facts the executions API
                does not already put on that row. */}
            <AssetPipelinesTab
              executions={assetExecutions}
              onOpenExecution={(id) => setOpenExecutionId(id)}
              assetId={asset.assetId}
              renderProducedDetail={(producedRef) =>
                producedRef.representationId ? (
                  <ProducedRepProvenance
                    assetId={asset.assetId}
                    representationId={producedRef.representationId}
                    onOpenExecution={(id) => setOpenExecutionId(id)}
                  />
                ) : null
              }
            />
            {/* Provenance card ONLY for a representation whose producing run is
                not one of the cards above (a run beyond the fetched page, a
                draft, another asset's pipeline). For everything else the run
                card is the better telling and this renders nothing. */}
            {(asset.representations?.length ?? 0) > 0 && (
              <div className="space-y-2 px-3 pb-3">
                {(asset.representations ?? []).map((rep) => (
                  <ProvenanceLine
                    key={rep.representationId}
                    assetId={asset.assetId}
                    representationId={rep.representationId}
                    representationLabel={
                      humanizePurpose(displayPurpose(rep.purposes)) || rep.representationId
                    }
                    // The provenance graph stores only a pipeline id; this
                    // asset's own runs (already loaded for the history above)
                    // are where the friendly name lives.
                    pipelineNames={pipelineNamesById}
                    visibleExecutionIds={visibleExecutionIds}
                    onOpenExecution={(id) => setOpenExecutionId(id)}
                  />
                ))}
              </div>
            )}
          </>
        ),
      },
      {
        id: 'related',
        label: t('DETAIL.SHELL.TABS.RELATED'),
        icon: Network,
        render: () => <RelatedTab assetId={asset.assetId} />,
      },
    ],
    // `focus` belongs in the deps: the tab descriptors are memoized and both
    // FilesTab and VersionDeck are memo()'d, so a deep link arriving after the
    // first render would otherwise render against a stale closure. Same reason
    // `inPlayerRepId` is listed rather than `playback`: it is what the descriptors
    // actually read, and loading a file changes it without changing the resolve.
    [
      t,
      asset,
      assetExecutions,
      inPlayerRepId,
      focus,
      selectTab,
      requestTransition,
      pipelineNamesById,
      visibleExecutionIds,
    ]
  );

  return (
    <>
      <TabbedSidePanel
        tabs={tabs}
        activeTab={activeTab}
        onTabChange={(id) => void requestTransition(() => selectTab(normalizeLeftPanelTab(id)))}
        tablistLabel={t('DETAIL.SHELL.TABS.LEFT_ARIA_LABEL')}
        isOpen={isOpen}
        onToggle={toggleLeftPanel}
        width={width}
        onWidthChange={setLeftPanelWidth}
        minWidth={280}
        maxWidth={500}
        defaultWidth={320}
        side="left"
        resizable={!fillWidth}
        fillWidth={fillWidth}
        elevated
        ariaLabel={t('DETAIL.SHELL.TABS.LEFT_PANEL_ARIA')}
        className={className}
        idPrefix="asset-detail-left-panel"
      />

      {/* Execution detail drawer opened from the Pipelines tab. */}
      <Dialog
        isOpen={openExecutionId !== null}
        onClose={() => setOpenExecutionId(null)}
        placement="right"
        size="xl"
        aria-label={t('DETAIL.SHELL.TABS.PIPELINES')}
      >
        {openExecutionId && (
          <ExecutionDetail
            executionId={openExecutionId}
            layout="drawer"
            // This drawer was opened from a run card on THIS asset, so its
            // "Registered in catalog" section is the list the reader just
            // clicked. Scoping collapses it and drops the repeated asset id.
            scopedAssetId={asset.assetId}
          />
        )}
      </Dialog>
    </>
  );
});

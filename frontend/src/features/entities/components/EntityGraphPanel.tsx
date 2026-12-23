/**
 * `EntityGraphPanel` — the neighbourhood graph, inline beneath the relationships.
 *
 * The relationship region answers "what is this connected to". This answers "what is
 * it connected to THROUGH those things", which is the question a table of direct edges
 * structurally cannot: hop 2 is where a production's vendors and a sequence's crew
 * meet, and no amount of sorting a one-hop list will show it.
 *
 * ## SHOWN on load, and collapsible
 *
 * The graph renders with the page. It is the answer this section exists to give, and a
 * reader who has to press something to see it is a reader who mostly will not — a
 * collapsed panel is a footnote, and this is not a footnote.
 *
 * The read is kept minimal by DEPTH rather than by hiding: two hops, which is the
 * smallest depth that answers the question, with 3-5 offered as explicit cells so going
 * deeper is a deliberate act with a visible cost. Depth rides in the query key and the
 * hook holds each entry for a minute, so sweeping 2 → 3 → 2 to compare costs one read,
 * not three.
 *
 * The disclosure remains, closing rather than opening: a dense neighbourhood is a lot of
 * canvas, and a reader who wants the relationship table alone can put the graph away.
 *
 * When it IS collapsed, the body is gone from the DOM rather than hidden by CSS. A
 * disclosure that keeps its children behind `max-height: 0` — which is what the existing
 * `PanelSection` does — leaves every node button in the tab order, so a keyboard reader
 * tabs into an invisible canvas.
 *
 * ## Reading a dense neighbourhood
 *
 * Two hops out of a busy production is forty-odd nodes, which no page-width box renders
 * legibly. Three things carry that, all in the shared surface: rings that GROW and split
 * so nodes never overlap, zoom and pan for taking the canvas apart, and chips — learned
 * from the response — that narrow it in memory without another read.
 *
 * ## Why it renders the same surface as the modal
 *
 * Identical geometry, identical a11y semantics, identical four states, identical row
 * model — from `@/shared/components/graph`, with this feature's paint and copy. A
 * second inline implementation would be the third hand-rolled graph in this codebase,
 * and the first two had already drifted apart on every detail that matters (see the
 * shared package's `types.ts`).
 */

import { useId, useMemo, useState } from 'react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { ChevronRight, Network } from 'lucide-react';

import { useI18n } from '@/i18n';
import {
  DEFAULT_DEPTH,
  GraphFilterBar,
  GraphLegend,
  GraphSurface,
  NO_GRAPH_FILTER,
  filterNeighbourhood,
  fullDepthRange,
  graphFilterVocabulary,
  isFiltering,
  type GraphFilterSelection,
  type GraphNode,
  type GraphViewMode,
} from '@/shared/components/graph';
import { Button, Segment, SegmentedGroup } from '@/shared/components/ui/primitives';

import { isGraphTimeout, useEntityGraph } from '../api/graph';
import { edgeDateText } from '../view-renderer/edgeDates';
import {
  useGraphFilterLabels,
  useGraphKindLabel,
  useGraphLabels,
  useGraphLegendLabels,
} from '../view-renderer/graph/graphLabels';
import { GraphViewToggle } from '../view-renderer/graph/GraphViewToggle';
import { useEntityGraphRendering } from '../view-renderer/graph/graphRendering';
import { trackAssetNavigation, trackPivotNavigation } from '../view-renderer/telemetry';

/**
 * The inline canvas box.
 *
 * A generous MINIMUM rather than a fixed size: `layoutNeighbourhood` grows the coordinate
 * space when a hop is dense, so this is the floor for a sparse graph and the canvas scales
 * whatever the layout reports into the rendered height. 1200x620 gives a two-hop
 * neighbourhood room to be read without zooming.
 */
const PANEL_VIEWPORT = { width: 1200, height: 620 } as const;

export interface EntityGraphPanelProps {
  entityId: string;
}

export function EntityGraphPanel({ entityId }: EntityGraphPanelProps) {
  const { t } = useI18n('entities');
  const bodyId = useId();

  const [isExpanded, setIsExpanded] = useState(true);
  const [depth, setDepth] = useState(DEFAULT_DEPTH);
  const [mode, setMode] = useState<GraphViewMode>('graph');

  return (
    <section className="space-y-2" data-testid="entity-graph-panel">
      <div className="flex flex-wrap items-center justify-between gap-3">
        {/*
          The heading WRAPS the button — the APG disclosure pattern. A heading inside a
          button would be invalid (a button takes phrasing content), and a button with
          no heading would drop this section out of the document outline a screen-reader
          user navigates by.
        */}
        <h2 className="text-sm font-semibold text-text">
          <Button
            variant="unstyled"
            onPress={() => setIsExpanded((open) => !open)}
            aria-expanded={isExpanded}
            aria-controls={bodyId}
            data-testid="entity-graph-panel-toggle"
            className="flex items-center gap-1.5 text-left text-sm font-semibold text-text hover:text-accent"
          >
            <ChevronRight
              aria-hidden="true"
              className={`size-4 shrink-0 transition-transform ${isExpanded ? 'rotate-90' : ''}`}
            />
            <Network aria-hidden="true" className="size-4 text-text-secondary" />
            {t('VIEW_RENDERER.GRAPH_PANEL_TITLE')}
          </Button>
        </h2>

        {/* The controls appear with the thing they control — a depth selector above a
            collapsed panel would change a query nobody has run. */}
        {isExpanded ? (
          <div className="flex items-center gap-3">
            <GraphViewToggle mode={mode} onMode={setMode} testIdPrefix="graph-panel-view" />
            <div className="flex items-center gap-1">
              <span className="text-micro-1 uppercase tracking-[0.08em] text-ev-micro-muted">
                {t('VIEW_RENDERER.GRAPH_DEPTH')}
              </span>
              {/* A radiogroup for the same reason as the modal's: `aria-current` on a
                  button is not surfaced by shipping VoiceOver, which would leave a fill
                  colour as the only signal of which depth is active (WCAG 1.4.1). */}
              <SegmentedGroup
                aria-label={t('VIEW_RENDERER.GRAPH_DEPTH')}
                value={String(depth)}
                onChange={(value) => setDepth(Number(value))}
                data-testid="graph-panel-depth-control"
                className="gap-0.5"
              >
                {fullDepthRange().map((cell) => (
                  <Segment
                    key={cell}
                    value={String(cell)}
                    data-testid={`graph-panel-depth-${cell}`}
                    className="size-[22px] font-mono text-micro-1"
                  >
                    {cell}
                  </Segment>
                ))}
              </SegmentedGroup>
            </div>
          </div>
        ) : null}
      </div>

      <div id={bodyId}>
        {isExpanded ? (
          <EntityGraphBody
            entityId={entityId}
            depth={depth}
            mode={mode}
            onShallower={depth > 1 ? () => setDepth(depth - 1) : undefined}
          />
        ) : (
          /* Put away, not empty: the line says the graph is hidden rather than absent,
             so a reader who collapsed it can tell the difference from an entity with no
             neighbourhood — which has its own, different message on the canvas. */
          <p className="text-sm text-text-secondary" data-testid="entity-graph-panel-hint">
            {t('VIEW_RENDERER.GRAPH_PANEL_HINT')}
          </p>
        )}
      </div>
    </section>
  );
}

/**
 * Everything that costs a read, mounted only while the panel is open.
 *
 * A separate component because hooks cannot be called conditionally, and a COLLAPSED
 * panel must call none of these: `useEntityGraph` is gated by `enabled` so it would have
 * been harmless, but `useEntityGraphRendering` resolves the tenant's entity-type catalog,
 * and that `entities/types` request fired from the shell regardless of state. Collapsing
 * now stops every read this section makes, which is what makes the disclosure worth
 * having rather than merely tidy.
 */
function EntityGraphBody({
  entityId,
  depth,
  mode,
  onShallower,
}: {
  entityId: string;
  depth: number;
  mode: GraphViewMode;
  /** Switch to a shallower depth; offered when this one timed out. */
  onShallower?: () => void;
}) {
  const navigate = useNavigate();
  const labels = useGraphLabels();
  const legendLabels = useGraphLegendLabels();
  const filterLabels = useGraphFilterLabels();
  const kindLabel = useGraphKindLabel();
  const { paintNode, nodeSublabel, renderType } = useEntityGraphRendering();

  /*
    The filter is CLIENT-side, over the neighbourhood already on screen. The modal's chips
    are query parameters, which is right there — a narrower walk can reach nodes a wider
    one truncated away — but here the reader is sifting something they can already see, so
    a chip press should be instant and free rather than another traversal. Nothing is
    hidden that a re-read would reveal, because the set being filtered is the set fetched.
  */
  const [selection, setSelection] = useState<GraphFilterSelection>(NO_GRAPH_FILTER);

  const params = useMemo(() => ({ depth, relationshipTypes: [] as string[] }), [depth]);
  const query = useEntityGraph(entityId, params, true);

  const focusId = query.data?.focus?.entityId ?? '';
  // Learned from the UNFILTERED response, so a chip never deletes the chip beside it.
  const vocabulary = useMemo(() => graphFilterVocabulary(query.data), [query.data]);
  const visible = useMemo(
    () => filterNeighbourhood(query.data, focusId, selection),
    [query.data, focusId, selection]
  );

  const openNode = (node: GraphNode) => {
    // The same two signals and the same two destinations as the modal's nodes. Not one
    // call with a widened field: an assetId in `toEntityId` would be a lie in the log.
    if (node.kind === 'asset') {
      trackAssetNavigation({ fromEntityId: entityId, assetId: node.id, via: 'graph-node' });
      void navigate({ to: '/assets/$assetId', params: { assetId: node.id } });
      return;
    }
    trackPivotNavigation({ fromEntityId: entityId, toEntityId: node.id, via: 'graph-node' });
    void navigate({ to: '/metadata/entities/$entityId', params: { entityId: node.id } });
  };

  return (
    <div className="space-y-2">
      {/* Only once there is something to narrow. The bar itself hides when neither axis
          has more than one option — see `GraphFilterBar`. */}
      {query.isSuccess ? (
        <GraphFilterBar
          types={vocabulary.types}
          kinds={vocabulary.kinds}
          selection={selection}
          onSelection={setSelection}
          labels={filterLabels}
          kindLabel={kindLabel}
        />
      ) : null}

      <GraphSurface
        graph={visible}
        focusId={focusId}
        focusPresent={query.data?.focus?.present === true}
        isSettled={query.isSuccess}
        isError={query.isError}
        onRetry={() => void query.refetch()}
        isTimeout={isGraphTimeout(query.error)}
        onShallower={onShallower}
        // A filter that empties the canvas must say it is a FILTER — the reader can undo
        // that, and "this entity has no neighbourhood" would be a different, false claim.
        isFiltered={isFiltering(selection)}
        onClearFilters={() => setSelection(NO_GRAPH_FILTER)}
        mode={mode}
        labels={labels}
        viewport={PANEL_VIEWPORT}
        canvasClassName="h-[620px] w-full"
        paintNode={paintNode}
        nodeSublabel={nodeSublabel}
        renderType={renderType}
        formatDate={edgeDateText}
        onOpenNode={openNode}
      />
      <GraphLegend truncation={query.data?.truncation} mode={mode} labels={legendLabels} />
    </div>
  );
}

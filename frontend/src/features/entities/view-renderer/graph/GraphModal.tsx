/**
 * `GraphModal` — the entity's multi-hop neighborhood, read-only.
 *
 * DESIGN rows: header (title · entity subtitle · Graph|List toggle · depth control
 * · ✕) → filter bar → body → legend/cap footer.
 *
 * ## What this file is now
 *
 * An ADAPTER. The canvas, the accessible table, the row model, the ring geometry and
 * the four states live in `@/shared/components/graph`, because asset detail had grown
 * a second, thinner copy of all of it — with `role="img"` pruning its node buttons out
 * of the a11y tree, no error state, and neighbours in payload order so the ring
 * reshuffled between fetches. What stays here is what is genuinely this feature's:
 * the dialog chrome, the depth and filter controls, the entity type catalog's paint,
 * the two route literals and the two telemetry signals.
 *
 * ## The Graph|List toggle is FIRST in the tab order, and that is the AC
 *
 * *"the toggle is the first control in the modal's tab order"*. Nothing
 * before it in this subtree is focusable — the ⊞ glyph is `aria-hidden`, the title
 * and subtitle are text — so DOM order is the mechanism, and the depth group's
 * `ml-auto` keeps it visually right-aligned without moving it in the document. A
 * screen-reader user therefore meets the accessible rendering FIRST, before the
 * canvas they cannot read.
 *
 * ## List mode is a render branch, not a second read
 *
 * *"with no refetch"* and *"switching back to Graph preserves the
 * session's depth/filter state"*. Both are properties of where the state lives: one
 * `useEntityGraph` call above the branch, and `mode` as sibling state to
 * `depth`/`activeTypes`. A separate list query — or a mode that remounted the panel —
 * would satisfy the visible AC and violate it on the wire.
 *
 * ## Why the query is `enabled: isOpen`
 *
 * Rule: *"the first graph query fires on launch (never page render)"*. The modal is
 * mounted by the route so the launcher can open it, so mounting must not fetch.
 * `enabled` is the whole mechanism; nothing derived from the query may treat
 * `isPending` as "settled with nothing", because a disabled query sits at `pending` /
 * `fetchStatus: idle` indefinitely — which is why the shared surface takes
 * `isSettled` and not a negated pending flag.
 *
 * ## Session-only settings
 *
 * Depth and filters live in local state seeded from the view's graph block, and they
 * are reset when the modal closes — Rule: *"settings are session-only and reset on
 * close"*. Reset happens on the CLOSE path rather than in an effect on `isOpen`, so
 * reopening cannot momentarily paint the previous session's chips.
 */

import { useCallback, useMemo, useState } from 'react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { Network, X } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Button,
  Dialog,
  Segment,
  SegmentedGroup,
  ToggleButton,
} from '@/shared/components/ui/primitives';
import {
  GraphLegend,
  GraphSurface,
  allowedDepthCells,
  clampDepth,
  relationshipTypesIn,
  type GraphNode,
  type GraphViewMode,
} from '@/shared/components/graph';
import { isGraphTimeout, useEntityGraph } from '../../api/graph';
import { edgeDateText } from '../edgeDates';
import { trackAssetNavigation, trackPivotNavigation } from '../telemetry';
import type { ViewGraphConfig } from '../types';
import { useGraphLabels, useGraphLegendLabels } from './graphLabels';
import { GraphViewToggle } from './GraphViewToggle';
import { useEntityGraphRendering } from './graphRendering';

export interface GraphModalProps {
  entityId: string;
  isOpen: boolean;
  onClose: () => void;
  /** The resolved view's `graph` block — presentation constraints only. */
  graph: ViewGraphConfig | null | undefined;
}

/** Re-exported: this feature's tests and callers named the mode through this module. */
export type { GraphViewMode };

/** The swapped region's id. */
const BODY_REGION_ID = 'entity-graph-body';

export function GraphModal({ entityId, isOpen, onClose, graph }: GraphModalProps) {
  const { t } = useI18n('entities');
  const navigate = useNavigate();
  const labels = useGraphLabels();
  const legendLabels = useGraphLegendLabels();
  const { paintNode, nodeSublabel, renderType } = useEntityGraphRendering();

  const cells = useMemo(() => allowedDepthCells(graph), [graph]);
  const initialDepth = useMemo(() => {
    const preferred = clampDepth(graph?.defaultDepth);
    return cells.includes(preferred) ? preferred : cells[0]!;
  }, [cells, graph?.defaultDepth]);

  const [depth, setDepth] = useState(initialDepth);
  const [activeTypes, setActiveTypes] = useState<readonly string[]>([]);
  const [mode, setMode] = useState<GraphViewMode>('graph');

  const params = useMemo(() => ({ depth, relationshipTypes: activeTypes }), [depth, activeTypes]);
  const query = useEntityGraph(entityId, params, isOpen);
  // The next allowed depth below this one, offered when a read times out.
  const shallower = [...cells].reverse().find((cell) => cell < depth) ?? null;

  /**
   * The chip vocabulary, learned from the UNFILTERED response and remembered.
   *
   * A filtered response only lists the types that survived, so deriving the chips
   * from the CURRENT response would make every chip but the active one vanish the
   * moment one was pressed — stranding the reader with no way to switch directly
   * between two types.
   */
  const [vocabulary, setVocabulary] = useState<string[]>([]);
  // React's sanctioned "adjust state when the derived input changes" — a render-time
  // set, guarded so it converges in one extra pass. NOT an effect: an effect would
  // paint the filter bar once without its chips and then again with them, and
  // `react-hooks/set-state-in-effect` is right to refuse it.
  const unfiltered = activeTypes.length === 0 ? relationshipTypesIn(query.data) : null;
  if (unfiltered !== null && unfiltered.length > 0) {
    if (unfiltered.join(',') !== vocabulary.join(',')) setVocabulary(unfiltered);
  }

  const close = useCallback(() => {
    // Session-only: reset on the close path, so reopening never paints the previous
    // session's depth, chips or rendering for a frame. `mode` is a session setting
    // like the other two — the AC preserves it across a TOGGLE, not across a close.
    setDepth(initialDepth);
    setActiveTypes([]);
    setVocabulary([]);
    setMode('graph');
    onClose();
  }, [initialDepth, onClose]);

  // No reset-on-`isOpen` effect: `EntityViewRoute` mounts this component only while
  // open, so UNMOUNT is the reset and an effect watching `isOpen` would be dead code
  // that also happens to be a cascading render.

  const toggleType = (slug: string) => {
    setActiveTypes((current) =>
      current.includes(slug) ? current.filter((s) => s !== slug) : [...current, slug]
    );
  };

  const openNode = (node: GraphNode) => {
    // Rule: node click navigates to the resolved view and the modal closes; asset nodes
    // deep-link to asset detail instead.
    //
    // TWO signals, not one with a widened field: an assetId in `toEntityId` would be
    // a lie in the log, which is exactly why `trackAssetNavigation` exists as a
    // sibling rather than a parameter.
    if (node.kind === 'asset') {
      trackAssetNavigation({ fromEntityId: entityId, assetId: node.id, via: 'graph-node' });
      close();
      void navigate({ to: '/assets/$assetId', params: { assetId: node.id } });
      return;
    }
    trackPivotNavigation({ fromEntityId: entityId, toEntityId: node.id, via: 'graph-node' });
    close();
    void navigate({ to: '/metadata/entities/$entityId', params: { entityId: node.id } });
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={close}
      size="full"
      placement="center"
      aria-label={t('VIEW_RENDERER.GRAPH_TITLE')}
      // DESIGN: min(1150px, 94vw) x max-height 90vh, radius 16px. `size="full"` then
      // constrained here, because `sizeClasses` has no 1150px entry.
      className="mx-auto max-h-[90vh] w-[min(1150px,94vw)] overflow-clip rounded-2xl"
    >
      <div className="flex max-h-[90vh] flex-col" data-testid="entity-graph-modal">
        <GraphModalHeader
          title={t('VIEW_RENDERER.GRAPH_TITLE')}
          // `focus?.` as well as `data?.` — the optional chain stopped one level short,
          // so a payload without a focus node crashed the modal instead of drawing no
          // subtitle.
          subtitle={query.data?.focus?.title ?? null}
          cells={cells}
          depth={depth}
          onDepth={setDepth}
          mode={mode}
          onMode={setMode}
          onClose={close}
          depthLabel={t('VIEW_RENDERER.GRAPH_DEPTH')}
          closeLabel={t('VIEW_RENDERER.GRAPH_CLOSE')}
        />

        {vocabulary.length > 0 ? (
          <FilterBar
            label={t('VIEW_RENDERER.GRAPH_RELATIONSHIPS')}
            allLabel={t('VIEW_RENDERER.GRAPH_FILTER_ALL')}
            types={vocabulary}
            active={activeTypes}
            onToggle={toggleType}
            onAll={() => setActiveTypes([])}
          />
        ) : null}

        {/*
          A NAMED, focusable region.

          Two reasons, both found by review: (a) the toggle replaced this whole region
          with no accessible name on it, so pressing "List" was silent; (b) the region
          scrolls, and every row control is a tab stop EXCEPT on the focus and tombstone
          rows — a neighborhood of tombstones is a scroll container with no way in from
          the keyboard (WCAG 2.1.1).
        */}
        <div
          id={BODY_REGION_ID}
          role="region"
          aria-label={t('VIEW_RENDERER.GRAPH_VIEW_MODE')}
          tabIndex={0}
          data-testid="graph-modal-body"
          className="min-h-0 flex-1 overflow-auto px-4 py-2"
        >
          <GraphSurface
            graph={query.data}
            focusId={query.data?.focus?.entityId ?? ''}
            focusPresent={query.data?.focus?.present === true}
            isSettled={query.isSuccess}
            isError={query.isError}
            onRetry={() => void query.refetch()}
            isTimeout={isGraphTimeout(query.error)}
            onShallower={shallower === null ? undefined : () => setDepth(shallower)}
            isFiltered={activeTypes.length > 0}
            onClearFilters={() => setActiveTypes([])}
            mode={mode}
            labels={labels}
            paintNode={paintNode}
            nodeSublabel={nodeSublabel}
            renderType={renderType}
            formatDate={edgeDateText}
            onOpenNode={openNode}
          />
        </div>

        {/* The mode change announced. Selection is a STATE on an already-focused
            control, not an event, so nothing else would say the region behind the
            toggle has been replaced. */}
        <p role="status" className="sr-only" data-testid="graph-mode-status">
          {mode === 'list'
            ? t('VIEW_RENDERER.GRAPH_RENDERING_LIST')
            : t('VIEW_RENDERER.GRAPH_RENDERING_GRAPH')}
        </p>

        <GraphLegend truncation={query.data?.truncation} mode={mode} labels={legendLabels} />
      </div>
    </Dialog>
  );
}

function GraphModalHeader({
  title,
  subtitle,
  cells,
  depth,
  onDepth,
  mode,
  onMode,
  onClose,
  depthLabel,
  closeLabel,
}: {
  title: string;
  subtitle: string | null;
  cells: number[];
  depth: number;
  onDepth: (depth: number) => void;
  mode: GraphViewMode;
  onMode: (mode: GraphViewMode) => void;
  onClose: () => void;
  depthLabel: string;
  closeLabel: string;
}) {
  return (
    <div className="flex flex-wrap items-center gap-3 border-b border-surface-border px-4 py-3">
      <Network aria-hidden="true" className="size-4 text-text-secondary" />
      <h2 className="text-sm font-extrabold text-text">{title}</h2>
      {subtitle !== null ? (
        <span data-testid="graph-modal-subtitle" className="text-micro-1 text-ev-micro-muted">
          {subtitle}
        </span>
      ) : null}

      {/*
        FIRST focusable thing in the dialog — the AC is about the tab order, so it is
        DOM position that satisfies it, and everything above is inert text.
      */}
      <GraphViewToggle mode={mode} onMode={onMode} />

      <div className="ml-auto flex items-center gap-1">
        {/*
          The visible "DEPTH" text sits OUTSIDE the group, and the group repeats it as
          its `aria-label`. Same string either way; putting the span inside a radiogroup
          would make it a stray non-radio child of the set.
        */}
        <span className="text-micro-1 uppercase tracking-[0.08em] text-ev-micro-muted">
          {depthLabel}
        </span>
        {/*
          A radiogroup, not a row of buttons with `aria-current`. `aria-current` is a
          navigation-set marker that shipping VoiceOver does not surface on a
          `<button>`, and where it is not surfaced the only difference between the
          active cell and the others is a fill colour (WCAG 1.4.1).
        */}
        <SegmentedGroup
          aria-label={depthLabel}
          value={String(depth)}
          onChange={(value) => onDepth(Number(value))}
          data-testid="graph-depth-control"
          className="gap-0.5"
        >
          {cells.map((cell) => (
            <Segment
              key={cell}
              value={String(cell)}
              data-testid={`graph-depth-${cell}`}
              className="size-[22px] font-mono text-micro-1"
            >
              {cell}
            </Segment>
          ))}
        </SegmentedGroup>
      </div>

      <Button
        variant="ghost"
        size="sm"
        onPress={onClose}
        aria-label={closeLabel}
        data-testid="graph-modal-close"
        className="size-7 min-w-0"
        /*
          INLINE padding, not a `p-0` class.

          `Button` composes its classes with `clsx`, NOT `tailwind-merge`, so a caller's
          `p-0` does not replace the size variant's `px-3 py-1.5` — both land in the
          class list and the winner is decided by STYLESHEET order, which Tailwind gives
          to the more specific `px`/`py`. Measured on the deployment: this button was
          28px wide with 12px of horizontal padding, so the 14px glyph was squeezed to
          **2px** — a close affordance nobody can see.
        */
        style={{ padding: 0 }}
      >
        <X aria-hidden="true" className="size-3.5" />
      </Button>
    </div>
  );
}

function FilterBar({
  label,
  allLabel,
  types,
  active,
  onToggle,
  onAll,
}: {
  label: string;
  allLabel: string;
  types: string[];
  active: readonly string[];
  onToggle: (slug: string) => void;
  onAll: () => void;
}) {
  return (
    <div
      className="flex flex-wrap items-center gap-1.5 border-b border-surface-border px-4 py-2"
      data-testid="graph-filter-bar"
    >
      <span className="text-micro-1 uppercase tracking-[0.08em] text-ev-micro-muted">{label}</span>
      {/*
        "All" is not a chip among equals: it is the CLEARED state, so it reads active
        exactly when no type is selected and pressing it clears rather than adds. That
        is what reconciles it with the multi-toggle chips instead of letting "All +
        Locations" become a contradictory selection.
      */}
      <Button
        variant={active.length === 0 ? 'primary' : 'ghost'}
        size="sm"
        onPress={onAll}
        aria-current={active.length === 0 ? 'true' : undefined}
        data-testid="graph-filter-all"
        className="h-6 min-w-0 rounded-full text-micro-1"
        style={{ paddingInline: 10, paddingBlock: 0 }}
      >
        {allLabel}
      </Button>
      {/*
        Real `ToggleButton`s: a multi-select filter chip IS a toggle, so `aria-pressed` and
        the selected treatment come from the primitive and the theme rather than from this
        component's opinion. "All" above stays a `Button` because it is the CLEARED state,
        not a toggle — hence `aria-current`.
      */}
      {types.map((slug) => (
        <ToggleButton
          key={slug}
          size="sm"
          isSelected={active.includes(slug)}
          onChange={() => onToggle(slug)}
          data-testid={`graph-filter-${slug}`}
          className="h-6 min-w-0 rounded-full font-mono text-micro-1"
          style={{ paddingInline: 10, paddingBlock: 0 }}
        >
          {slug}
        </ToggleButton>
      ))}
    </div>
  );
}

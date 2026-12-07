/**
 * The body of a graph surface: the honest states, then whichever rendering `mode`
 * selects.
 *
 * ## The state gates are SHARED between the two renderings, deliberately
 *
 * A list that drew its own empty/error states would be free to disagree with the
 * canvas about whether the neighbourhood is empty — the reader would toggle and see
 * two different answers to one question. So every gate below runs before the branch,
 * and both renderings consume the same `graph`.
 *
 * ## Why the query is destructured into flags instead of passed whole
 *
 * This took `query: ReturnType<typeof useEntityGraph>` and read six fields off it,
 * which meant the shared body was typed against one feature's hook: a second
 * consumer with its own hook could not satisfy the prop without impersonating the
 * first. The flags below are the entire surface it ever used.
 *
 * `isSettled` rather than "not pending": a query held by `enabled` sits at pending
 * forever, so "there is nothing here" may only be claimed once a response has
 * actually landed. Getting this wrong renders the empty state on a surface that has
 * not asked the server anything yet.
 */

import { useMemo } from 'react';

import { Button, Spinner } from '@/shared/components/ui/primitives';

import { GraphCanvas } from './GraphCanvas';
import { GraphRows } from './GraphRows';
import { layoutNeighbourhood, VIEW_H, VIEW_W } from './graphLayout';
import { buildGraphList } from './graphListModel';
import type { GraphSurfaceLabels } from './labels';
import type {
  GraphNeighbourhood,
  GraphNode,
  GraphNodePaint,
  GraphViewMode,
  GraphViewport,
} from './types';

export interface GraphSurfaceProps {
  graph: GraphNeighbourhood | undefined;
  /** The centre of the layout. The caller knows what its page is about. */
  focusId: string;
  /**
   * Whether the focus vertex itself came back.
   *
   * Separate from `graph`, because a payload can legitimately contain nodes while
   * the focus is absent (a deleted record still referenced by its neighbours), and
   * that is the empty state rather than a graph drawn around a hole.
   */
  focusPresent: boolean;
  /** A response has landed. NOT `!isPending` — see the module doc. */
  isSettled: boolean;
  isError: boolean;
  onRetry: () => void;
  /** The failure was a timeout. The error then says so, and offers `onShallower`. */
  isTimeout?: boolean;
  /** Switch to a shallower depth. Offered only on a timeout, and only when given. */
  onShallower?: () => void;
  /** Whether a filter is narrowing the read, which changes what "empty" means. */
  isFiltered?: boolean;
  onClearFilters?: () => void;
  mode: GraphViewMode;
  labels: GraphSurfaceLabels;
  viewport?: GraphViewport;
  /** Tailwind height for the canvas box. */
  canvasClassName?: string;
  paintNode: (node: GraphNode, isFocus: boolean) => GraphNodePaint;
  nodeSublabel: (node: GraphNode) => string;
  renderType: (node: GraphNode) => React.ReactNode;
  formatDate: (value: string) => string;
  onOpenNode: (node: GraphNode) => void;
}

export function GraphSurface({
  graph,
  focusId,
  focusPresent,
  isSettled,
  isError,
  onRetry,
  isTimeout = false,
  onShallower,
  isFiltered = false,
  onClearFilters,
  mode,
  labels,
  viewport = { width: VIEW_W, height: VIEW_H },
  canvasClassName,
  paintNode,
  nodeSublabel,
  renderType,
  formatDate,
  onOpenNode,
}: GraphSurfaceProps) {
  /*
    The layout reports the box it NEEDS, which may be larger than the minimum this surface
    asked for — a dense hop grows its ring rather than packing nodes on top of each other,
    so the coordinate space grows with it and the canvas scales that into the room it has.
  */
  const layout = useMemo(
    () => layoutNeighbourhood(graph, focusId, viewport),
    [graph, focusId, viewport]
  );
  const positioned = layout.nodes;
  const rows = useMemo(() => buildGraphList(graph, focusId), [graph, focusId]);

  if (isError) {
    // A backend failure renders a SURFACE-SCOPED error with retry that never blocks
    // the page. The page around it is already rendered and stays.
    return (
      <div
        className="flex flex-col items-center gap-2 p-10 text-center"
        data-testid="graph-error"
        data-timeout={isTimeout ? 'true' : undefined}
        role="alert"
      >
        <p className="text-xs font-medium text-text-secondary">
          {isTimeout && labels.timeout ? labels.timeout : labels.error}
        </p>
        <p className="text-micro-1 text-ev-micro-muted">
          {isTimeout && labels.timeoutDesc ? labels.timeoutDesc : labels.errorDesc}
        </p>
        <div className="flex gap-2">
          {isTimeout && onShallower && labels.shallower ? (
            <Button variant="primary" size="sm" onPress={onShallower} data-testid="graph-shallower">
              {labels.shallower}
            </Button>
          ) : null}
          <Button variant="secondary" size="sm" onPress={onRetry}>
            {labels.retry}
          </Button>
        </div>
      </div>
    );
  }

  if (!isSettled) {
    return (
      <div className="flex items-center justify-center gap-2 p-10" data-testid="graph-pending">
        <Spinner size="sm" />
        <span className="text-micro-1 text-ev-micro-muted">{labels.loading}</span>
      </div>
    );
  }

  /*
    NO EDGES is the emptiness the reader is being told about, and it has two causes
    that must not share one message.

    A server walk starts at the focus and applies the relationship-type filter BEFORE
    walking, so filtering to a type that touches nothing incident to the focus returns
    `nodes: [focus], edges: []` — which a naive gate lets through as a one-row table of
    em-dashes under a caption promising every node and relationship. And it is
    reachable from the UI, because the chip vocabulary is learned from the UNFILTERED
    response and therefore offers types that only appear deeper out.

    So: a filtered dead end says it is filtered and offers the way back, and only a
    genuinely unconnected record gets the empty-neighbourhood state.
  */
  const edgeCount = Array.isArray(graph?.edges) ? graph.edges.length : 0;
  if (edgeCount === 0 && isFiltered) {
    return (
      <div
        className="flex flex-col items-center gap-2 p-10 text-center"
        data-testid="graph-filtered-empty"
      >
        <p className="text-xs font-medium text-text-secondary">{labels.filteredEmpty}</p>
        <p className="text-micro-1 text-ev-micro-muted">{labels.filteredEmptyDesc}</p>
        {onClearFilters ? (
          <Button variant="secondary" size="sm" onPress={onClearFilters}>
            {labels.filterClear}
          </Button>
        ) : null}
      </div>
    );
  }

  if (positioned.length === 0 || edgeCount === 0 || !focusPresent) {
    return (
      <div className="flex flex-col items-center gap-1 p-10 text-center" data-testid="graph-empty">
        <p className="text-xs font-medium text-text-secondary">{labels.empty}</p>
        <p className="text-micro-1 text-ev-micro-muted">{labels.emptyDesc}</p>
      </div>
    );
  }

  if (mode === 'list') {
    // The same `graph` the canvas would have drawn — one read, two renderings.
    return (
      <GraphRows
        rows={rows}
        labels={labels}
        truncation={graph?.truncation ?? null}
        onOpenNode={onOpenNode}
        renderType={renderType}
        formatDate={formatDate}
      />
    );
  }

  return (
    <GraphCanvas
      positioned={positioned}
      edges={graph?.edges ?? []}
      labels={labels}
      viewport={layout.viewport}
      className={canvasClassName}
      paintNode={paintNode}
      nodeSublabel={nodeSublabel}
      onOpenNode={onOpenNode}
    />
  );
}

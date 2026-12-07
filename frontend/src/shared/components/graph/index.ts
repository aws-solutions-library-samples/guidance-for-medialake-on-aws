/**
 * A domain-neutral graph surface: canvas, accessible table, states, depth vocabulary.
 *
 * Consumers supply their own read, their own copy, their own node paint and their own
 * navigation; this package owns the geometry, the row model, the a11y semantics and
 * the four states. See `types.ts` for why the contract is shaped the way it is and
 * `labels.ts` for why the copy is injected rather than read from a namespace.
 */

export { GraphCanvas, type GraphCanvasProps } from './GraphCanvas';
export { GraphFilterBar, type GraphFilterBarProps } from './GraphFilterBar';
export { GraphLegend, type GraphLegendProps } from './GraphLegend';
export { GraphRows, type GraphRowsProps } from './GraphRows';
export { GraphSurface, type GraphSurfaceProps } from './GraphSurface';
export {
  DEFAULT_DEPTH,
  MAX_DEPTH,
  allowedDepthCells,
  clampDepth,
  fullDepthRange,
} from './graphDepth';
export {
  NO_GRAPH_FILTER,
  filterNeighbourhood,
  graphFilterVocabulary,
  isFiltering,
  type GraphFilterSelection,
} from './graphFilter';
export {
  EDGE_LABEL_FRACTIONS,
  NODE_ARC_FOOTPRINT,
  RING_RADII,
  TRUNCATION_CHIP_OFFSET,
  TRUNCATION_CHIP_RADIUS,
  VIEW_H,
  VIEW_W,
  edgeLabel,
  edgeLabelPosition,
  hopDepths,
  isTimeAnchored,
  layoutGraph,
  layoutNeighbourhood,
  relationshipTypesIn,
  type GraphLayout,
  type PositionedNode,
} from './graphLayout';
export {
  buildGraphList,
  edgeRange,
  type EdgeRange,
  type GraphListRow,
  type GraphRowDirection,
  type GraphRowKind,
} from './graphListModel';
export type { GraphFilterLabels, GraphLegendLabels, GraphSurfaceLabels } from './labels';
export type {
  GraphEdge,
  GraphNeighbourhood,
  GraphNode,
  GraphNodeKind,
  GraphNodePaint,
  GraphTruncation,
  GraphViewMode,
  GraphViewport,
} from './types';

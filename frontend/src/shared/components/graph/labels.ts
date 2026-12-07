/**
 * Every string a graph surface renders, injected by its caller.
 *
 * ## Why the copy is a prop and not a `useI18n` call inside these components
 *
 * The obvious alternative was a `graph` translation namespace that the shared
 * components read directly. It was rejected: a shared component that reaches into a
 * namespace decides who owns its copy, and the two existing consumers already own
 * theirs — the entity view's ~48 keys live under `entities:VIEW_RENDERER.GRAPH_*`
 * and asset detail's under `assets:DETAIL.SHELL.RELATED.GRAPH.*`. Moving both into a
 * third namespace would rewrite two locale files and every graph test's i18n mock to
 * change nothing a reader can see.
 *
 * Injection also buys the tests: a surface rendered with a plain object asserts on
 * real sentences, with no i18n provider and no `t`-returns-the-key mock pretending
 * "VIEW_RENDERER.GRAPH_EMPTY" is a message.
 *
 * ## Interpolated strings are FUNCTIONS
 *
 * `withheld`, `caption` and `range` take values, and passing them as pre-formatted
 * strings would force the caller to format before it knows the row. They are typed
 * as functions taking the values, so the caller keeps its own interpolation (and its
 * plural rules — `withheld` is a count, and "1 more relationship" is not "1 more
 * relationships" in any language this ships in).
 */

export interface GraphSurfaceLabels {
  loading: string;
  error: string;
  errorDesc: string;
  retry: string;
  /** Shown when the read timed out, which a shallower depth can avoid. */
  timeout?: string;
  timeoutDesc?: string;
  /** The button that switches to a shallower depth. */
  shallower?: string;
  empty: string;
  emptyDesc: string;
  filteredEmpty: string;
  filteredEmptyDesc: string;
  filterClear: string;

  /** The SVG's accessible name. */
  canvasLabel: string;
  /** Zoom controls. Real buttons with names — the canvas is not keyboard-zoomable. */
  zoomIn: string;
  zoomOut: string;
  zoomReset: string;
  /** Fallback for a node with no title. */
  untitled: string;
  /** Appended to a tombstoned node's name, so the marking is TEXT and not styling. */
  tombstone: string;

  listCaption: string;
  listCaptionTruncated: (vars: { loaded: number; total: number }) => string;
  columnName: string;
  columnType: string;
  columnDirection: string;
  columnRelationship: string;
  columnRange: string;
  columnConnected: string;
  columnHop: string;
  directionOutgoing: string;
  directionIncoming: string;
  /** The "you are here" marker on the focus row. */
  focusMarker: string;
  rangeBoth: (vars: { start: string; end: string }) => string;
  rangeFrom: (vars: { start: string }) => string;
  rangeUntil: (vars: { end: string }) => string;
  withheld: (count: number) => string;
}

/**
 * The legend's copy, separate because a surface may render no legend.
 *
 * The inline panel omits it: at 2 hops on a detail page the dashes and the `+N`
 * chips are usually absent, and a legend explaining marks that are not on screen is
 * the same dead affordance this component set refuses elsewhere.
 */
export interface GraphLegendLabels {
  timeAnchored: string;
  truncation: string;
  /** "Click a node to open it" — graph mode. */
  click: string;
  /** "Click a row to open it" — list mode, where there are no nodes. */
  rowClick: string;
  /** Renders the loaded/total/cap sentence. `loaded` is rendered separately. */
  cap: (vars: { total: number; cap: number }) => string;
}

/**
 * The filter bar's copy.
 *
 * The AXIS names only. The chip labels are the data itself — a relationship type slug and
 * a node kind — which is deliberate: a chip reading `crewedBy` names the thing the edge
 * labels also read, and translating one without the other would break that correspondence.
 */
export interface GraphFilterLabels {
  /** The cleared state on either axis. */
  all: string;
  /** The relationship-type axis. */
  relationships: string;
  /** The node-kind axis. */
  kinds: string;
}

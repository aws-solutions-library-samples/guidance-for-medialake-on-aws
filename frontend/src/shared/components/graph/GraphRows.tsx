/**
 * The neighbourhood as a navigable table — the accessible twin of the canvas.
 *
 * Not a summary of it: it renders **every node and every edge** the same response
 * carried, from the same cache entry, so switching modes issues no request. See
 * `graphListModel.ts` for the row model and the two rows an edge list would lose.
 *
 * ## A plain semantic `<table>`, not the DataGrid
 *
 * `DataGrid` syncs its state to the page's search params, offers selection and edit
 * affordances a read-only surface must not, and wants an infinite query this
 * endpoint does not have. Inside a modal the first objection is worse still — grid
 * state in the URL would outlive the modal that owns it, and these settings are
 * session-only.
 *
 * ## The row's control is a BUTTON, not a link
 *
 * Rows navigate like nodes: one injected `onOpenNode` for both, which is what makes
 * that claim literally true and keeps a single path for both modes. The cost, stated
 * rather than hidden: no middle-click-to-new-tab from a graph row, exactly as on the
 * canvas.
 *
 * ## Why the "connected to" end is text, not a second link
 *
 * Every anchor node is itself the subject of some other row (the focus is the head
 * row; every other node arrives with the edge that reached it), so linking both ends
 * would double the tab stops without reaching anything new.
 */

import type { ReactNode } from 'react';

import { Button } from '@/shared/components/ui/primitives';

import { edgeRange, type GraphListRow } from './graphListModel';
import type { GraphSurfaceLabels } from './labels';
import type { GraphNode, GraphTruncation } from './types';

const CELL = 'px-2 py-1.5 align-middle';
const HEAD_CELL = `${CELL} text-micro-1 font-extrabold uppercase tracking-[0.08em] text-text-secondary`;

/** An em-dash cell — "nothing here", never a blank that looks broken. */
function EmptyCell() {
  return (
    <span aria-hidden="true" className="text-ev-micro-muted">
      {'\u2014'}
    </span>
  );
}

export interface GraphRowsProps {
  rows: readonly GraphListRow[];
  labels: GraphSurfaceLabels;
  truncation?: GraphTruncation | null;
  onOpenNode: (node: GraphNode) => void;
  /**
   * The TYPE cell. Injected because "type" is the most domain-specific column in the
   * table: an entity node's subtype resolves against a tenant's type catalog and
   * gets an identity hue, while an asset node's is a media type that must NOT be
   * presented as though the tenant had modelled it.
   */
  renderType: (node: GraphNode) => ReactNode;
  /**
   * How to render a stored date bound. Injected because these are stored verbatim —
   * a bound may be `2024`, `2024-05-01` or a full datetime — and the correct
   * rendering is a caller-side concern that has already shipped two bugs (bare-year
   * and date-only timezone shifts).
   */
  formatDate: (value: string) => string;
}

export function GraphRows({
  rows,
  labels,
  truncation,
  onOpenNode,
  renderType,
  formatDate,
}: GraphRowsProps) {
  return (
    <table data-testid="graph-list" className="w-full border-collapse text-left text-xs">
      {/* The table needs its own name: a dialog's `aria-label` names the modal, not
          this grid, and a screen-reader user landing here from the toggle has no other
          way to know what the rows are.

          When the server truncated, the caption must NOT promise "every node and
          relationship" — the honest numbers live in the footer, outside the table, so a
          reader navigating by caption would never meet them. */}
      <caption className="sr-only" data-testid="graph-list-caption">
        {truncation?.nodes.truncated
          ? labels.listCaptionTruncated({
              loaded: truncation.nodes.loaded,
              total: truncation.nodes.total,
            })
          : labels.listCaption}
      </caption>
      <thead>
        <tr className="border-b border-surface-border">
          <th scope="col" className={HEAD_CELL}>
            {labels.columnName}
          </th>
          <th scope="col" className={HEAD_CELL}>
            {labels.columnType}
          </th>
          <th scope="col" className={HEAD_CELL}>
            {labels.columnDirection}
          </th>
          <th scope="col" className={HEAD_CELL}>
            {labels.columnRelationship}
          </th>
          <th scope="col" className={HEAD_CELL}>
            {labels.columnRange}
          </th>
          <th scope="col" className={HEAD_CELL}>
            {labels.columnConnected}
          </th>
          <th scope="col" className={HEAD_CELL}>
            {labels.columnHop}
          </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <GraphRowCells
            key={row.key}
            row={row}
            labels={labels}
            onOpenNode={onOpenNode}
            renderType={renderType}
            formatDate={formatDate}
          />
        ))}
      </tbody>
    </table>
  );
}

/**
 * A row's test/DOM handle.
 *
 * Keyed by subject AND edge, because a node is the subject of one row per
 * relationship it arrived on — a hop-2 node joined to two hop-1 nodes produces two
 * rows. Keying the handles on the subject alone would put duplicate `data-testid`s in
 * the DOM and make `getByTestId` ambiguous for exactly the shape the list exists to
 * render.
 */
function rowHandle(row: GraphListRow): string {
  return `${row.subject.id}${row.edge ? `-${row.edge.id}` : ''}`;
}

function GraphRowCells({
  row,
  labels,
  onOpenNode,
  renderType,
  formatDate,
}: {
  row: GraphListRow;
  labels: GraphSurfaceLabels;
  onOpenNode: (node: GraphNode) => void;
  renderType: (node: GraphNode) => ReactNode;
  formatDate: (value: string) => string;
}) {
  const range = edgeRange(row.edge);
  const title = row.subject.title ?? labels.untitled;
  const handle = rowHandle(row);
  // Per NODE, not per row: `showsWithheld` is true on exactly one row per subject.
  const withheld = row.showsWithheld ? row.subject.undisplayedEdgeCount : 0;

  return (
    <tr
      data-testid={`graph-list-row-${handle}`}
      data-subject-id={row.subject.id}
      data-row-kind={row.kind}
      data-hop={row.hop ?? ''}
      className="border-b border-surface-border last:border-0 hover:bg-surface-bg-hover"
    >
      {/* `scope="row"` so every cell is announced against the thing it describes. */}
      <th scope="row" className={`${CELL} font-normal`}>
        <span className="flex flex-wrap items-center gap-1.5">
          <SubjectName
            row={row}
            title={title}
            handle={handle}
            onOpenNode={onOpenNode}
            focusLabel={labels.focusMarker}
            tombstoneLabel={labels.tombstone}
          />
          {withheld > 0 ? (
            /*
              The canvas draws this node a `+N` chip. Without the same count here, the
              ACCESSIBLE rendering would quietly carry less than the visual one — and
              the reader who cannot see the chip is precisely the reader this mode
              exists for. Compact for the eye, full sentence for the reader.
            */
            <span
              data-testid={`graph-list-withheld-${handle}`}
              data-withheld={withheld}
              className="font-mono text-micro-1 text-ev-micro-muted"
            >
              <span aria-hidden="true">{`+${withheld}`}</span>
              <span className="sr-only">{labels.withheld(withheld)}</span>
            </span>
          ) : null}
        </span>
      </th>

      <td className={CELL} data-testid={`graph-list-type-${handle}`}>
        {renderType(row.subject)}
      </td>

      <td className={CELL} data-direction={row.direction ?? ''}>
        {row.direction === null ? (
          <EmptyCell />
        ) : (
          <span className="whitespace-nowrap text-micro-1 text-text-secondary">
            <span aria-hidden="true" className="mr-1 font-mono">
              {row.direction === 'outgoing' ? '\u2192' : '\u2190'}
            </span>
            {row.direction === 'outgoing' ? labels.directionOutgoing : labels.directionIncoming}
          </span>
        )}
      </td>

      <td className={CELL}>
        {row.edge === null ? (
          <EmptyCell />
        ) : (
          <span className="font-mono text-micro-1 text-text-secondary">
            {row.edge.relationshipType}
          </span>
        )}
      </td>

      <td className={CELL} data-testid={`graph-list-range-${handle}`}>
        {/* Localized rather than punctuated: a lone date under a "Range" header could
            be either bound, and a trailing dash does not translate. */}
        {range.kind === 'none' ? (
          <EmptyCell />
        ) : (
          <span className="whitespace-nowrap font-mono text-micro-1 text-text-secondary">
            {range.kind === 'both'
              ? labels.rangeBoth({
                  start: formatDate(range.start),
                  end: formatDate(range.end),
                })
              : range.kind === 'from'
                ? labels.rangeFrom({ start: formatDate(range.start) })
                : labels.rangeUntil({ end: formatDate(range.end) })}
          </span>
        )}
      </td>

      <td className={CELL}>
        {row.anchor === null ? (
          <EmptyCell />
        ) : (
          <span
            title={row.anchor.title ?? labels.untitled}
            className="block max-w-[22ch] truncate text-micro-1 text-text-secondary"
          >
            {row.anchor.title ?? labels.untitled}
          </span>
        )}
      </td>

      <td className={`${CELL} font-mono text-micro-1 text-text-secondary`}>
        {row.hop === null ? <EmptyCell /> : row.hop}
      </td>
    </tr>
  );
}

/**
 * The name cell's control — a button, a "you are here" label, or dead text.
 *
 * Three cases, and only one of them navigates:
 *
 * - **the focus** gets no control. A link to the page the reader is already on is a
 *   dead affordance, and the row is here to anchor the reading rather than to go
 *   anywhere.
 * - **a tombstone** gets no control either, and this one is not cosmetic: a detail
 *   route resolves the record and renders a not-found screen when it is gone, so a
 *   live control on a tombstone lands the reader on a 404. The rule is "retained and
 *   MARKED, never dropped, and never a link".
 * - **everything else** is a button that navigates exactly like a canvas node.
 */
function SubjectName({
  row,
  title,
  handle,
  onOpenNode,
  focusLabel,
  tombstoneLabel,
}: {
  row: GraphListRow;
  title: string;
  handle: string;
  onOpenNode: (node: GraphNode) => void;
  focusLabel: string;
  tombstoneLabel: string;
}) {
  if (row.kind === 'focus') {
    return (
      <>
        <span data-testid="graph-list-focus-name" className="font-semibold text-text">
          {title}
        </span>
        <span className="text-micro-1 uppercase tracking-[0.08em] text-ev-micro-muted">
          {focusLabel}
        </span>
      </>
    );
  }

  if (row.subject.tombstone) {
    return (
      <span
        data-testid={`graph-list-name-${handle}`}
        data-tombstone="true"
        title={title}
        className="max-w-[26ch] truncate italic opacity-70"
      >
        {title}
        {/*
          The marking must be TEXT, not `italic opacity-70` and a `data-` attribute.
          Style is invisible to a screen reader and a data attribute is invisible to
          everything, so without this the only difference from a live row is the
          ABSENCE of a button — and an absence is not a signal.
        */}
        <span className="sr-only">{tombstoneLabel}</span>
      </span>
    );
  }

  return (
    /*
      The PRIMITIVE, `variant="unstyled"` — documented for exactly this case (a custom
      pressable that needs RAC press/aria wiring without button chrome).

      A hand-rolled `<button>` here set its focus ring to raw `var(--color-primary)`.
      `--color-focus-ring` is NOT a synonym: it is derived by pushing lightness
      against the worse of the two backdrops until it clears 3:1 (WCAG 1.4.11) and is
      gated in `contrast-audit.test.ts`. So the only control in the ACCESSIBLE
      rendering had the one focus indicator no gate measures.
    */
    <Button
      variant="unstyled"
      onPress={() => onOpenNode(row.subject)}
      data-testid={`graph-list-open-${handle}`}
      className="max-w-[26ch] truncate text-left font-semibold text-accent hover:underline"
    >
      {title}
    </Button>
  );
}

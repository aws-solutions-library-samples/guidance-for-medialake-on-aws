/**
 * `entity-graph` — the related entities, INLINE, as a table or as a graph.
 *
 * ## Why this exists beside `graph-launcher`
 *
 * The launcher is a button: it opens the neighbourhood in a modal. This is the same
 * surface on the page. Both are legal in one view and neither implies the other —
 * a page can invite (launcher), embed (this), or do both.
 *
 * It is also the only section that answers "everything this entity is related to".
 * Every `relationship-list` / `relationship-table` section is ONE
 * (relationshipType, direction) group by construction, which is right for a
 * named section like Participants and structurally unable to be a whole-entity
 * table. `EntityGraphPanel` reads `GET /entities/{id}/graph`, so its rows are every
 * type at once — with a Type column — and its Graph|List toggle is what makes the
 * same read serve both the table reading and the graph reading.
 *
 * ## It takes no configuration, deliberately
 *
 * Depth, the offered depth range and the table/graph mode are READER state on the
 * panel, not authored values. This is the surface where a reader sweeps depth to
 * compare neighbourhoods (the panel's own doc: "sweeping 2 → 3 → 2 to compare costs
 * one read, not three"), and an authored ceiling would freeze exactly that.
 * `graph.defaultDepth` / `graph.allowedDepths` stay the MODAL's presentation
 * constraints — the two surfaces are configured where each is launched from.
 *
 * No `relationshipProfile` either, which the backend contract states as an inert-config
 * rule: this section is every relationship type at once.
 *
 * ## A thin wrapper, on purpose
 *
 * `EntityGraphPanel` already renders this exact surface inline, is used by the
 * retained legacy screen, and shares its geometry and a11y semantics with the modal
 * through `@/shared/components/graph`. Registering it is the whole change; a second
 * inline implementation would be the codebase's fourth hand-rolled graph.
 */

import { EntityGraphPanel } from '../../components/EntityGraphPanel';
import type { ViewComponentProps } from '../componentContract';

export function EntityGraphSection({ entityId }: ViewComponentProps) {
  return <EntityGraphPanel entityId={entityId} />;
}

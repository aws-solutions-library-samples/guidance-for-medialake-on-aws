/**
 * rewire — which links a change in the draft would remove.
 *
 * An output port with `fires_when` fires only in some configurations. When the draft
 * stops a port that fires in the saved configuration, every edge leaving it is removed on
 * Save (`planPanelCommit` does the removal). This module says so before Save, on the box
 * of the parameter that caused it: the changed parameters the stopping port's rule reads.
 *
 * Pure: no store, no React.
 */

import type { NodeConnection } from '../../api/nodeTypes';
import { fires } from '../../utils/nodeConditions';
import { sameValue } from './panelDraft';
import { conditionFields, tryCondition } from './panelText';

export interface RewireEdge {
  id: string;
  sourceHandle?: string | null;
  /** The display name of the step the edge leads to. */
  targetLabel: string;
}

export interface RewireNote {
  /** The parameter whose change causes it. */
  field: string;
  /** Ports that stop firing, with edges on them. */
  from: string[];
  /** Ports that start firing. */
  to: string[];
  /** The steps whose links are removed. */
  steps: string[];
  edgeIds: string[];
}

export function rewireNotes(
  outputs: readonly NodeConnection[],
  baseline: Record<string, unknown>,
  draft: Record<string, unknown>,
  defaults: Record<string, unknown>,
  edges: readonly RewireEdge[]
): RewireNote[] {
  const stopping = outputs.filter(
    (port) => fires(port, baseline, defaults) && !fires(port, draft, defaults)
  );
  const starting = outputs
    .filter((port) => !fires(port, baseline, defaults) && fires(port, draft, defaults))
    .map((port) => port.label ?? port.name);

  const byField = new Map<string, RewireNote>();
  for (const port of stopping) {
    const leaving = edges.filter((e) => e.sourceHandle === port.name);
    if (leaving.length === 0) continue;
    const changed = conditionFields(tryCondition(port.firesWhen) ?? { all: [] }).filter(
      (name) => !sameValue(baseline[name], draft[name])
    );
    // A port can stop because of a field its rule does not name (a derived input): the
    // note then goes on the first field its rule names.
    const fields = changed.length
      ? changed
      : conditionFields(tryCondition(port.firesWhen) ?? { all: [] }).slice(0, 1);
    for (const field of fields) {
      const note = byField.get(field) ?? { field, from: [], to: starting, steps: [], edgeIds: [] };
      note.from.push(port.label ?? port.name);
      for (const edge of leaving) {
        if (!note.edgeIds.includes(edge.id)) note.edgeIds.push(edge.id);
        if (!note.steps.includes(edge.targetLabel)) note.steps.push(edge.targetLabel);
      }
      byField.set(field, note);
    }
  }
  return [...byField.values()];
}

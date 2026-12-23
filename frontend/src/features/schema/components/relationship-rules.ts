/**
 * The publish-time checks of a relationship contract (`domain.relationship`), for display.
 *
 * A draft may be saved incomplete; these are what publish would refuse with `SCHEMA-023`.
 */

import type { RelationshipSpec } from '../types';

export interface RelationshipProblem {
  key:
    | 'NO_SOURCE'
    | 'NO_TARGET'
    | 'NO_REVERSE_LABEL'
    | 'PAIR_OUTSIDE_TYPES'
    | 'PAIR_DUPLICATE'
    | 'UNPAIRED_SOURCE'
    | 'UNPAIRED_TARGET'
    | 'CONSTRAINT_TYPE_OUTSIDE'
    | 'CONSTRAINT_EMPTY';
  values?: string;
}

export function relationshipProblems(spec: RelationshipSpec): RelationshipProblem[] {
  const problems: RelationshipProblem[] = [];
  if (spec.sourceTypes.length === 0) problems.push({ key: 'NO_SOURCE' });
  if (spec.targetTypes.length === 0) problems.push({ key: 'NO_TARGET' });
  if (!spec.reverseLabel.trim()) problems.push({ key: 'NO_REVERSE_LABEL' });

  for (const side of ['source', 'target'] as const) {
    const constraint = spec.endpointConstraints[side];
    if (!constraint) continue;
    const types = side === 'source' ? spec.sourceTypes : spec.targetTypes;
    if (constraint.entityTypeId && types.length > 0 && !types.includes(constraint.entityTypeId)) {
      problems.push({ key: 'CONSTRAINT_TYPE_OUTSIDE', values: constraint.entityTypeId });
    }
    const fields = Object.entries(constraint.fields);
    if (fields.length === 0 || fields.some(([, values]) => values.length === 0)) {
      problems.push({ key: 'CONSTRAINT_EMPTY', values: side });
    }
  }

  if (spec.endpointPairs.length > 0) {
    const seen = new Set<string>();
    for (const pair of spec.endpointPairs) {
      if (!spec.sourceTypes.includes(pair.source) || !spec.targetTypes.includes(pair.target)) {
        problems.push({ key: 'PAIR_OUTSIDE_TYPES', values: `${pair.source} → ${pair.target}` });
      }
      const key = `${pair.source}→${pair.target}`;
      if (seen.has(key)) {
        problems.push({ key: 'PAIR_DUPLICATE', values: `${pair.source} → ${pair.target}` });
      }
      seen.add(key);
    }
    const sources = spec.sourceTypes.filter((s) => !spec.endpointPairs.some((p) => p.source === s));
    if (sources.length > 0) problems.push({ key: 'UNPAIRED_SOURCE', values: sources.join(', ') });
    const targets = spec.targetTypes.filter((s) => !spec.endpointPairs.some((p) => p.target === s));
    if (targets.length > 0) problems.push({ key: 'UNPAIRED_TARGET', values: targets.join(', ') });
  }
  return problems;
}

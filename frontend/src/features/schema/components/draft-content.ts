/**
 * The draft as the editor holds it, and its conversion to and from the wire.
 *
 * Kept apart from the editor component so the conversion is testable on its own and the
 * component file exports components only (react-refresh).
 */

import { parseList } from '../domain';
import type { BlockVersion, DraftContent, GranularityPolicy, RelationshipSpec } from '../types';

export interface EditableReference {
  fieldId: string;
  name: string;
  required: boolean;
  /** An enum member's vocabulary on this block, comma-separated as typed. */
  allowedValues: string;
  /** Per-file blocks only. */
  sourceTag: string;
  /** Tightenings the editor does not show, carried through unchanged. */
  otherTightenings: Record<string, unknown>;
}

export interface EditableDraft {
  references: EditableReference[];
  open: boolean;
  keyPolicy: string;
  granularity: GranularityPolicy | null;
  relationship: RelationshipSpec | null;
}

export const EMPTY_RELATIONSHIP: RelationshipSpec = {
  sourceTypes: [],
  targetTypes: [],
  cardinality: 'many_to_many',
  reverseLabel: '',
  allowCircular: false,
  hierarchy: false,
  endpointConstraints: {},
  endpointPairs: [],
};

export const DEFAULT_GRANULARITY: GranularityPolicy = {
  enabled: false,
  policyVersion: 1,
  targetDurationMs: 0,
  minimumDurationMs: 0,
  maximumDurationMs: 0,
  boundaryStrategy: 'fixed',
  boundarySnapToleranceMs: 0,
  inclusionThreshold: 0,
  emitPartialFinalUnit: true,
  phrasePaddingMs: 0,
  textFields: [],
  correlationFields: [],
  aggregateFields: {},
  memberFields: [],
};

export function toEditable(
  version: BlockVersion | null,
  options: { segment: boolean; relationship: boolean }
): EditableDraft {
  return {
    references: (version?.fields ?? []).map((reference) => {
      const { enum: values, ...rest } = (reference.tightenings ?? {}) as {
        enum?: unknown;
      } & Record<string, unknown>;
      return {
        fieldId: reference.fieldId,
        name: reference.name,
        required: reference.required,
        allowedValues: Array.isArray(values) ? values.join(', ') : '',
        sourceTag: reference.sourceTag ?? '',
        otherTightenings: rest,
      };
    }),
    open: version?.open ?? false,
    keyPolicy: (version?.keyPolicy ?? []).join(', '),
    granularity: options.segment ? (version?.granularityPolicy ?? DEFAULT_GRANULARITY) : null,
    relationship: options.relationship ? (version?.relationship ?? EMPTY_RELATIONSHIP) : null,
  };
}

/** An enum vocabulary as typed: comma-separated, trimmed, empties dropped, order kept. */
export function parseValues(raw: string): string[] {
  return raw
    .split(',')
    .map((value) => value.trim())
    .filter(Boolean);
}

/** The `PUT .../draft` body for the editor's state. */
export function toDraftContent(draft: EditableDraft, perFile: boolean): DraftContent {
  return {
    fields: draft.references.map((reference) => {
      const values = parseValues(reference.allowedValues);
      const tightenings: Record<string, unknown> = { ...reference.otherTightenings };
      if (values.length > 0) tightenings.enum = values;
      return {
        fieldId: reference.fieldId,
        name: reference.name.trim(),
        required: reference.required,
        ...(Object.keys(tightenings).length > 0 ? { tightenings } : {}),
        ...(perFile && reference.sourceTag.trim() ? { sourceTag: reference.sourceTag.trim() } : {}),
      };
    }),
    open: draft.open,
    ...(draft.keyPolicy.trim() ? { keyPolicy: parseList(draft.keyPolicy) } : {}),
    ...(draft.granularity ? { granularityPolicy: draft.granularity } : {}),
    ...(draft.relationship ? { relationship: draft.relationship } : {}),
  };
}

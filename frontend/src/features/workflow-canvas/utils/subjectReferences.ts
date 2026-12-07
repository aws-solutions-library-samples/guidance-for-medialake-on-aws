/**
 * `{{subject.*}}` — the asset this run is about, as a reference group for the
 * picker, beside the upstream nodes.
 *
 * Offered ONLY on a node whose manifest declares `consumes.subject`: the middleware
 * resolves a subject for such a node before its config (decorator
 * `_resolve_declared_subject` → `resolve_subject_refs`), and for no other. A
 * `{{subject.url}}` anywhere else would reach the handler as literal text.
 *
 * The accessors mirror `medialake_node_core/subject_refs.py` exactly.
 */

import type { NodeConsumes } from '../api/nodeTypes';
import type { UpstreamNode } from '../components/ReferencePicker';

export const SUBJECT_GROUP_ID = '__subject';

/**
 * One function for every render: the panel keeps the upstream list by value
 * (`sameValue`), and a function compares by identity, so a new arrow per render made
 * the list differ every time and the panel re-rendered until React gave up (#301).
 */
const subjectReference = (path: string) => `{{subject.${path}}}`;

export function subjectGroup(
  consumes: NodeConsumes | undefined,
  t: (key: string, opts?: Record<string, unknown>) => string
): UpstreamNode | null {
  const need = consumes?.subject ?? 'none';
  if (need === 'none') return null;
  const accepts = (consumes?.accepts ?? []).join(', then ');
  const field = (path: string, type: string) => ({
    path,
    type,
    description: t(`CANVAS.SUBJECT.FIELD.${path.toUpperCase()}`, { accepts }),
  });
  return {
    id: SUBJECT_GROUP_ID,
    alias: 'subject',
    label: t(
      need === 'required' ? 'CANVAS.SUBJECT.GROUP_REQUIRED' : 'CANVAS.SUBJECT.GROUP_OPTIONAL',
      {
        accepts,
      }
    ),
    nodeType: accepts,
    fields: [
      field('url', 'string'),
      field('uri', 'string'),
      field('assetId', 'string'),
      field('purpose', 'string'),
      field('representationId', 'string'),
      field('structure', 'string'),
      field('componentCount', 'number'),
    ],
    undeclared: false,
    kindColor: 'var(--color-primary)',
    reference: subjectReference,
  };
}

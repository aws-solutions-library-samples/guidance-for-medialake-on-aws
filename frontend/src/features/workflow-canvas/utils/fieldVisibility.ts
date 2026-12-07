import type { NodeFieldDescriptor } from '../api/nodeTypes';

/**
 * Declarative field visibility. A field with a `visibleWhen` predicate is shown
 * only when the referenced sibling field's value strictly equals `equals`, or is
 * one of `in`. Fields without `visibleWhen` are always visible.
 */
export function isFieldVisible(
  field: NodeFieldDescriptor,
  values: Record<string, unknown>
): boolean {
  const vw = (field as { visibleWhen?: { field: string; equals?: unknown; in?: unknown[] } })
    .visibleWhen;
  if (!vw) return true;
  const value = values[vw.field];
  if (Array.isArray(vw.in)) return vw.in.includes(value);
  return value === vw.equals;
}

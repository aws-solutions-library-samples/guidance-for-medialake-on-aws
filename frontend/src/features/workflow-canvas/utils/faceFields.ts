/**
 * faceFields — which config fields ride on the node face.
 *
 * The node manifest declares the default (`face: true`); a per-INSTANCE
 * override wins for one node only, so an operator can promote the parameter
 * they keep tuning onto the node (ComfyUI-style widgets) without editing
 * shipped content or affecting other instances.
 *
 * Lives in its own module so the node chassis, the face-chip renderer and the
 * inspector's pin list all apply one rule (and so the component files export
 * only components).
 */

import type { NodeFieldDescriptor } from '../api/nodeTypes';

/**
 * Whether a field shows on the node face: the per-instance override when one
 * exists, otherwise the manifest's `face` flag.
 */
export function isFaceField(
  field: NodeFieldDescriptor,
  faceOverrides?: Record<string, boolean>
): boolean {
  const override = faceOverrides?.[field.name];
  return override ?? field.face === true;
}

/**
 * Fields a user may pin to the node face. Structural container types are
 * layout, not values, so there is nothing to render as a chip for them.
 */
export function pinnableFields(fields: NodeFieldDescriptor[]): NodeFieldDescriptor[] {
  return fields.filter((f) => f.type !== 'group' && f.type !== 'conditional');
}

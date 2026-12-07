/**
 * The identity of one binding decision.
 *
 * Bindings resolve **per requirement per node**, so a decision is the *pair* — a
 * ref-keyed answer map would apply one node's credential to another, and two nodes wanting
 * the same integration are two decisions the user is entitled to answer differently.
 *
 * Byte-identical to the backend's `domain/bindings.py::binding_key`, including the
 * two-character separator: a node reference is a dotted path and a ref is a free-form
 * label, either of which may contain a single colon.
 *
 * Its own module rather than a named export from the panel, so the panel exports only
 * components (fast refresh) and so the separator is stated once for anything that later
 * needs to build a key.
 */
import type { BindingRequirement } from '../types';

export const BINDING_KEY_SEPARATOR = '::';

export function bindingKeyOf(
  requirement: Pick<BindingRequirement, 'logicalNodeRef' | 'ref'>
): string {
  return `${requirement.logicalNodeRef}${BINDING_KEY_SEPARATOR}${requirement.ref}`;
}

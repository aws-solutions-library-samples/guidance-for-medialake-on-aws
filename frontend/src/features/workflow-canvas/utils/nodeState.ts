/**
 * A node's pipeline-state declaration, as the canvas shows it.
 */

import type { NodeStateDeclaration } from '../api/nodeTypes';

/** The configuration key that maps a node's slots to document names. */
export const STATE_DOCUMENTS_KEY = 'state_documents';

export type DeclaredStateScope = 'pipeline' | 'step' | 'execution' | 'trigger';

/** The scopes a declaration uses, in display order; empty = no state. */
export function declaredStateScopes(
  declaration: NodeStateDeclaration | null | undefined
): DeclaredStateScope[] {
  if (!declaration) return [];
  const scopes: DeclaredStateScope[] = [];
  if ((declaration.pipeline ?? []).length > 0) scopes.push('pipeline');
  if (declaration.step) scopes.push('step');
  if (declaration.execution) scopes.push('execution');
  if (declaration.trigger) scopes.push('trigger');
  return scopes;
}

/** The node's slot → document mapping from its configuration (empty when unset). */
export function stateDocuments(
  configuration: Record<string, unknown> | undefined
): Record<string, string> {
  const raw = configuration?.[STATE_DOCUMENTS_KEY];
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const out: Record<string, string> = {};
  for (const [slot, name] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof name === 'string') out[slot] = name;
  }
  return out;
}

/**
 * The mapping as it is saved: trimmed names, without entries that are empty or
 * equal to their slot (the slot name is the default). `undefined` when nothing is
 * left, so a node with default names saves no `state_documents` at all.
 */
export function normalizeStateDocuments(
  raw: Record<string, string>
): Record<string, string> | undefined {
  const out: Record<string, string> = {};
  for (const [slot, name] of Object.entries(raw)) {
    const trimmed = name.trim();
    if (trimmed && trimmed !== slot) out[slot] = trimmed;
  }
  return Object.keys(out).length > 0 ? out : undefined;
}

/** ``values`` with ``state_documents`` replaced by ``documents`` (or removed). */
export function withStateDocuments(
  values: Record<string, unknown>,
  documents: Record<string, string> | undefined
): Record<string, unknown> {
  const rest = Object.fromEntries(
    Object.entries(values).filter(([key]) => key !== STATE_DOCUMENTS_KEY)
  );
  return documents ? { ...rest, [STATE_DOCUMENTS_KEY]: documents } : rest;
}

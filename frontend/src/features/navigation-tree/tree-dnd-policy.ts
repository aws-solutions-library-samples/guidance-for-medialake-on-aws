/**
 * Drag-and-drop policy — validation and move planning, in one place.
 *
 * A drop is a **domain command**, not a UI reorder: it can imply authorization,
 * cycle prevention, depth limits and a server round trip. Centralising the rules
 * here rather than distributing them through row components is what makes them
 * testable without rendering a tree, and what stops two components disagreeing
 * about whether a drop is legal.
 *
 * The policy is intentionally conservative: **anything it cannot prove is legal,
 * it refuses.** A refused drop shows no insertion affordance, which is cheaper for
 * the user than an optimistic move that snaps back.
 */

import { isSelfOrDescendant } from './tree-model';
import type { NodeId, TreeState } from './tree-store';

/** Mirrors the server's nesting limit; a deeper move is refused before the call. */
export const MAX_DEPTH = 10;

export interface MovePlan {
  sourceIds: NodeId[];
  destinationParentId: NodeId | null;
  /** Index within the destination's POST-REMOVAL sibling list. */
  insertIndex: number;
  mode: 'move';
}

export type ValidationResult = { ok: true } | { ok: false; reasonKey: string; reason: string };

const refuse = (reasonKey: string, reason: string): ValidationResult => ({
  ok: false,
  reasonKey,
  reason,
});

function depthOf(state: Pick<TreeState, 'entities'>, id: NodeId | null): number {
  let depth = 0;
  const seen = new Set<NodeId>();
  let current = id;
  while (current && !seen.has(current)) {
    seen.add(current);
    depth += 1;
    current = state.entities[current]?.parentId ?? null;
  }
  return depth;
}

/** Deepest subtree height beneath `id`, counting `id` itself as 1. */
function subtreeHeight(
  state: Pick<TreeState, 'entities'>,
  id: NodeId,
  guard = new Set<NodeId>()
): number {
  if (guard.has(id)) return 1;
  guard.add(id);
  const node = state.entities[id];
  if (!node || node.childIds.length === 0) return 1;
  return 1 + Math.max(...node.childIds.map((c) => subtreeHeight(state, c, guard)));
}

export function validateMove(plan: MovePlan, state: TreeState): ValidationResult {
  const { sourceIds, destinationParentId } = plan;

  if (sourceIds.length === 0) return refuse('EMPTY', 'Nothing to move');

  const destination = destinationParentId ? state.entities[destinationParentId] : null;
  if (destinationParentId !== null && !destination) {
    return refuse('UNKNOWN_TARGET', 'The destination is not loaded');
  }

  // Creating children in the destination is the permission that actually governs
  // a drop; the source's own canMove governs whether it may leave.
  if (destination && !destination.permissions.canCreateChildren) {
    return refuse('TARGET_FORBIDDEN', 'You cannot add items to that collection');
  }

  for (const sourceId of sourceIds) {
    const source = state.entities[sourceId];
    if (!source) return refuse('UNKNOWN_SOURCE', 'The item being moved is not loaded');

    if (!source.permissions.canMove) {
      return refuse('SOURCE_FORBIDDEN', `You cannot move "${source.name}"`);
    }
    if (destinationParentId === sourceId) {
      return refuse('SELF', 'A collection cannot contain itself');
    }
    // The cycle case: dropping a folder into its own subtree would detach that
    // subtree from the root and make both unreachable.
    if (destinationParentId && isSelfOrDescendant(state, sourceId, destinationParentId)) {
      return refuse('CYCLE', `"${source.name}" cannot be moved inside itself`);
    }
    if (depthOf(state, destinationParentId) + subtreeHeight(state, sourceId) > MAX_DEPTH) {
      return refuse('TOO_DEEP', 'That would nest the collection too deeply');
    }
  }

  // A same-parent drop at the same index changes nothing; treat it as a refusal
  // so no request is made and no pending state flickers.
  if (sourceIds.length === 1) {
    const source = state.entities[sourceIds[0]];
    if (source && source.parentId === destinationParentId) {
      const siblings =
        destinationParentId === null
          ? state.roots
          : (state.entities[destinationParentId]?.childIds ?? []);
      const currentIndex = siblings.indexOf(sourceIds[0]);
      const afterRemoval = siblings.filter((s) => s !== sourceIds[0]);
      const targetIndex = Math.min(plan.insertIndex, afterRemoval.length);
      if (currentIndex === targetIndex) {
        return refuse('NO_OP', 'Already in that position');
      }
    }
  }

  return { ok: true };
}

/**
 * Translate an Arborist drop into a plan.
 *
 * Arborist reports the index in the list as displayed, which still contains the
 * dragged node when the parent is unchanged. The server reorders against the list
 * WITHOUT it, so the index is corrected here — otherwise a downward drag lands one
 * position short.
 */
export function planFromDrop(
  state: TreeState,
  args: { dragIds: NodeId[]; parentId: NodeId | null; index: number }
): MovePlan {
  const { dragIds, parentId, index } = args;
  const siblings = parentId === null ? state.roots : (state.entities[parentId]?.childIds ?? []);
  const removedBefore = dragIds.filter((id) => {
    const position = siblings.indexOf(id);
    return position !== -1 && position < index;
  }).length;

  return {
    sourceIds: dragIds,
    destinationParentId: parentId,
    insertIndex: Math.max(0, index - removedBefore),
    mode: 'move',
  };
}

/**
 * Reorder arithmetic. An item moves by naming the neighbours it lands between (`after` is the
 * ref key it follows, `before` the one it precedes); the server writes one order key between
 * them. Nothing here renumbers anything.
 */

export interface ReorderNeighbours {
  after: string | null;
  before: string | null;
}

/**
 * Where `movedKey` lands when dropped on `targetKey`: directly before the target.
 * `null` when the drop changes nothing (itself, or the slot it already holds).
 */
export function dropBefore(
  orderedKeys: readonly string[],
  movedKey: string,
  targetKey: string
): ReorderNeighbours | null {
  if (movedKey === targetKey) return null;
  const moved = orderedKeys.indexOf(movedKey);
  const target = orderedKeys.indexOf(targetKey);
  if (moved === -1 || target === -1) return null;
  // Already directly before the target.
  if (moved === target - 1) return null;
  const rest = orderedKeys.filter((key) => key !== movedKey);
  const at = rest.indexOf(targetKey);
  return { after: rest[at - 1] ?? null, before: targetKey };
}

/** Drop after the last item. `null` when it is already last. */
export function dropAtEnd(
  orderedKeys: readonly string[],
  movedKey: string
): ReorderNeighbours | null {
  const rest = orderedKeys.filter((key) => key !== movedKey);
  if (rest.length === orderedKeys.length || orderedKeys[orderedKeys.length - 1] === movedKey) {
    return null;
  }
  return { after: rest[rest.length - 1] ?? null, before: null };
}

/** One step earlier (`-1`) or later (`1`), for the keyboard. `null` at the edge. */
export function stepNeighbours(
  orderedKeys: readonly string[],
  movedKey: string,
  step: -1 | 1
): ReorderNeighbours | null {
  const index = orderedKeys.indexOf(movedKey);
  if (index === -1) return null;
  const rest = orderedKeys.filter((key) => key !== movedKey);
  const to = index + step;
  if (to < 0 || to > rest.length) return null;
  return { after: rest[to - 1] ?? null, before: rest[to] ?? null };
}

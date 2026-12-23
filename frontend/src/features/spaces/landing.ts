/**
 * The landing rule (requirement 4): where a signed-in user goes when no page is named.
 *
 * - No openable Space: the empty screen ("no Spaces assigned").
 * - One: straight into it.
 * - Several: the launcher the first time, then the last-used Space while it is still openable.
 *
 * A pure function. `useLanding` (openable.ts) feeds it, and Console's gate applies it at `/`.
 */
export type Landing = { kind: 'empty' } | { kind: 'space'; spaceId: string } | { kind: 'launcher' };

export function landingFor(openable: readonly string[], lastUsed?: string | null): Landing {
  const ids = [...new Set(openable)].sort();
  if (ids.length === 0) return { kind: 'empty' };
  if (ids.length === 1) return { kind: 'space', spaceId: ids[0] };
  if (lastUsed && ids.includes(lastUsed)) return { kind: 'space', spaceId: lastUsed };
  return { kind: 'launcher' };
}

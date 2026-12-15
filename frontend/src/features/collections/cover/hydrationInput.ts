import type { HydrationInput } from '../types';

/** `ASSET#id`, `ENTITY#id` and `ASEG#id#...` to what hydration needs. */
export function hydrationInputOf(refKey: string): HydrationInput | null {
  const [prefix, id] = refKey.split('#');
  if (!id) return null;
  if (prefix === 'ASSET') return { refKey, kind: 'asset', refId: id };
  if (prefix === 'ASEG') return { refKey, kind: 'asset_segment', refId: id };
  if (prefix === 'ENTITY') return { refKey, kind: 'entity', refId: id };
  return null;
}

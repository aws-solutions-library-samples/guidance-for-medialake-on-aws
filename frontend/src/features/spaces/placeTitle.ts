/**
 * The titles Spaces give their own place, held in memory only. A Space sets one through
 * `useSpaceTitle` (the SDK's `shell` entry); the place recorder reads it when it writes. Nothing
 * here touches the server: the recorder is the only writer of a place.
 */
const titles = new Map<string, string>();
const listeners = new Set<() => void>();

const emit = () => listeners.forEach((listener) => listener());

/** Set the title of `spaceId`'s place; an empty value or null clears it. */
export function setSpaceTitle(spaceId: string, title: string | null | undefined): void {
  const next = title?.trim() ? title : undefined;
  if (titles.get(spaceId) === next) return;
  if (next === undefined) titles.delete(spaceId);
  else titles.set(spaceId, next);
  emit();
}

export const spaceTitleOf = (spaceId: string | null): string | undefined =>
  spaceId ? titles.get(spaceId) : undefined;

export function subscribeSpaceTitles(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

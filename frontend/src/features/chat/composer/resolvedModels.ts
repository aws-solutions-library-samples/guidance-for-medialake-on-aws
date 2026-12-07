/**
 * The model each chat's last run resolved to (RunStart.resolved), so the chip
 * shows what actually answered. Written by the turn controller's caller.
 */
import { useSyncExternalStore } from 'react';

const bySession = new Map<string, string>();
const listeners = new Set<() => void>();

export function setResolvedModel(sessionId: string, modelProfileId: string | undefined): void {
  if (!modelProfileId || bySession.get(sessionId) === modelProfileId) return;
  bySession.set(sessionId, modelProfileId);
  listeners.forEach((l) => l());
}

export function useResolvedModel(sessionId: string | null): string | undefined {
  return useSyncExternalStore(
    (l) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    () => (sessionId ? bySession.get(sessionId) : undefined)
  );
}

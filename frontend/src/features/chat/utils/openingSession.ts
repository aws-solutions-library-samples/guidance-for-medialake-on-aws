/**
 * Which chat the panel opens on: the chat already active in
 * this page's life when it still exists, else the most recently updated chat,
 * else a new one.
 */
export interface OpeningSessionCandidate {
  id: string;
  updatedAt?: number;
  createdAt?: number;
}

export type OpeningChoice = { kind: 'select'; sessionId: string } | { kind: 'create' };

export function chooseOpeningSession(
  activeSessionId: string | null,
  sessions: readonly OpeningSessionCandidate[]
): OpeningChoice {
  if (activeSessionId && sessions.some((s) => s.id === activeSessionId)) {
    return { kind: 'select', sessionId: activeSessionId };
  }
  const newest = [...sessions].sort(
    (a, b) => (b.updatedAt || b.createdAt || 0) - (a.updatedAt || a.createdAt || 0)
  )[0];
  return newest ? { kind: 'select', sessionId: newest.id } : { kind: 'create' };
}

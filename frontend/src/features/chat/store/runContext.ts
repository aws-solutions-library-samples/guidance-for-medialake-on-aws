/**
 * Context waiting for the next run of a session: the prompt dock's mentions, and whether
 * the user removed the page context.
 *
 * A prompt from the dock is sent as plain text through the assistant thread, but what the
 * user chose in the dock must reach the agent in the run's context payload: the mentions it
 * resolved (`#asset:title:...`) as `mentionedEntities`, and — when the user removed the
 * "Asking about …" chip — no `activePageContext`. The run is built later, inside the agent,
 * so the choice is parked here by session id and taken exactly once by that run's
 * `getForwardedProps`.
 *
 * Kept out of the zustand store on purpose: nothing renders from it, and persisting it would
 * attach a stale choice to a run after a reload.
 */
import type { ResolvedReference } from '../mentions/types';

export interface RunContext {
  mentions: ResolvedReference[];
  /** Send no page context with the run. */
  omitPageContext: boolean;
}

const EMPTY: RunContext = { mentions: [], omitPageContext: false };
const pending = new Map<string, RunContext>();

/** Park the choice for the next run of `sessionId`. The default choice clears it. */
export function stageRunContext(
  sessionId: string,
  { mentions = [], omitPageContext = false }: Partial<RunContext>
): void {
  if (mentions.length === 0 && !omitPageContext) {
    pending.delete(sessionId);
    return;
  }
  pending.set(sessionId, { mentions: [...mentions], omitPageContext });
}

/** The choice parked for `sessionId`, removed as it is read. */
export function takeRunContext(sessionId: string | undefined | null): RunContext {
  if (!sessionId) return EMPTY;
  const context = pending.get(sessionId) ?? EMPTY;
  pending.delete(sessionId);
  return context;
}

/** Drop anything parked for `sessionId` (the prompt was not sent). */
export function dropRunContext(sessionId: string): void {
  pending.delete(sessionId);
}

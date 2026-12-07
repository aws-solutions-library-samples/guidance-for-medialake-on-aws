/**
 * The browser's own timings for one run, sent once through the `api` client
 * (POST /agents/runs/{runId}/client-timings).
 *
 * `firstTokenMs` is measured from the run start to the first streamed text, and
 * `stallCount` counts gaps over STALL_MS between streamed chunks. A failure to
 * send is dropped: timings must never affect the chat.
 */
import { api } from '@/shared/api';

/** A gap between streamed chunks longer than this counts as one stall. */
export const STALL_MS = 3_000;
const MAX_FIRST_TOKEN_MS = 600_000;
const MAX_STALLS = 100;

export interface ClientTimings {
  begin(runId: string): void;
  firstToken(): void;
  send(): void;
}

export function createClientTimings(now: () => number = () => performance.now()): ClientTimings {
  let runId: string | undefined;
  let startedAt = 0;
  let firstTokenAt: number | undefined;
  let lastChunkAt = 0;
  let stalls = 0;

  return {
    begin(id) {
      runId = id;
      startedAt = now();
      firstTokenAt = undefined;
      lastChunkAt = startedAt;
      stalls = 0;
    },
    firstToken() {
      if (!runId) return;
      const t = now();
      if (firstTokenAt === undefined) firstTokenAt = t;
      else if (t - lastChunkAt > STALL_MS) stalls += 1;
      lastChunkAt = t;
    },
    send() {
      if (!runId || firstTokenAt === undefined) {
        runId = undefined;
        return;
      }
      const body = {
        firstTokenMs: Math.min(
          MAX_FIRST_TOKEN_MS,
          Math.max(0, Math.round(firstTokenAt - startedAt))
        ),
        stallCount: Math.min(MAX_STALLS, stalls),
      };
      const id = runId;
      runId = undefined;
      void api
        .post(`agents/runs/${encodeURIComponent(id)}/client-timings`, body)
        .catch(() => undefined);
    },
  };
}

/**
 * Session status from the server (requirements 15, 16, 16a).
 *
 * `GET /agents/runs` has no session filter and returns newest first, 20 by default and at most
 * 100 per page. One request for the largest page covers the recent sessions; a session whose
 * newest run is not in that page, or that has no run, shows as idle until it is opened.
 * The unread marker is not here: it stays in the browser (the chat store).
 */
import { useCallback, useEffect, useRef } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useChatSessions } from '@/features/chat/store';
import { api } from '@/shared/api';
import type { ApiListResponse } from '@/shared/api/types';

export type SessionStatus = 'idle' | 'running' | 'needs-input' | 'failed';

const RUN_TO_SESSION: Record<string, SessionStatus> = {
  starting: 'running',
  running: 'running',
  'awaiting-input': 'needs-input',
  'awaiting-approval': 'needs-input',
  'awaiting-authorization': 'needs-input',
  failed: 'failed',
  'outcome-unknown': 'failed',
  completed: 'idle',
  cancelled: 'idle',
  partial: 'idle',
};

export const sessionStatusOfRun = (runStatus: string): SessionStatus =>
  RUN_TO_SESSION[runStatus] ?? 'idle';

interface RunRow {
  sessionId?: string | null;
  status: string;
}

/** The status of each session's newest run. The runs are newest first, so the first one wins. */
export function statusBySession(runs: readonly RunRow[]): Map<string, SessionStatus> {
  const map = new Map<string, SessionStatus>();
  for (const run of runs) {
    if (run.sessionId && !map.has(run.sessionId)) {
      map.set(run.sessionId, sessionStatusOfRun(run.status));
    }
  }
  return map;
}

const EMPTY = new Map<string, SessionStatus>();

/** Refreshed while Agents is open so a run that ends elsewhere shows within a few seconds. */
const REFRESH_MS = 10_000;
/** While a run is going, or was just sent, the read repeats this often so its end shows quickly. */
const ACTIVE_REFRESH_MS = 3_000;
/** After a message is sent (the session list changes), read this fast for this long. */
const BURST_MS = 15_000;

const QUERY_KEY = ['agents-space', 'session-status'];

/**
 * What a row shows: the open session's own run flag (the composer's Stop) can only raise it to
 * Running. With the flag down, the server's answer shows whatever it is, failed and needs-input
 * included.
 */
export const rowStatus = (server: SessionStatus, runningHere: boolean): SessionStatus =>
  runningHere ? 'running' : server;

/** A function that reads the statuses now (the run just ended in the open session). */
export function useRefreshSessionStatuses(): () => void {
  const client = useQueryClient();
  return useCallback(() => {
    void client.invalidateQueries({ queryKey: QUERY_KEY });
  }, [client]);
}

export function useSessionStatuses(): Map<string, SessionStatus> {
  const sessions = useChatSessions();
  // A message sent here changes a session's message count (or adds a session). That is the
  // moment a run starts, so read at once and keep reading fast until the run has shown up.
  const signature = sessions.map((s) => `${s.id}:${s.messageCount ?? 0}`).join('|');
  const burstUntil = useRef(0);
  const query = useQuery({
    queryKey: QUERY_KEY,
    queryFn: async () => {
      // `kind=chat` (read: `runs.py` passes `kind` to the repository, which filters on
      // `run_kind`, written for every run; chat runs are `RunKind.CHAT`). It is a DynamoDB
      // FilterExpression, applied after the 100-row limit, so it drops task, child and external
      // rows from the answer but does not reach further back than 100 runs.
      const response = await api.get<ApiListResponse<RunRow>>('agents/runs?pageSize=100&kind=chat');
      return statusBySession(response.data.items);
    },
    refetchInterval: (q) => {
      const running = q.state.data && [...q.state.data.values()].includes('running');
      return running || Date.now() < burstUntil.current ? ACTIVE_REFRESH_MS : REFRESH_MS;
    },
    staleTime: 0,
  });
  const { refetch } = query;
  const seen = useRef(signature);
  useEffect(() => {
    if (seen.current === signature) return;
    seen.current = signature;
    burstUntil.current = Date.now() + BURST_MS;
    void refetch();
  }, [signature, refetch]);
  return query.data ?? EMPTY;
}

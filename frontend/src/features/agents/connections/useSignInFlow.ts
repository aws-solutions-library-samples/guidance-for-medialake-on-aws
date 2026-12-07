/**
 * The sign-in flow shared by the chat's sign-in card and the connections page.
 *
 * 1. `begin` starts an attempt (start or reconnect, each with a new key).
 * 2. `awaiting-approval`: the caller shows the scope approval (`approvalActionId`);
 *    the flow polls the attempt until it is `ready`.
 * 3. `ready`: the authorization URL opens in a new window (`noopener,noreferrer`).
 *    A blocked window leaves `authorizationUrl` set so the caller can show a link.
 * 4. The landing route posts `{ attemptId, status }` on the `medialake-oauth` channel; the flow
 *    also polls every 3 seconds until `expiresAt` (fallback).
 * 5. `completed`, `expired` or `rejected` end it; `cancel` stops waiting.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { connectionKeys, OAUTH_CHANNEL, readAttempt, type OAuthAttempt } from './connectionsApi';

export type FlowState =
  | { phase: 'idle' }
  | { phase: 'starting' }
  | { phase: 'approval'; attempt: OAuthAttempt }
  | { phase: 'waiting'; attempt: OAuthAttempt; blocked: boolean }
  | { phase: 'completed'; attempt: OAuthAttempt }
  | { phase: 'failed'; reason: 'expired' | 'rejected' | 'actor-mismatch' | 'error' };

const POLL_MS = 3000;
const TERMINAL: string[] = ['completed', 'expired', 'rejected'];

function errorCode(error: unknown): string | undefined {
  const code = (error as { code?: unknown } | null)?.code;
  return typeof code === 'string' ? code : undefined;
}

export function useSignInFlow(onCompleted?: (attempt: OAuthAttempt) => void) {
  const queryClient = useQueryClient();
  const [state, setState] = useState<FlowState>({ phase: 'idle' });
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const opened = useRef<string | null>(null);
  const done = useRef(onCompleted);
  useEffect(() => {
    done.current = onCompleted;
  }, [onCompleted]);

  const stop = useCallback(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  }, []);

  const settle = useCallback(
    (attempt: OAuthAttempt) => {
      if (attempt.status === 'completed') {
        stop();
        setState({ phase: 'completed', attempt });
        void queryClient.invalidateQueries({ queryKey: connectionKeys.all });
        done.current?.(attempt);
        return true;
      }
      if (attempt.status === 'expired' || attempt.status === 'rejected') {
        stop();
        setState({ phase: 'failed', reason: attempt.status });
        return true;
      }
      return false;
    },
    [queryClient, stop]
  );

  const show = useCallback(
    (attempt: OAuthAttempt) => {
      if (settle(attempt)) return;
      if (attempt.status === 'awaiting-approval') {
        setState({ phase: 'approval', attempt });
        return;
      }
      if (attempt.status === 'ready' && attempt.authorizationUrl) {
        let blocked = false;
        if (opened.current !== attempt.attemptId) {
          opened.current = attempt.attemptId;
          const win = window.open(attempt.authorizationUrl, '_blank', 'noopener,noreferrer');
          // With noopener most browsers return null even when the window opened,
          // so the link is always offered as well.
          blocked = win === null;
        }
        setState({ phase: 'waiting', attempt, blocked });
      }
    },
    [settle]
  );

  // One polling loop per attempt; a new begin or cancel ends the old loop.
  const loop = useRef(0);
  const poll = useCallback(
    async (first: OAuthAttempt) => {
      const mine = ++loop.current;
      let attempt = first;
      while (loop.current === mine && !TERMINAL.includes(attempt.status)) {
        if (Date.parse(attempt.expiresAt) <= Date.now()) {
          setState({ phase: 'failed', reason: 'expired' });
          return;
        }
        await new Promise((resolve) => {
          timer.current = setTimeout(resolve, POLL_MS);
        });
        if (loop.current !== mine) return;
        try {
          attempt = await readAttempt(attempt.attemptId);
        } catch (error) {
          setState({
            phase: 'failed',
            reason: errorCode(error) === 'ACTOR_MISMATCH' ? 'actor-mismatch' : 'error',
          });
          return;
        }
        if (loop.current === mine) show(attempt);
      }
    },
    [show]
  );

  const begin = useCallback(
    async (start: () => Promise<OAuthAttempt>) => {
      stop();
      loop.current += 1;
      opened.current = null;
      setState({ phase: 'starting' });
      try {
        const attempt = await start();
        show(attempt);
        void poll(attempt);
      } catch (error) {
        setState({
          phase: 'failed',
          reason: errorCode(error) === 'ACTOR_MISMATCH' ? 'actor-mismatch' : 'error',
        });
      }
    },
    [poll, show, stop]
  );

  const cancel = useCallback(() => {
    stop();
    loop.current += 1;
    setState({ phase: 'idle' });
  }, [stop]);

  // The landing route's message: re-read the attempt at once.
  const attemptId =
    state.phase === 'waiting' || state.phase === 'approval' ? state.attempt.attemptId : null;
  useEffect(() => {
    if (!attemptId || typeof BroadcastChannel === 'undefined') return undefined;
    const channel = new BroadcastChannel(OAUTH_CHANNEL);
    channel.onmessage = async (event: MessageEvent<{ attemptId?: string }>) => {
      if (event.data?.attemptId !== attemptId) return;
      try {
        show(await readAttempt(attemptId));
      } catch {
        // the poll keeps going
      }
    };
    return () => channel.close();
  }, [attemptId, show]);

  useEffect(() => stop, [stop]);

  return { state, begin, cancel };
}

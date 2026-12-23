/**
 * The place recorder: the only writer of `where:<spaceId>`. Called once, by `AppLayout`, which
 * sees every address of every Space and of Console.
 *
 * - It waits for a pause (`PLACE_PAUSE_MS`) after the address settles, and writes at once when
 *   the user leaves the Space, so a fast leave still saves the place.
 * - It writes only for a Space the user can open and whose code loaded (Console: openable). A
 *   move of a Space whose code is still loading waits for the load, at most `PLACE_LOAD_WAIT_MS`,
 *   and is saved once when it ends. A load that fails, or a newer move of that Space, drops it.
 * - A write is registered as work in flight, as the Agents tab layout is. It is dropped, never
 *   sent, when a tenant switch runs or has changed the tenant, or when the signed-in user is no
 *   longer the one who made the move.
 * - Writes go one after the other, so an older one never lands after a newer one.
 */
import { useContext, useEffect, useLayoutEffect, useRef, useSyncExternalStore } from 'react';
import { useLocation } from '@tanstack/react-router';
import { useQueryClient, type QueryClient } from '@tanstack/react-query';
import { UserContext } from '@/authorization';
import { SHELL_SPACE_ID } from '@/authorization/utils/spaceAccess';
import { useI18n } from '@/i18n';
import { registerInFlightWork, tenantChangeState } from '@/shared/utils/inFlightWork';
import { logger } from '@/utils/logger';
import { getChatState } from '@/features/chat/store/chatStore';
import { useOpenableSpaces } from './openable';
import { buildStoredPlace, cleanTitle, pageLabelKey, placeKey, placeSpaceOf } from './places';
import { spaceTitleOf, subscribeSpaceTitles } from './placeTitle';
import { storeSpacePreference } from './preferences';
import { spaceRegistry } from './registry';
import { hasLoadedSpace, whenSpaceLoaded } from './spaceLoads';
import { CONSOLE_SPACE_ID } from './paths';

/** How long the address must stay put before it is saved. */
export const PLACE_PAUSE_MS = 1500;
/**
 * Longest wait for a Space's code to load before its place is saved, counted from the pause (or
 * the leave). A place whose Space has not loaded by then is not saved.
 */
export const PLACE_LOAD_WAIT_MS = 10000;
/** Longest wait for a Space's manifest (its name) and for the server, before the next write goes. */
export const PLACE_MANIFEST_TIMEOUT_MS = 2000;
export const PLACE_WRITE_TIMEOUT_MS = 15000;

interface Pending {
  spaceId: string;
  pathname: string;
  search: string;
  /** The title a Space set, held now: the Space may be gone when the write runs. */
  override: string | undefined;
  owner: string;
  tenantChanges: number;
}

export function usePlaceRecorder(): void {
  const queryClient = useQueryClient();
  const { t } = useI18n('common');
  const user = useContext(UserContext);
  const openable = useOpenableSpaces();
  const pathname = useLocation({ select: (l) => l.pathname });
  const search = useLocation({ select: (l) => l.searchStr });
  const spaceId = placeSpaceOf(pathname);
  const override = useSyncExternalStore(
    subscribeSpaceTitles,
    () => spaceTitleOf(spaceId),
    () => undefined
  );
  const owner = `${user?.userId ?? ''}|${user?.tenantId ?? ''}`;

  const now = useRef({ owner, openable, t, queryClient });
  useLayoutEffect(() => {
    now.current = { owner, openable, t, queryClient };
  });

  const pending = useRef<Pending | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const chain = useRef<Promise<void>>(Promise.resolve());
  // False once this recorder has unmounted: `now` stops updating then, so it can no longer say
  // who is signed in. A recorder sends nothing after that, whatever it was waiting for.
  const alive = useRef(true);

  const send = (p: Pending) => {
    let done!: () => void;
    const finished = new Promise<void>((resolve) => (done = resolve));
    const unregister = registerInFlightWork(() => finished);
    chain.current = chain.current.then(async () => {
      try {
        if (alive.current) await writePlace(p, now, alive);
      } catch (error: unknown) {
        logger.warn('Could not save the place', { error: String(error) });
      } finally {
        unregister();
        done();
      }
    });
  };
  // The move each Space is waiting to save until its code has loaded. A newer move of the same
  // Space replaces it, so only the newest is saved.
  const waiting = useRef(new Map<string, Pending>());
  const dispatch = (p: Pending) => {
    if (p.spaceId === CONSOLE_SPACE_ID || hasLoadedSpace(p.spaceId)) {
      waiting.current.delete(p.spaceId);
      send(p);
      return;
    }
    waiting.current.set(p.spaceId, p);
    void whenSpaceLoaded(p.spaceId, PLACE_LOAD_WAIT_MS).then((ok) => {
      if (waiting.current.get(p.spaceId) !== p) return;
      waiting.current.delete(p.spaceId);
      if (ok && alive.current) send(p);
    });
  };
  const sendRef = useRef(dispatch);
  useLayoutEffect(() => {
    sendRef.current = dispatch;
  });

  useEffect(() => {
    const previous = pending.current;
    if (previous && previous.spaceId !== spaceId) {
      // The user left the Space: save the last address now.
      clearTimeout(timer.current);
      pending.current = null;
      sendRef.current(previous);
    }
    if (!spaceId) return;
    pending.current = {
      spaceId,
      pathname,
      search,
      override,
      owner: now.current.owner,
      tenantChanges: tenantChangeState().completed,
    };
    clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      const due = pending.current;
      pending.current = null;
      if (due) sendRef.current(due);
    }, PLACE_PAUSE_MS);
    // A move belongs to the user who made it (`owner`). The user is not a dependency: signing out
    // or in does not start a move, and a waiting move of the old user is dropped when it is sent.
  }, [spaceId, pathname, search, override]);

  useEffect(() => {
    // Set again on a mount that follows a cleanup (StrictMode in dev runs both).
    alive.current = true;
    const moves = waiting.current;
    return () => {
      alive.current = false;
      clearTimeout(timer.current);
      pending.current = null;
      moves.clear();
    };
  }, []);
}

async function writePlace(
  p: Pending,
  now: {
    current: {
      owner: string;
      openable: string[];
      t: (k: string) => string;
      queryClient: QueryClient;
    };
  },
  alive: { current: boolean }
): Promise<void> {
  const stale = () => {
    const tenant = tenantChangeState();
    return (
      !alive.current ||
      tenant.running ||
      tenant.completed !== p.tenantChanges ||
      now.current.owner !== p.owner
    );
  };
  if (stale()) {
    logger.warn('Dropped a place write after a tenant switch or sign-out');
    return;
  }
  const { openable, t, queryClient } = now.current;
  if (!openable.includes(p.spaceId)) return;
  if (p.spaceId !== CONSOLE_SPACE_ID && !hasLoadedSpace(p.spaceId)) return;

  // A manifest that never answers must not hold every later write: the Space id names the row.
  const manifest = await within(
    queryClient.ensureQueryData({
      queryKey: ['space-manifest', p.spaceId],
      queryFn: () => spaceRegistry.manifest(p.spaceId),
      staleTime: Infinity,
    }),
    PLACE_MANIFEST_TIMEOUT_MS
  );
  if (stale()) return;

  const name = manifest?.name ?? p.spaceId;
  const labelKey = pageLabelKey(p.spaceId, p.pathname);
  const words = new URLSearchParams(p.search).get('q')?.trim();
  const title = p.override
    ? cleanTitle(p.override)
    : [name, labelKey ? t(labelKey) : '', words ? `“${words}”` : ''].filter(Boolean).join(' · ');
  const value = buildStoredPlace({ pathname: p.pathname, search: p.search, title, at: Date.now() });
  if (!value) return;
  // An address that names a conversation which exists in this page only (its first create failed,
  // or the first send has not made it yet) is not saved: the server has no such conversation to
  // reopen, and the saved place would name it. The earlier place stays.
  const pageOnly = getChatState().localOnly;
  if (p.pathname.split('/').some((part) => part && pageOnly?.[part] !== undefined)) return;

  const stored = await within(
    storeSpacePreference(queryClient, SHELL_SPACE_ID, placeKey(p.spaceId), value).then(() => true),
    PLACE_WRITE_TIMEOUT_MS
  );
  if (!stored) logger.warn('Could not save the place (refused, or no answer in time)');
}

/** The promise's value, or undefined when it fails or takes longer than `ms`. */
function within<T>(promise: Promise<T>, ms: number): Promise<T | undefined> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(undefined), ms);
    promise.then(
      (value) => {
        clearTimeout(timer);
        resolve(value);
      },
      () => {
        clearTimeout(timer);
        resolve(undefined);
      }
    );
  });
}

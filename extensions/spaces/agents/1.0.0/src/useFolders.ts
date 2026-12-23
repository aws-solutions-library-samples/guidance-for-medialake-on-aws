/**
 * The conversation folders: ONE item of the Space's preferences (`folders`), read and changed
 * here, so folders cost one of the Space's 200 stored items.
 *
 * - A change shows at once. It is kept in a queue and written one at a time. Each write first
 *   reads the item FRESH and applies the same change to that value (another tab may have changed
 *   it), then puts it. A refused write (any error) goes back: the screen is rebuilt from the last
 *   accepted value plus the changes still waiting, and a message says nothing changed.
 * - Nothing is written when the item could not be read, or when it is not our shape
 *   (`unreadable`). The one exception is `startOver`, which a person asks for by name.
 * - A change never drops a conversation id it does not know: a conversation just started is not
 *   in the list yet. An id leaves only with `prune` (that conversation was deleted here).
 * - The queue is tenant-bound work. It is registered as in-flight work, so a tenant switch waits
 *   for it, and a change still waiting when the tenant changed is dropped, never sent: the item
 *   belongs to the person and tenant that made the change.
 */
import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
  readSpacePreferenceFresh,
  storeSpacePreference,
  useSpacePreference,
} from '@/features/spaces/preferences';
import { ApiError } from '@/shared/api';
import { toast } from '@/shared/components/ui/primitives';
import { registerInFlightWork, tenantChangeState } from '@/shared/utils/inFlightWork';
import { logger } from '@/utils/logger';
import {
  addFolder,
  deleteFolder,
  moveConversation,
  moveFolder,
  newFolderId,
  pruneConversation,
  readFolders,
  renameFolder,
  type Folder,
  type FolderChange,
  type FolderError,
} from './sessionFolders';

export const FOLDERS_KEY = 'folders';

export type FolderResult =
  { ok: true; id?: string } | { ok: false; error: FolderError | 'not-ready' | 'save-failed' };

export interface FolderMessages {
  /** A cap (20 folders, 250 conversations, the item's size) or the server's "full" answer. */
  full: string;
  /** The save was refused or the item could not be read. */
  failed: string;
}

export interface Folders {
  /** What to show: the saved folders with the changes still waiting on top. */
  folders: Folder[];
  /** The item holds a value that is not ours: show no folders, write nothing but `startOver`. */
  unreadable: boolean;
  /** The item was read and is ours: changes are offered only then. */
  ready: boolean;
  /** A new folder at the front, optionally with a conversation filed in it; `folderId` may be chosen by the caller. */
  create: (name: string, chatId?: string, folderId?: string) => Promise<FolderResult>;
  rename: (folderId: string, name: string) => Promise<FolderResult>;
  remove: (folderId: string) => Promise<FolderResult>;
  /** Move a folder up (-1) or down (+1). */
  shift: (folderId: string, step: -1 | 1) => Promise<FolderResult>;
  /** File a conversation in a folder, or (null) take it out. */
  file: (chatId: string, folderId: string | null) => Promise<FolderResult>;
  /** A conversation was deleted: its id leaves its folder. No write when it was in none. */
  prune: (chatId: string) => Promise<FolderResult>;
  /** Replace an unreadable item with no folders. */
  startOver: () => Promise<FolderResult>;
}

interface Op {
  change: (current: Folder[]) => FolderChange;
  /** Writes no matter what the item holds (start over). */
  force: boolean;
  /** The tenant changes completed when the change was made. */
  tenant: number;
  id?: string;
  resolve: (result: FolderResult) => void;
}

const CAP_ERRORS: ReadonlySet<FolderError> = new Set(['max-folders', 'max-filed', 'too-big']);

const fromList = (list: Folder[] | null): FolderChange =>
  list ? { ok: true, folders: list } : { ok: false, error: 'nothing' };

/** The accepted value with every change still waiting applied; a change that no longer fits is skipped. */
function rebuild(accepted: Folder[], waiting: readonly Op[]): Folder[] {
  let value = accepted;
  for (const op of waiting) {
    const next = op.change(value);
    if (next.ok) value = next.folders;
  }
  return value;
}

export function useFolders(spaceId: string, messages: FolderMessages): Folders {
  const queryClient = useQueryClient();
  const stored = useSpacePreference<unknown>(spaceId, FOLDERS_KEY);
  const loaded = !stored.isLoading && !stored.isError;
  const { exists, value: storedValue } = stored;
  // Memoized: the list builds its rows from this array, so a new one every render redraws it.
  const read = useMemo(() => readFolders(exists ? storedValue : undefined), [exists, storedValue]);
  const ready = loaded && !read.unreadable;

  const [local, setLocal] = useState<Folder[] | null>(null);
  const shown = local ?? read.folders;

  const latest = useRef({ read, ready, loaded, shown, messages, spaceId });
  useLayoutEffect(() => {
    latest.current = { read, ready, loaded, shown, messages, spaceId };
  });
  const queue = useRef({ ops: [] as Op[], busy: false, accepted: [] as Folder[] });

  const refuse = (error: FolderError, toastIt = true) => {
    if (toastIt) {
      toast.error(
        CAP_ERRORS.has(error) ? latest.current.messages.full : latest.current.messages.failed
      );
    }
  };

  const runOne = async (op: Op): Promise<{ result: FolderResult; value?: Folder[] }> => {
    const { spaceId: space } = latest.current;
    const changed = () => tenantChangeState().completed !== op.tenant;
    const dropped = () => {
      logger.warn('[Agents] Dropped a folder write after the tenant changed');
      return { result: { ok: false, error: 'not-ready' } as FolderResult };
    };
    if (changed()) return dropped();
    let fresh;
    try {
      fresh = await readSpacePreferenceFresh<unknown>(queryClient, space, FOLDERS_KEY);
    } catch (error) {
      logger.warn('[Agents] Could not read the folders before a write', { error: String(error) });
      toast.error(latest.current.messages.failed);
      return { result: { ok: false, error: 'save-failed' } };
    }
    if (changed()) return dropped();
    const current = readFolders(fresh.exists ? fresh.value : undefined);
    let next: Folder[];
    if (op.force) {
      next = [];
    } else {
      if (current.unreadable) {
        toast.error(latest.current.messages.failed);
        return { result: { ok: false, error: 'not-ready' } };
      }
      const change = op.change(current.folders);
      if (!change.ok) {
        // Already so on the fresh item: nothing to write, and nothing went wrong.
        if (change.error === 'nothing')
          return { result: { ok: true, id: op.id }, value: current.folders };
        refuse(change.error);
        return { result: change, value: current.folders };
      }
      next = change.folders;
    }
    try {
      await storeSpacePreference(queryClient, space, FOLDERS_KEY, { folders: next });
    } catch (error) {
      logger.warn('[Agents] Could not store the folders', { error: String(error) });
      const full = error instanceof ApiError && (error.status === 409 || error.status === 413);
      toast.error(full ? latest.current.messages.full : latest.current.messages.failed);
      return { result: { ok: false, error: 'save-failed' }, value: current.folders };
    }
    return { result: { ok: true, id: op.id }, value: next };
  };

  const drain = async () => {
    const q = queue.current;
    q.busy = true;
    // Registered as in-flight work while it runs: a tenant switch waits for it before the token
    // changes, so a change of the old tenant is never sent under the new tenant's token.
    let done!: () => void;
    const finished = new Promise<void>((resolve) => (done = resolve));
    const unregister = registerInFlightWork(() => finished);
    try {
      while (q.ops.length > 0) {
        const op = q.ops[0];
        const outcome = await runOne(op);
        q.ops.shift();
        if (outcome.value) q.accepted = outcome.value;
        const value = rebuild(q.accepted, q.ops);
        latest.current = { ...latest.current, shown: value };
        setLocal(q.ops.length > 0 ? value : null);
        op.resolve(outcome.result);
      }
    } finally {
      q.busy = false;
      unregister();
      done();
    }
  };

  const enqueue = (
    change: (current: Folder[]) => FolderChange,
    options: { force?: boolean; id?: string } = {}
  ) =>
    new Promise<FolderResult>((resolve) => {
      const q = queue.current;
      const now = latest.current;
      const force = options.force === true;
      // No change while a tenant switch runs, and none before the item was read.
      if (tenantChangeState().running || !(force ? now.loaded : now.ready)) {
        resolve({ ok: false, error: 'not-ready' });
        return;
      }
      // The same change on what is shown: a refusal that needs no server (a name, a cap) is
      // answered now, and a change that is already so writes nothing.
      const checked = force ? { ok: true as const, folders: [] as Folder[] } : change(now.shown);
      if (!checked.ok) {
        if (checked.error === 'nothing') resolve({ ok: true, id: options.id });
        else {
          refuse(checked.error, CAP_ERRORS.has(checked.error));
          resolve(checked);
        }
        return;
      }
      if (q.ops.length === 0) q.accepted = now.read.folders;
      q.ops.push({
        change,
        force,
        tenant: tenantChangeState().completed,
        id: options.id,
        resolve,
      });
      latest.current = { ...now, shown: checked.folders };
      setLocal(checked.folders);
      if (!q.busy) void drain();
    });

  return {
    folders: shown,
    unreadable: read.unreadable,
    ready,
    create: (name, chatId, folderId) => {
      const id = folderId ?? newFolderId(new Set(latest.current.shown.map((folder) => folder.id)));
      return enqueue((current) => addFolder(current, id, name, chatId), {
        id,
      });
    },
    rename: (folderId, name) => enqueue((current) => renameFolder(current, folderId, name)),
    remove: (folderId) => enqueue((current) => deleteFolder(current, folderId)),
    shift: (folderId, step) => enqueue((current) => moveFolder(current, folderId, step)),
    file: (chatId, folderId) => enqueue((current) => moveConversation(current, chatId, folderId)),
    prune: (chatId) => enqueue((current) => fromList(pruneConversation(current, chatId))),
    startOver: () => enqueue(() => ({ ok: true, folders: [] }), { force: true }),
  };
}

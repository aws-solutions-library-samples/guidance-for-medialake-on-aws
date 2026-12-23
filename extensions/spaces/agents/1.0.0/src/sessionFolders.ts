/**
 * The folders' rules, with no React in them: reading the stored item, the caps, folder names, the
 * moves, what a drop means, and the list layout (pinned, folders, day groups).
 *
 * The stored item is ONE preference, `folders`: `{ folders: [{ id, name, chats: [sessionId] }] }`.
 * Order of `folders` is the order shown. Order inside a folder is not stored: newest first.
 *
 * Two rules the callers rely on:
 * - Every change takes the item as it is NOW and returns the next one, or says why not. Nothing
 *   here drops a conversation id it does not know: a conversation that was just started is not
 *   in the list yet, and an id that is gone is pruned only by `pruneConversation`.
 * - A value that is not this shape is `unreadable`, never "empty": nobody writes over it.
 */
import { groupSessions, type GroupableSession, type SessionGroup } from './sessionGroups';

export const MAX_FOLDERS = 20;
/** Conversations filed in folders, all folders together. */
export const MAX_FILED = 250;
export const MAX_NAME = 40;
/** The server refuses an item over 16 KiB; this backstop covers a caller-chosen long id. */
export const MAX_BYTES = 15500;

export interface Folder {
  id: string;
  name: string;
  /** Conversation ids. */
  chats: string[];
}

export interface FolderRead {
  folders: Folder[];
  /** The stored value is not our shape: show no folders and write nothing over it. */
  unreadable: boolean;
}

export type FolderError =
  | 'name-empty'
  | 'name-long'
  | 'name-duplicate'
  | 'max-folders'
  | 'max-filed'
  | 'too-big'
  | 'no-folder'
  | 'nothing';

export type FolderChange = { ok: true; folders: Folder[] } | { ok: false; error: FolderError };

const refuse = (error: FolderError): FolderChange => ({ ok: false, error });
const accept = (folders: Folder[]): FolderChange => ({ ok: true, folders });

/**
 * The stored item, read defensively. An absent item (`undefined`) is no folders. Anything that is
 * not the shape is unreadable. A conversation named by two folders stays in the first.
 */
export function readFolders(value: unknown): FolderRead {
  if (value === undefined) return { folders: [], unreadable: false };
  const bad: FolderRead = { folders: [], unreadable: true };
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return bad;
  const list = (value as { folders?: unknown }).folders;
  if (!Array.isArray(list)) return bad;
  const seenFolders = new Set<string>();
  const seenChats = new Set<string>();
  const folders: Folder[] = [];
  for (const item of list) {
    if (typeof item !== 'object' || item === null || Array.isArray(item)) return bad;
    const { id, name, chats } = item as Record<string, unknown>;
    if (typeof id !== 'string' || id === '' || typeof name !== 'string' || !Array.isArray(chats)) {
      return bad;
    }
    if (seenFolders.has(id) || chats.some((c) => typeof c !== 'string' || c === '')) return bad;
    seenFolders.add(id);
    const mine: string[] = [];
    for (const chat of chats as string[]) {
      if (seenChats.has(chat)) continue;
      seenChats.add(chat);
      mine.push(chat);
    }
    folders.push({ id, name, chats: mine });
  }
  return { folders, unreadable: false };
}

/** The JSON bytes of the stored item (compact, UTF-8), as the server counts them. */
export function byteSize(folders: readonly Folder[]): number {
  return new TextEncoder().encode(JSON.stringify({ folders })).length;
}

const filedCount = (folders: readonly Folder[]) =>
  folders.reduce((sum, folder) => sum + folder.chats.length, 0);

/** The cap a change would break, only when the change makes that number bigger. */
function capError(before: readonly Folder[], after: readonly Folder[]): FolderError | null {
  if (after.length > MAX_FOLDERS && after.length > before.length) return 'max-folders';
  const filed = filedCount(after);
  if (filed > MAX_FILED && filed > filedCount(before)) return 'max-filed';
  if (byteSize(after) > MAX_BYTES && byteSize(after) > byteSize(before)) return 'too-big';
  return null;
}

const TAB_LIKE = /[\t\n\r\f\v]/g;
// Control characters, zero-width and invisible characters (U+200B to U+200F, U+2060 to U+2064,
// U+00AD, U+034F, U+180E, U+3164, U+FEFF, the tag characters), and the direction marks, overrides
// and isolates (U+061C, U+202A to U+202E, U+2066 to U+2069).
/* eslint-disable no-control-regex, no-misleading-character-class */
const HIDDEN =
  /[\u0000-\u001F\u007F-\u009F\u00AD\u034F\u061C\u180E\u200B-\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\u3164\uFEFF\u{E0000}-\u{E007F}]/gu;
/* eslint-enable no-control-regex, no-misleading-character-class */

/**
 * A folder name as it is kept: hidden characters out, runs of spaces made one, trimmed. Null when
 * nothing is left or it is over 40 characters (code points). Emoji stay. It is shown as plain
 * text only.
 */
export function cleanName(raw: string): string | null {
  const name = raw.replace(TAB_LIKE, ' ').replace(HIDDEN, '').replace(/\s+/g, ' ').trim();
  if (name === '' || [...name].length > MAX_NAME) return null;
  return name;
}

function nameError(raw: string): FolderError {
  const stripped = raw.replace(TAB_LIKE, ' ').replace(HIDDEN, '').replace(/\s+/g, ' ').trim();
  return stripped === '' ? 'name-empty' : 'name-long';
}

const sameName = (a: string, b: string) =>
  a.normalize('NFKC').toLowerCase() === b.normalize('NFKC').toLowerCase();

/** A new folder id: `f-` and six base-36 characters, not one already used. */
export function newFolderId(
  used: ReadonlySet<string>,
  random: () => number = () => crypto.getRandomValues(new Uint8Array(1))[0] % 36
): string {
  for (;;) {
    let id = 'f-';
    for (let i = 0; i < 6; i += 1) id += (random() % 36).toString(36);
    if (!used.has(id)) return id;
  }
}

const without = (folders: readonly Folder[], chatId: string): Folder[] =>
  folders.map((folder) =>
    folder.chats.includes(chatId)
      ? { ...folder, chats: folder.chats.filter((c) => c !== chatId) }
      : folder
  );

/** A new folder at the front, optionally with one conversation filed in it. */
export function addFolder(
  folders: readonly Folder[],
  id: string,
  rawName: string,
  chatId?: string
): FolderChange {
  const name = cleanName(rawName);
  if (name === null) return refuse(nameError(rawName));
  if (folders.some((folder) => sameName(folder.name, name))) return refuse('name-duplicate');
  const base = chatId ? without(folders, chatId) : [...folders];
  const next = [{ id, name, chats: chatId ? [chatId] : [] }, ...base];
  const error = capError(folders, next);
  return error ? refuse(error) : accept(next);
}

export function renameFolder(
  folders: readonly Folder[],
  id: string,
  rawName: string
): FolderChange {
  if (!folders.some((folder) => folder.id === id)) return refuse('no-folder');
  const name = cleanName(rawName);
  if (name === null) return refuse(nameError(rawName));
  if (folders.some((folder) => folder.id !== id && sameName(folder.name, name))) {
    return refuse('name-duplicate');
  }
  const next = folders.map((folder) => (folder.id === id ? { ...folder, name } : folder));
  const error = capError(folders, next);
  return error ? refuse(error) : accept(next);
}

/** The folder goes; every conversation in it goes back to the day groups, none is deleted. */
export function deleteFolder(folders: readonly Folder[], id: string): FolderChange {
  if (!folders.some((folder) => folder.id === id)) return refuse('no-folder');
  return accept(folders.filter((folder) => folder.id !== id));
}

/** Move a folder one place up (-1) or down (+1). */
export function moveFolder(folders: readonly Folder[], id: string, step: -1 | 1): FolderChange {
  const at = folders.findIndex((folder) => folder.id === id);
  if (at < 0) return refuse('no-folder');
  const to = at + step;
  if (to < 0 || to >= folders.length) return refuse('nothing');
  const next = [...folders];
  [next[at], next[to]] = [next[to], next[at]];
  return accept(next);
}

/**
 * File a conversation in a folder, or (`folderId` null) take it out of its folder. It leaves every
 * other folder. The menu and a drag both end here, so they store the same value.
 */
export function moveConversation(
  folders: readonly Folder[],
  chatId: string,
  folderId: string | null
): FolderChange {
  if (folderId !== null && !folders.some((folder) => folder.id === folderId)) {
    return refuse('no-folder');
  }
  const next = without(folders, chatId).map((folder) =>
    folder.id === folderId ? { ...folder, chats: [...folder.chats, chatId] } : folder
  );
  if (JSON.stringify(next) === JSON.stringify(folders)) return refuse('nothing');
  const error = capError(folders, next);
  return error ? refuse(error) : accept(next);
}

/** The folders without a deleted conversation; null when it was in none (nothing to write). */
export function pruneConversation(folders: readonly Folder[], chatId: string): Folder[] | null {
  return folders.some((folder) => folder.chats.includes(chatId)) ? without(folders, chatId) : null;
}

export type DropPart = 'head' | 'body';

/** The id a folder's header or body registers as a drop zone. */
export const folderDropId = (part: DropPart, folderId: string) => `folder-${part}:${folderId}`;
/** The one drop zone for the day groups (and Pinned): dropping there takes a conversation out. */
export const DAYS_DROP_ID = 'days';
/** The drop zone of one day group (each zone needs its own id; all of them mean "take out"). */
export const dayDropId = (group: string) => `${DAYS_DROP_ID}:${group}`;

export type Drop = { kind: 'folder'; folderId: string } | { kind: 'out' };

/** What a drop on `overId` means; null for anything else (a drop anywhere else does nothing). */
export function dropTarget(overId: string | null | undefined): Drop | null {
  if (typeof overId !== 'string') return null;
  if (overId === DAYS_DROP_ID) return { kind: 'out' };
  if (overId.startsWith(`${DAYS_DROP_ID}:`) && overId.length > DAYS_DROP_ID.length + 1) {
    return { kind: 'out' };
  }
  for (const part of ['head', 'body'] as const) {
    const prefix = `folder-${part}:`;
    if (overId.startsWith(prefix) && overId.length > prefix.length) {
      return { kind: 'folder', folderId: overId.slice(prefix.length) };
    }
  }
  return null;
}

/** The part of the library's drag end event the page reads (a test makes one up). */
export interface DragEndLike {
  active: { id: string | number };
  over: { id: string | number } | null;
}

/** A drag ended: tell the page what was dropped where. A drop anywhere else says nothing. */
export function handleDragEnd(
  event: DragEndLike,
  onDrop: (sessionId: string, drop: Drop) => void
): void {
  const drop = dropTarget(event.over === null ? null : String(event.over.id));
  if (drop) onDrop(String(event.active.id), drop);
}

export interface FolderSection<T> {
  folder: Folder;
  /** The folder's conversations to show: known, not pinned, matching the search, newest first. */
  sessions: T[];
  count: number;
  /** Conversations of the folder that are pinned (listed under Pinned, not here). */
  pinnedCount: number;
  /** Its conversations are listed (and in the arrow-key list). */
  open: boolean;
  /** The open conversation is in this folder, whether or not it is listed. */
  containsActive: boolean;
}

export interface ListLayout<T extends GroupableSession> {
  pinned: T[];
  folders: FolderSection<T>[];
  /** The day groups (no Pinned): conversations in no folder. */
  days: SessionGroup<T>[];
  /** Pinned conversation id to the name of the folder it belongs to. */
  folderOf: Map<string, string>;
}

export interface LayoutInput {
  now: number;
  query: string;
  /** Folder ids the person folded in this browser. */
  closed: ReadonlySet<string>;
  activeId: string | null;
}

/**
 * The list to show: Pinned, then the folders, then the day groups.
 *
 * A pinned conversation in a folder shows once, under Pinned (rows are found by id, so a
 * conversation on screen twice would break focus). A filed conversation is not in the day groups.
 * Ids of conversations that do not exist show nothing. A search filters by title: a folded folder
 * with a match is open for that search, a folder with none is left out.
 */
export function layoutRows<T extends GroupableSession>(
  sessions: readonly T[],
  pins: readonly string[],
  folders: readonly Folder[],
  { now, query, closed, activeId }: LayoutInput
): ListLayout<T> {
  const searching = query.trim() !== '';
  const pinSet = new Set(pins);
  const folderOfId = new Map<string, Folder>();
  for (const folder of folders) {
    for (const chat of folder.chats) if (!folderOfId.has(chat)) folderOfId.set(chat, folder);
  }
  const rest = sessions.filter((s) => pinSet.has(s.id) || !folderOfId.has(s.id));
  const groups = groupSessions(rest, pins, now, query);
  const pinned = groups.find((g) => g.id === 'pinned')?.sessions ?? [];
  const days = groups.filter((g) => g.id !== 'pinned');

  const folderOf = new Map<string, string>();
  for (const s of pinned) {
    const folder = folderOfId.get(s.id);
    if (folder) folderOf.set(s.id, folder.name);
  }

  const known = new Map(sessions.map((s) => [s.id, s]));
  const sections: FolderSection<T>[] = [];
  for (const folder of folders) {
    const members = folder.chats
      .filter((id) => folderOfId.get(id) === folder)
      .map((id) => known.get(id))
      .filter((s): s is T => s !== undefined);
    const mine = members.filter((s) => !pinSet.has(s.id));
    const shown = groupSessions(mine, [], now, query).flatMap((g) => g.sessions);
    if (searching && shown.length === 0) continue;
    sections.push({
      folder,
      sessions: shown,
      count: shown.length,
      pinnedCount: members.length - mine.length,
      open: searching ? true : !closed.has(folder.id),
      containsActive: activeId !== null && mine.some((s) => s.id === activeId),
    });
  }
  return { pinned, folders: sections, days, folderOf };
}

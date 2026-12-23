/**
 * Agents folders: the pure rules. Reading the stored item, the caps, names, the moves, the list
 * layout and what a drop means. No React, no network; `now` is passed in.
 */
import { describe, expect, it } from 'vitest';
import {
  addFolder,
  byteSize,
  cleanName,
  dayDropId,
  deleteFolder,
  dropTarget,
  folderDropId,
  layoutRows,
  MAX_BYTES,
  MAX_FILED,
  MAX_FOLDERS,
  moveConversation,
  moveFolder,
  newFolderId,
  pruneConversation,
  readFolders,
  renameFolder,
  type Folder,
} from '@/spaces/agents/src/sessionFolders';

const NOW = new Date(2026, 11, 18, 15, 0, 0).getTime();
const at = (dayOffset: number, hour = 10) =>
  new Date(2026, 11, 18 + dayOffset, hour, 0, 0).getTime();
const s = (id: string, title: string, updatedAt: number | undefined) => ({ id, title, updatedAt });
const f = (id: string, name: string, chats: string[] = []): Folder => ({ id, name, chats });
const ok = (change: { ok: boolean }) => change.ok;
const folders = (change: { ok: boolean; folders?: Folder[] }) =>
  change.ok ? change.folders : 'refused';
const error = (change: { ok: boolean; error?: string }) => (change.ok ? 'ok' : change.error);

describe('readFolders', () => {
  it('reads a missing item as no folders, readable', () => {
    expect(readFolders(undefined)).toEqual({ folders: [], unreadable: false });
  });

  it('reads the stored shape', () => {
    const value = { folders: [{ id: 'f-1', name: 'Launch', chats: ['a', 'b'] }] };
    expect(readFolders(value)).toEqual({
      folders: [f('f-1', 'Launch', ['a', 'b'])],
      unreadable: false,
    });
  });

  it.each([
    ['null', null],
    ['a string', 'junk'],
    ['an array', []],
    ['no folders field', {}],
    ['folders not an array', { folders: 'x' }],
    ['a folder that is not an object', { folders: [3] }],
    ['a folder without an id', { folders: [{ name: 'A', chats: [] }] }],
    ['a folder with an empty id', { folders: [{ id: '', name: 'A', chats: [] }] }],
    ['a folder name that is not a string', { folders: [{ id: 'f-1', name: 4, chats: [] }] }],
    ['chats that are not an array', { folders: [{ id: 'f-1', name: 'A', chats: 'a' }] }],
    ['a chat that is not a string', { folders: [{ id: 'f-1', name: 'A', chats: [1] }] }],
    [
      'the same folder id twice',
      {
        folders: [
          { id: 'f-1', name: 'A', chats: [] },
          { id: 'f-1', name: 'B', chats: [] },
        ],
      },
    ],
  ])('says unreadable, not empty, for %s', (_name, value) => {
    expect(readFolders(value)).toEqual({ folders: [], unreadable: true });
  });

  it('keeps a conversation in the first folder that names it', () => {
    const value = {
      folders: [
        { id: 'f-1', name: 'A', chats: ['x', 'y', 'x'] },
        { id: 'f-2', name: 'B', chats: ['y', 'z'] },
      ],
    };
    expect(readFolders(value).folders).toEqual([f('f-1', 'A', ['x', 'y']), f('f-2', 'B', ['z'])]);
  });
});

describe('cleanName', () => {
  it('trims and collapses inner spaces', () => {
    expect(cleanName('  Launch    week \t')).toBe('Launch week');
  });

  it('removes control, zero-width and direction-override characters, keeps emoji', () => {
    expect(cleanName('La\u200Bunch\u202E \u2066week\u2069\u0007 \u{1F680}')).toBe(
      'Launch week \u{1F680}'
    );
  });

  it('refuses an empty name and one over 40 characters', () => {
    expect(cleanName('   ')).toBeNull();
    expect(cleanName('\u200B\u200B')).toBeNull();
    expect(cleanName('x'.repeat(41))).toBeNull();
    expect(cleanName('x'.repeat(40))).toBe('x'.repeat(40));
  });

  it('counts characters, not UTF-16 units', () => {
    expect(cleanName('\u{1F680}'.repeat(40))).toBe('\u{1F680}'.repeat(40));
    expect(cleanName('\u{1F680}'.repeat(41))).toBeNull();
  });

  it('leaves markup as plain text', () => {
    expect(cleanName('<img onerror=x>')).toBe('<img onerror=x>');
  });
});

describe('newFolderId', () => {
  it('is f- and six base-36 characters, and not one already used', () => {
    const id = newFolderId(new Set());
    expect(id).toMatch(/^f-[0-9a-z]{6}$/);
    const values = [1, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 2];
    let at = 0;
    const rng = () => values[at++] % 36;
    expect(newFolderId(new Set(['f-111111']), rng)).toBe('f-222222');
  });
});

describe('addFolder', () => {
  it('puts a new folder first', () => {
    const change = addFolder([f('f-1', 'A')], 'f-2', 'B');
    expect(folders(change)).toEqual([f('f-2', 'B'), f('f-1', 'A')]);
  });

  it('can file a conversation in the folder it makes, taking it out of the others', () => {
    const change = addFolder([f('f-1', 'A', ['x'])], 'f-2', 'B', 'x');
    expect(folders(change)).toEqual([f('f-2', 'B', ['x']), f('f-1', 'A')]);
  });

  it('refuses a duplicate name ignoring case, and a bad name', () => {
    expect(error(addFolder([f('f-1', 'Launch')], 'f-2', ' lAUNCH '))).toBe('name-duplicate');
    expect(error(addFolder([], 'f-2', '  '))).toBe('name-empty');
    expect(error(addFolder([], 'f-2', 'x'.repeat(41)))).toBe('name-long');
  });

  it('refuses the 21st folder and the 251st filed conversation, and removes nothing', () => {
    const twenty = Array.from({ length: MAX_FOLDERS }, (_, i) => f(`f-${i}`, `Folder ${i}`));
    expect(error(addFolder(twenty, 'f-new', 'One more'))).toBe('max-folders');
    const full = [
      f(
        'f-1',
        'A',
        Array.from({ length: MAX_FILED }, (_, i) => `s${i}`)
      ),
    ];
    expect(error(addFolder(full, 'f-2', 'B', 'extra'))).toBe('max-filed');
    expect(error(moveConversation(full, 'extra', 'f-1'))).toBe('max-filed');
    expect(full[0].chats).toHaveLength(MAX_FILED);
  });

  it('refuses a write over the byte backstop', () => {
    const long = 'x'.repeat(300);
    const big = [
      f(
        'f-1',
        'A',
        Array.from({ length: 60 }, (_, i) => `${long}${i}`)
      ),
    ];
    expect(byteSize(big)).toBeGreaterThan(MAX_BYTES);
    expect(error(addFolder(big, 'f-2', 'B'))).toBe('too-big');
  });
});

describe('moveConversation', () => {
  const start = [f('f-1', 'A', ['x']), f('f-2', 'B', ['y'])];

  it('removes the id from every other folder', () => {
    expect(folders(moveConversation(start, 'x', 'f-2'))).toEqual([
      f('f-1', 'A'),
      f('f-2', 'B', ['y', 'x']),
    ]);
  });

  it('to no folder takes it out', () => {
    expect(folders(moveConversation(start, 'x', null))).toEqual([
      f('f-1', 'A'),
      f('f-2', 'B', ['y']),
    ]);
  });

  it('files a conversation the item has never seen, even when nothing else is known', () => {
    expect(folders(moveConversation([f('f-1', 'A')], 'brand-new', 'f-1'))).toEqual([
      f('f-1', 'A', ['brand-new']),
    ]);
  });

  it('says nothing to write when it is already there, and refuses an unknown folder', () => {
    expect(error(moveConversation(start, 'x', 'f-1'))).toBe('nothing');
    expect(error(moveConversation(start, 'nobody', null))).toBe('nothing');
    expect(error(moveConversation(start, 'x', 'f-9'))).toBe('no-folder');
  });

  it('never drops another conversation the list does not know', () => {
    const next = folders(moveConversation([f('f-1', 'A', ['ghost'])], 'x', 'f-1')) as Folder[];
    expect(next[0].chats).toEqual(['ghost', 'x']);
  });
});

describe('renameFolder', () => {
  it('renames, trims, and keeps the order and the chats', () => {
    const change = renameFolder([f('f-1', 'A', ['x']), f('f-2', 'B')], 'f-1', '  Alpha ');
    expect(folders(change)).toEqual([f('f-1', 'Alpha', ['x']), f('f-2', 'B')]);
  });

  it('refuses a duplicate of another folder, but not the folder own name in another case', () => {
    expect(error(renameFolder([f('f-1', 'A'), f('f-2', 'B')], 'f-1', 'b'))).toBe('name-duplicate');
    expect(ok(renameFolder([f('f-1', 'A'), f('f-2', 'B')], 'f-1', 'a'))).toBe(true);
  });

  it('refuses an unknown folder and a bad name', () => {
    expect(error(renameFolder([f('f-1', 'A')], 'f-9', 'Z'))).toBe('no-folder');
    expect(error(renameFolder([f('f-1', 'A')], 'f-1', ''))).toBe('name-empty');
  });
});

describe('deleteFolder', () => {
  it('removes only the folder; its conversations are not removed from anywhere else', () => {
    const start = [f('f-1', 'A', ['x', 'y']), f('f-2', 'B', ['z'])];
    expect(folders(deleteFolder(start, 'f-1'))).toEqual([f('f-2', 'B', ['z'])]);
    expect(error(deleteFolder(start, 'f-9'))).toBe('no-folder');
  });
});

describe('moveFolder', () => {
  const start = [f('f-1', 'A'), f('f-2', 'B'), f('f-3', 'C')];
  it('swaps with the neighbour', () => {
    expect((folders(moveFolder(start, 'f-2', 1)) as Folder[]).map((x) => x.id)).toEqual([
      'f-1',
      'f-3',
      'f-2',
    ]);
    expect((folders(moveFolder(start, 'f-2', -1)) as Folder[]).map((x) => x.id)).toEqual([
      'f-2',
      'f-1',
      'f-3',
    ]);
  });
  it('does nothing at the ends', () => {
    expect(error(moveFolder(start, 'f-1', -1))).toBe('nothing');
    expect(error(moveFolder(start, 'f-3', 1))).toBe('nothing');
    expect(error(moveFolder(start, 'f-9', 1))).toBe('no-folder');
  });
});

describe('pruneConversation', () => {
  it('drops a deleted conversation from its folder', () => {
    expect(pruneConversation([f('f-1', 'A', ['x', 'y'])], 'x')).toEqual([f('f-1', 'A', ['y'])]);
  });
  it('says nothing to write for an id in no folder', () => {
    expect(pruneConversation([f('f-1', 'A', ['y'])], 'x')).toBeNull();
  });
});

describe('dropTarget', () => {
  it('folder header and folder body mean move in', () => {
    expect(dropTarget(folderDropId('head', 'f-1'))).toEqual({ kind: 'folder', folderId: 'f-1' });
    expect(dropTarget(folderDropId('body', 'f-1'))).toEqual({ kind: 'folder', folderId: 'f-1' });
  });
  it('the day groups mean take out', () => {
    expect(dropTarget('days')).toEqual({ kind: 'out' });
    expect(dropTarget(dayDropId('today'))).toEqual({ kind: 'out' });
    expect(dropTarget('days:')).toBeNull();
    expect(dropTarget('daysx')).toBeNull();
  });
  it('anything else, or nothing, means nothing', () => {
    expect(dropTarget('something')).toBeNull();
    expect(dropTarget(null)).toBeNull();
    expect(dropTarget(undefined)).toBeNull();
    expect(dropTarget(folderDropId('head', ''))).toBeNull();
  });
});

describe('layoutRows', () => {
  const sessions = [
    s('p', 'Pinned one', at(0)),
    s('a', 'Alpha plan', at(-2)),
    s('b', 'Beta plan', at(-1)),
    s('c', 'Gamma', at(0)),
    s('d', 'Delta', at(-40)),
  ];
  const list = [f('f-1', 'Launch', ['a', 'b', 'p', 'ghost']), f('f-2', 'Empty')];
  const ids = (xs: { id: string }[]) => xs.map((x) => x.id);
  const base = { now: NOW, query: '', closed: new Set<string>(), activeId: null as string | null };

  it('shows a pinned filed conversation once, under Pinned, and says which folder', () => {
    const rows = layoutRows(sessions, ['p'], list, base);
    expect(ids(rows.pinned)).toEqual(['p']);
    expect(rows.folderOf.get('p')).toBe('Launch');
    const all = [
      ...ids(rows.pinned),
      ...rows.folders.flatMap((x) => ids(x.sessions)),
      ...rows.days.flatMap((g) => ids(g.sessions)),
    ];
    expect(all.sort()).toEqual(['a', 'b', 'c', 'd', 'p']);
    expect(rows.folders[0].sessions.map((x) => x.id)).toEqual(['b', 'a']);
    expect(rows.folders[0].count).toBe(2);
    expect(rows.folders[0].pinnedCount).toBe(1);
  });

  it('keeps unknown ids out of the view and filed conversations out of the day groups', () => {
    const rows = layoutRows(sessions, [], list, base);
    expect(rows.folders[0].sessions.map((x) => x.id)).toEqual(['p', 'b', 'a']);
    expect(rows.days.flatMap((g) => ids(g.sessions))).toEqual(['c', 'd']);
  });

  it('shows an empty folder, and a folder with no folders at all as no rows', () => {
    expect(layoutRows(sessions, [], list, base).folders[1].sessions).toEqual([]);
    expect(layoutRows(sessions, [], [], base).folders).toEqual([]);
  });

  it('lists conversations newest first inside a folder', () => {
    const rows = layoutRows(sessions, [], [f('f-1', 'L', ['a', 'c', 'b'])], base);
    expect(ids(rows.folders[0].sessions)).toEqual(['c', 'b', 'a']);
  });

  it('opens a folded folder with a match for the search only, and hides one with none', () => {
    const closed = new Set(['f-1', 'f-2']);
    const rest = layoutRows(sessions, [], list, { ...base, closed });
    expect(rest.folders.map((x) => [x.folder.id, x.open])).toEqual([
      ['f-1', false],
      ['f-2', false],
    ]);
    const searching = layoutRows(sessions, [], list, { ...base, closed, query: 'plan' });
    expect(searching.folders.map((x) => [x.folder.id, x.open])).toEqual([['f-1', true]]);
    expect(ids(searching.folders[0].sessions)).toEqual(['b', 'a']);
    expect(layoutRows(sessions, [], list, { ...base, closed, query: 'zzz' }).folders).toEqual([]);
  });

  it('marks a hand-folded folder that holds the open conversation', () => {
    const rows = layoutRows(sessions, [], list, {
      ...base,
      closed: new Set(['f-1']),
      activeId: 'a',
    });
    expect(rows.folders[0].open).toBe(false);
    expect(rows.folders[0].containsActive).toBe(true);
    expect(
      layoutRows(sessions, [], list, { ...base, activeId: 'c' }).folders[0].containsActive
    ).toBe(false);
  });
});

/**
 * The Agents list with folders, rendered directly: folder headers and rows in one arrow-key list,
 * one Tab stop, the status dot of a folded folder, the open-conversation marker, bad saved data.
 * The parent's dialogs and the stored item are not here; the list only asks.
 */
import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';
import { SessionList, type SessionListProps } from '@/spaces/agents/src/SessionList';
import type { Folder } from '@/spaces/agents/src/sessionFolders';
import type { SessionStatus } from '@/spaces/agents/src/sessionStatus';

const HERE = dirname(fileURLToPath(import.meta.url));
const SOURCE = join(HERE, '../../../../../extensions/spaces/agents/1.0.0');
const readLocale = (lang: string) =>
  JSON.parse(readFileSync(join(SOURCE, 'locales', `${lang}.json`), 'utf8'));
const EN = readLocale('en');

const NOW = new Date(2026, 11, 18, 15, 0, 0).getTime();
const at = (dayOffset: number, hour = 10) =>
  new Date(2026, 11, 18 + dayOffset, hour, 0, 0).getTime();

const SESSIONS = [
  { id: 'pin1', title: 'Pinned plan', updatedAt: at(0, 14) },
  { id: 'a1', title: 'Alpha', updatedAt: at(0, 12) },
  { id: 'a2', title: 'Beta', updatedAt: at(-1) },
  { id: 'g1', title: 'Gamma', updatedAt: at(0, 9) },
  { id: 'g2', title: 'Delta', updatedAt: at(-4) },
  { id: 'g3', title: 'Epsilon', updatedAt: at(-30) },
  { id: 'g4', title: 'Zeta', updatedAt: at(-1, 8) },
];
const f = (id: string, name: string, chats: string[] = []): Folder => ({ id, name, chats });
const FOLDERS = [
  f('f-1', 'Launch', ['pin1', 'a1', 'a2']),
  f('f-2', 'Cuts', ['g2']),
  f('f-3', 'Empty'),
];

const handlers = () => ({
  onOpen: vi.fn(),
  onNew: vi.fn(),
  onRename: vi.fn(),
  onDelete: vi.fn(),
  onTogglePin: vi.fn(),
  onToggleWidth: vi.fn(),
  onToggleFold: vi.fn(),
  onStartOver: vi.fn(),
  onRenameFolder: vi.fn(),
  onDeleteFolder: vi.fn(),
  onCreate: vi.fn(),
  onShiftFolder: vi.fn(),
  onNewInFolder: vi.fn(),
  onMoveToFolder: vi.fn(),
  onRemoveFromFolder: vi.fn(),
});
let h = handlers();

type Overrides = Partial<SessionListProps> & {
  folders?: Folder[];
  closed?: string[];
  unreadable?: boolean;
};

function renderList(o: Overrides = {}) {
  const { folders = FOLDERS, closed = ['f-2'], unreadable = false, ...rest } = o;
  const manifest = { id: 'agents' } as unknown as SpaceManifest;
  const value: SpaceContextValue = {
    id: 'agents',
    manifest,
    subpath: '',
    navigate: vi.fn(),
    missingScopes: [],
  };
  const props: SessionListProps = {
    variant: 'full',
    label: 'Conversations',
    sessions: SESSIONS,
    activeId: null,
    statusOf: () => 'idle' as SessionStatus,
    unread: [],
    pins: ['pin1'],
    canPin: true,
    onOpen: h.onOpen,
    onNew: h.onNew,
    onRename: h.onRename,
    onDelete: h.onDelete,
    onTogglePin: h.onTogglePin,
    onToggleWidth: h.onToggleWidth,
    widthButton: 'collapse',
    now: NOW,
    folderList: {
      folders,
      unreadable,
      closed,
      onToggleFold: h.onToggleFold,
      onStartOver: h.onStartOver,
      onRenameFolder: h.onRenameFolder,
      onDeleteFolder: h.onDeleteFolder,
      canEdit: true,
      onCreate: h.onCreate,
      onShiftFolder: h.onShiftFolder,
      onNewInFolder: h.onNewInFolder,
      onMoveToFolder: h.onMoveToFolder,
      onRemoveFromFolder: h.onRemoveFromFolder,
    },
    ...rest,
  };
  return render(
    <SpaceContext.Provider value={value}>
      <SessionList {...props} />
    </SpaceContext.Provider>
  );
}

beforeEach(() => {
  registerSpaceStrings('agents', { en: readLocale('en'), fr: readLocale('fr') });
  h = handlers();
});

const navKeys = () =>
  [...document.querySelectorAll<HTMLElement>('[data-nav]')].map((n) => n.dataset.nav);
const stops = () =>
  [...document.querySelectorAll<HTMLElement>('[data-nav]')].filter((n) => n.tabIndex === 0);
const header = (id: string) => document.querySelector<HTMLElement>(`[data-nav="f:${id}"]`)!;
const row = (id: string) => document.querySelector<HTMLElement>(`[data-session-row="${id}"]`);
const focus = (el: HTMLElement) => act(() => el.focus());
const nav = () => screen.getByRole('navigation', { name: 'Conversations' });
const search = () => screen.getByRole('searchbox');

describe('the list with folders', () => {
  it('lists Pinned, then the folders, then the day groups, in one order', () => {
    renderList();
    expect(navKeys()).toEqual([
      's:pin1',
      'f:f-1',
      's:a1',
      's:a2',
      'f:f-2',
      'f:f-3',
      'new',
      's:g1',
      's:g4',
    ]);
  });

  it('shows each conversation at most once, a pinned filed one under Pinned with its folder', () => {
    renderList();
    for (const s of SESSIONS) {
      expect(document.querySelectorAll(`[data-session-row="${s.id}"]`).length).toBeLessThanOrEqual(
        1
      );
    }
    const pinned = screen.getByRole('region', { name: EN.SESSIONS.GROUP_PINNED });
    expect(pinned.contains(row('pin1'))).toBe(true);
    expect(row('pin1')).toHaveTextContent('in Launch');
    // The folder's own list does not hold it again.
    const launch = within(screen.getByRole('region', { name: 'Launch' }));
    expect(launch.queryByText('Pinned plan')).toBeNull();
  });

  it('puts a folder\u2019s conversations in a list inside a region named for the folder', () => {
    renderList();
    const launch = screen.getByRole('region', { name: 'Launch' });
    expect(within(launch).getAllByRole('listitem')).toHaveLength(2);
    expect(row('a1')).not.toBeNull();
    expect(launch.contains(row('a1'))).toBe(true);
  });

  it('keeps folder headers out of the level-3 headings and out of the session rows', () => {
    renderList();
    const headings = within(nav())
      .getAllByRole('heading', { level: 3 })
      .map((n) => n.textContent);
    expect(headings).toEqual([
      EN.SESSIONS.GROUP_PINNED,
      EN.SESSIONS.GROUP_TODAY,
      EN.SESSIONS.GROUP_YESTERDAY,
    ]);
    expect(header('f-1').hasAttribute('data-session-row')).toBe(false);
    expect(document.querySelectorAll('[data-session-row]').length).toBe(
      document.querySelectorAll('[data-nav^="s:"]').length
    );
  });

  it('holds all of it in ONE Tab stop, and the stop follows focus', async () => {
    renderList();
    expect(stops().map((n) => n.dataset.nav)).toEqual(['s:pin1']);
    focus(header('f-1'));
    expect(stops().map((n) => n.dataset.nav)).toEqual(['f:f-1']);
    // Tab from the search box lands on the stop, then leaves the list.
    focus(search());
    await userEvent.tab();
    expect(document.activeElement).toBe(header('f-1'));
    await userEvent.tab();
    expect(nav().contains(document.activeElement)).toBe(true);
    expect(document.activeElement).not.toBe(header('f-1'));
    expect(document.activeElement?.hasAttribute('data-nav')).toBe(false);
  });

  it('moves with the arrows through headers and rows, and Home and End', async () => {
    renderList();
    focus(row('pin1')!);
    const seen: (string | undefined)[] = [];
    for (let i = 0; i < 8; i += 1) {
      await userEvent.keyboard('{ArrowDown}');
      seen.push((document.activeElement as HTMLElement).dataset.nav);
    }
    expect(seen).toEqual(['f:f-1', 's:a1', 's:a2', 'f:f-2', 'f:f-3', 'new', 's:g1', 's:g4']);
    await userEvent.keyboard('{ArrowDown}');
    expect((document.activeElement as HTMLElement).dataset.nav).toBe('s:g4');
    await userEvent.keyboard('{ArrowUp}{ArrowUp}');
    expect((document.activeElement as HTMLElement).dataset.nav).toBe('new');
    await userEvent.keyboard('{Home}');
    expect((document.activeElement as HTMLElement).dataset.nav).toBe('s:pin1');
    await userEvent.keyboard('{End}');
    expect((document.activeElement as HTMLElement).dataset.nav).toBe('s:g4');
  });

  it('Down from the search box goes to the stop', async () => {
    renderList();
    focus(search());
    await userEvent.keyboard('{ArrowDown}');
    expect((document.activeElement as HTMLElement).dataset.nav).toBe('s:pin1');
  });

  it('Enter, Space and a click fold; F2 renames; Delete asks', async () => {
    renderList();
    focus(header('f-1'));
    await userEvent.keyboard('{Enter}');
    await userEvent.keyboard(' ');
    expect(h.onToggleFold).toHaveBeenCalledTimes(2);
    expect(h.onToggleFold).toHaveBeenLastCalledWith('f-1');
    await userEvent.click(header('f-2'));
    expect(h.onToggleFold).toHaveBeenLastCalledWith('f-2');
    focus(header('f-1'));
    await userEvent.keyboard('{F2}');
    expect(h.onRenameFolder).toHaveBeenCalledWith('f-1', 'Launch');
    await userEvent.keyboard('{Delete}');
    expect(h.onDeleteFolder).toHaveBeenCalledWith('f-1', 'Launch');
    expect(h.onRename).not.toHaveBeenCalled();
    expect(h.onDelete).not.toHaveBeenCalled();
  });

  it('says open or folded with aria-expanded, and a folded folder lists none of its rows', () => {
    renderList();
    expect(header('f-1')).toHaveAttribute('aria-expanded', 'true');
    expect(header('f-2')).toHaveAttribute('aria-expanded', 'false');
    expect(row('g2')).toBeNull();
    expect(header('f-1').getAttribute('aria-controls')).toBeTruthy();
  });

  it('names a header with its count, and the most urgent status of a folded folder', () => {
    renderList({ statusOf: (id) => (id === 'g2' ? 'needs-input' : 'idle') });
    expect(header('f-1')).toHaveAccessibleName('Launch, folder, 2 conversations');
    expect(header('f-2')).toHaveAccessibleName(/^Cuts, folder, 1 conversation, Needs input/);
    expect(header('f-2').querySelector('[data-folder-dot="needs-input"]')).not.toBeNull();
    expect(header('f-1').querySelector('[data-folder-dot]')).toBeNull();
  });

  it('shows the most urgent dot: needs input over failed over running over unread', () => {
    const statuses: Record<string, SessionStatus> = { a1: 'running', a2: 'failed' };
    renderList({ closed: ['f-1'], statusOf: (id) => statuses[id] ?? 'idle' });
    expect(header('f-1').querySelector('[data-folder-dot]')).toHaveAttribute(
      'data-folder-dot',
      'failed'
    );
    expect(header('f-1')).toHaveAccessibleName(/Failed/);
  });

  it('shows an unread dot on a folded folder with an unread conversation', () => {
    renderList({ closed: ['f-1'], unread: ['a2'] });
    expect(header('f-1').querySelector('[data-folder-dot]')).toHaveAttribute(
      'data-folder-dot',
      'unread'
    );
    expect(header('f-1')).toHaveAccessibleName(/Unread/);
  });

  it('marks a hand-folded folder that holds the open conversation, and lists none of its rows', () => {
    renderList({ activeId: 'g2' });
    expect(header('f-2')).toHaveAttribute('data-has-open', 'true');
    expect(header('f-2')).toHaveAccessibleName(/contains the open conversation/);
    expect(navKeys()).not.toContain('s:g2');
    expect(header('f-1')).not.toHaveAttribute('data-has-open');
  });

  it('shows an empty folder with a muted line that is not a Tab stop', () => {
    renderList({ closed: [] });
    const empty = within(screen.getByRole('region', { name: 'Empty' }));
    expect(empty.getByText(EN.SESSIONS.FOLDER_EMPTY)).toBeInTheDocument();
    expect(stops()).toHaveLength(1);
  });

  it('says all pinned above for a folder whose conversations are all pinned', () => {
    renderList({ folders: [f('f-1', 'Launch', ['pin1'])], closed: [] });
    expect(screen.getByText(EN.SESSIONS.FOLDER_ALL_PINNED)).toBeInTheDocument();
  });

  it('opens a folded folder with a match for the search, and hides folders with none', async () => {
    renderList();
    await userEvent.type(search(), 'delta');
    expect(row('g2')).not.toBeNull();
    expect(header('f-2')).toHaveAttribute('aria-expanded', 'true');
    expect(document.querySelector('[data-nav="f:f-1"]')).toBeNull();
    expect(document.querySelector('[data-nav="f:f-3"]')).toBeNull();
    expect(h.onToggleFold).not.toHaveBeenCalled();
  });

  it('never loses a conversation: filed, folded, pinned or not, each is listed or counted', () => {
    renderList();
    const listed = new Set(
      [...document.querySelectorAll('[data-session-row]')].map((n) =>
        n.getAttribute('data-session-row')
      )
    );
    // g2 is hidden by a fold, g3 behind "Show older": both are counted by their headers.
    expect(listed).toEqual(new Set(['pin1', 'a1', 'a2', 'g1', 'g4']));
    expect(header('f-2')).toHaveAccessibleName(/1 conversation/);
    expect(screen.getByRole('button', { name: 'Show 1 older sessions' })).toBeInTheDocument();
  });
});

describe('bad saved data', () => {
  it('shows no folders, files nothing, and offers Start over inside the arrow-key list', async () => {
    renderList({ unreadable: true, folders: [] });
    expect(screen.getByText(EN.SESSIONS.FOLDERS_UNREADABLE)).toBeInTheDocument();
    expect(navKeys().some((k) => k?.startsWith('f:'))).toBe(false);
    // Filed conversations show in their day groups as if none were filed.
    expect(row('a1')).not.toBeNull();
    expect(stops()).toHaveLength(1);
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.START_OVER }));
    expect(h.onStartOver).toHaveBeenCalledTimes(1);
  });
});

describe('the rail', () => {
  it('shows a folder as one tile with its conversations as tiles under it, and a line round them', () => {
    renderList({ variant: 'rail', closed: ['f-2'] });
    expect(navKeys()).toEqual([
      's:pin1',
      'f:f-1',
      's:a1',
      's:a2',
      'f:f-2',
      'f:f-3',
      's:g1',
      's:g4',
      's:g3',
    ]);
    expect(header('f-1')).toHaveAccessibleName('Launch, folder, 2 conversations');
    expect(header('f-1')).toHaveAttribute('data-folder-tile', 'f-1');
    expect(header('f-1')).toHaveAttribute('aria-expanded', 'true');
    // The open folder's tiles sit together in one group with a line round it.
    const group = row('a1')!.closest('[data-folder-group]');
    expect(group).not.toBeNull();
    expect(group!.contains(row('a2'))).toBe(true);
    expect(group!.contains(row('g1'))).toBe(false);
  });

  it('folds with a click, and a folded tile carries the most urgent dot in its name', async () => {
    renderList({
      variant: 'rail',
      closed: ['f-2'],
      statusOf: (id) => (id === 'g2' ? 'failed' : 'idle'),
    });
    await userEvent.click(header('f-1'));
    expect(h.onToggleFold).toHaveBeenCalledWith('f-1');
    expect(row('g2')).toBeNull();
    expect(header('f-2')).toHaveAccessibleName(/^Cuts, folder, 1 conversation, Failed/);
    expect(header('f-2').querySelector('[data-folder-dot="failed"]')).not.toBeNull();
  });

  it('has the folder name and count as its tooltip, one Tab stop, no New folder row and no drag text', async () => {
    renderList({ variant: 'rail' });
    await userEvent.hover(header('f-1'));
    expect(await screen.findByRole('tooltip')).toHaveTextContent('Launch (2)');
    expect(stops()).toHaveLength(1);
    expect(document.querySelector('[data-nav="new"]')).toBeNull();
    expect(document.querySelector('[aria-roledescription], [draggable="true"]')).toBeNull();
  });

  it('moves with the arrows through folder tiles and conversation tiles', async () => {
    renderList({ variant: 'rail' });
    focus(row('pin1')!);
    await userEvent.keyboard('{ArrowDown}{ArrowDown}');
    expect((document.activeElement as HTMLElement).dataset.nav).toBe('s:a1');
    await userEvent.keyboard('{ArrowUp}{ArrowUp}{ArrowUp}');
    expect((document.activeElement as HTMLElement).dataset.nav).toBe('s:pin1');
  });
});

describe('without folders', () => {
  it('lists the day groups as before and adds no Tab stop', () => {
    renderList({ folders: [], closed: [], pins: [] });
    expect(navKeys()).toEqual(['new', 's:pin1', 's:a1', 's:g1', 's:a2', 's:g4', 's:g2']);
    expect(stops().map((n) => n.dataset.nav)).toEqual(['s:pin1']);
    expect(stops()).toHaveLength(1);
  });
});

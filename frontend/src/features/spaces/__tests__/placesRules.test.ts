/**
 * The place rules, with no screen: what a saved address keeps, how it is cut to fit, how a stored
 * row is read back (untrusted), and how places and chats become one list.
 */
import { describe, expect, it } from 'vitest';
import {
  PLACE_DROPPED_KEYS,
  PLACE_ITEM_MAX_BYTES,
  PLACE_MAX_AGE_MS,
  PLACE_TITLE_MAX,
  buildStoredPlace,
  keptSearch,
  pageLabelKey,
  placeHref,
  placeKey,
  placeSpaceOf,
  readPlace,
} from '../places';
import { LAUNCHER_ROWS, launcherRows, mergeSessions } from '../sessions';

const NOW = 1_800_000_000_000;
const good = (over: Record<string, unknown> = {}) => ({
  path: '/s/library/search',
  search: '?q=harbor',
  title: 'Library · Search',
  at: NOW - 1000,
  ...over,
});

describe('rule 1: which Space a path is the place of', () => {
  it.each([
    ['/s/library/search', 'library'],
    ['/s/agents/abc', 'agents'],
    ['/S/agents/abc', 'agents'],
    ['/search', 'console'],
    ['/', 'console'],
    ['/assets/a1', 'console'],
  ])('%s is the place of %s', (path, id) => {
    expect(placeSpaceOf(path)).toBe(id);
  });

  it.each([
    '/spaces',
    '/me',
    '/help/setup',
    '/chat/abc',
    '/oauth/callback',
    '/s',
    '/s/',
    '/s/console/x',
    '/s/Agents/x',
    '/s/a/x',
  ])('%s is never saved', (path) => {
    expect(placeSpaceOf(path)).toBeNull();
  });
});

describe('rule 3: what is left out of a saved address', () => {
  it('names exactly the ten keys, in one constant', () => {
    expect([...PLACE_DROPPED_KEYS].sort()).toEqual(
      [
        'access_token',
        'activity',
        'addNode',
        'code',
        'download',
        'id_token',
        'refresh_token',
        'state',
        'storageUri',
        'token',
      ].sort()
    );
  });

  // Names written out, not read from the constant, so the list cannot shrink unseen.
  describe.each(['access_token', 'id_token', 'refresh_token'])('the token key %s', (key) => {
    it('is not written, alone or in the middle of a query', () => {
      expect(keptSearch(`?${key}=s`)).toBe('');
      expect(keptSearch(`?q=a&${key}=s&page=2`)).toBe('?q=a&page=2');
      expect(
        buildStoredPlace({
          pathname: '/s/library/search',
          search: `?q=a&${key}=s&page=2`,
          title: 'T',
          at: NOW,
        })!.search
      ).toBe('?q=a&page=2');
    });

    it('is not read back, alone or in the middle of a query', () => {
      expect(readPlace(placeKey('library'), good({ search: `?${key}=s` }))!.search).toBe('');
      expect(readPlace(placeKey('library'), good({ search: `?q=a&${key}=s&page=2` }))!.search).toBe(
        '?q=a&page=2'
      );
    });

    it('is not kept when its name is written with escapes', () => {
      const escaped = key.replace('_', '%5F');
      expect(keptSearch(`?${escaped}=s&q=a`)).toBe('?q=a');
    });
  });

  it.each(PLACE_DROPPED_KEYS)('removes %s and keeps the other keys', (key) => {
    expect(keptSearch(`?q=a&${key}=x&page=2`)).toBe('?q=a&page=2');
    expect(keptSearch(`?${key}=x`)).toBe('');
  });

  it('removes a key written with percent escapes', () => {
    expect(keptSearch('?%74oken=x&q=a')).toBe('?q=a');
  });

  it('keeps the pairs as written, so the address that reopens is the one the user had', () => {
    expect(keptSearch('?q=a%20b&sort=-date')).toBe('?q=a%20b&sort=-date');
  });

  it('keeps a key that only starts like a dropped one', () => {
    expect(keptSearch('?tokens=1&codex=2')).toBe('?tokens=1&codex=2');
  });
});

describe('rule 4: size', () => {
  it('cuts the title at 200 characters and puts it on one line', () => {
    const built = buildStoredPlace({
      pathname: '/s/library/search',
      search: '',
      title: `a\n${'x'.repeat(500)}`,
      at: NOW,
    })!;
    expect(built.title.length).toBe(PLACE_TITLE_MAX);
    expect(built.title).not.toMatch(/[\n\r]/);
  });

  it('keeps the path and drops the query when the item would pass 16 KB', () => {
    const built = buildStoredPlace({
      pathname: '/s/library/search',
      search: `?q=${'z'.repeat(PLACE_ITEM_MAX_BYTES + 10)}`,
      title: 'T',
      at: NOW,
    })!;
    expect(built.path).toBe('/s/library/search');
    expect(built.search).toBe('');
    expect(new TextEncoder().encode(JSON.stringify(built)).length).toBeLessThanOrEqual(
      PLACE_ITEM_MAX_BYTES
    );
  });

  it('keeps a query that fits', () => {
    expect(
      buildStoredPlace({ pathname: '/s/library/search', search: '?q=a', title: 'T', at: NOW })!
        .search
    ).toBe('?q=a');
  });

  it('writes nothing when even the path does not fit', () => {
    expect(
      buildStoredPlace({
        pathname: `/s/library/${'p'.repeat(PLACE_ITEM_MAX_BYTES)}`,
        search: '',
        title: 'T',
        at: NOW,
      })
    ).toBeNull();
  });
});

describe('rule 7: a stored row is not trusted', () => {
  it('reads a good row', () => {
    expect(readPlace(placeKey('library'), good())).toEqual({
      spaceId: 'library',
      path: '/s/library/search',
      search: '?q=harbor',
      title: 'Library · Search',
      at: NOW - 1000,
    });
  });

  it('reads Console rows at root addresses', () => {
    expect(readPlace(placeKey('console'), good({ path: '/assets/a1', search: '' }))?.spaceId).toBe(
      'console'
    );
    expect(readPlace(placeKey('console'), good({ path: '/s/console/x' }))).toBeNull();
  });

  it.each([
    ['a path of another Space', good({ path: '/s/agents/abc' })],
    ['a Console path under a Space key', good({ path: '/search' })],
    ['a protocol-relative path', good({ path: '//evil.example/s/library' })],
    ['an absolute address', good({ path: 'https://evil.example/s/library/x' })],
    ['a javascript address', good({ path: 'javascript:alert(1)' })],
    ['a backslash path', good({ path: '/s/library\\..\\x' })],
    ['a path with a query inside it', good({ path: '/s/library/x?y=1' })],
    ['a path with a hash', good({ path: '/s/library/x#y' })],
    ['a query without the question mark', good({ search: 'q=a' })],
    ['a query with a hash', good({ search: '?q=a#b' })],
    ['a missing path', { search: '', title: 't', at: NOW }],
    ['a path that is a number', good({ path: 7 })],
    ['a title that is an object', good({ title: { a: 1 } })],
    ['a time that is text', good({ at: '2026-01-01' })],
    ['a time that is not finite', good({ at: Number.POSITIVE_INFINITY })],
    ['a time of zero', good({ at: 0 })],
    ['a value that is an array', [good()]],
    ['a value that is null', null],
    ['a value that is a string', 'x'],
  ])('skips %s without throwing', (_name, value) => {
    expect(() => readPlace(placeKey('library'), value)).not.toThrow();
    expect(readPlace(placeKey('library'), value)).toBeNull();
  });

  it.each([
    'where:',
    'where:x',
    'where:shell',
    'where:A B',
    'tabs:s1',
    'last-space',
    'where:' + 'a'.repeat(40),
  ])('skips the key %j', (key) => {
    expect(readPlace(key, good())).toBeNull();
  });

  it.each([
    ['/s/agents/../library/'],
    ['/s/agents/%2e%2e/library/'],
    ['/s/agents/%2E%2E/library/'],
    ['/s/agents/./x'],
    ['/s/agents/%zz'],
    [' /s/agents/x'],
  ])('skips the path %s, which the browser would open elsewhere', (path) => {
    expect(readPlace(placeKey('agents'), good({ path, search: '' }))).toBeNull();
  });

  it.each([['/assets/../s/agents/x'], ['//evil.example'], ['javascript:alert(1)'], [' /assets']])(
    'skips the Console path %s',
    (path) => {
      expect(readPlace(placeKey('console'), good({ path, search: '' }))).toBeNull();
    }
  );

  it('removes control characters from a stored title', () => {
    expect(readPlace(placeKey('library'), good({ title: 'a\u0000b\u202ec\nd' }))!.title).toBe(
      'a b c d'
    );
  });

  it('skips a query longer than 16 KB', () => {
    expect(
      readPlace(placeKey('library'), good({ search: `?q=${'z'.repeat(PLACE_ITEM_MAX_BYTES)}` }))
    ).toBeNull();
  });

  it('opens a place whose search holds data: (the redirect check reads the path only)', () => {
    const place = readPlace(placeKey('library'), good({ search: '?q=data:text/html,x' }))!;
    expect(place).not.toBeNull();
    expect(placeHref(place)).toBe('/s/library/search?q=data:text/html,x');
  });

  it('removes a dropped key that a forged row carries', () => {
    expect(readPlace(placeKey('library'), good({ search: '?token=s&q=a' }))!.search).toBe('?q=a');
  });

  it('keeps markup as text and cuts the title', () => {
    const place = readPlace(
      placeKey('library'),
      good({ title: `<img src=x onerror=alert(1)>${'y'.repeat(400)}` })
    )!;
    expect(place.title.startsWith('<img src=x onerror=alert(1)>')).toBe(true);
    expect(place.title.length).toBe(PLACE_TITLE_MAX);
  });

  it('copies only the four known fields', () => {
    const place = readPlace(placeKey('library'), good({ extra: 'x', __proto__: { a: 1 } }))!;
    expect(Object.keys(place).sort()).toEqual(['at', 'path', 'search', 'spaceId', 'title']);
  });
});

describe('rule 14: the page label', () => {
  it.each([
    ['console', '/assets/a1', 'SPACES.PAGE_ASSETS'],
    ['console', '/SEARCH', 'SPACES.PAGE_SEARCH'],
    ['library', '/s/library/search', 'SPACES.PAGE_SEARCH'],
    ['library', '/s/library/', null],
    ['console', '/', null],
    ['console', '/constructor', null],
    ['agents', '/s/agents/abc', null],
  ])('%s %s has the label %s', (space, path, key) => {
    expect(pageLabelKey(space, path)).toBe(key);
  });
});

const chat = (id: string, at: number) => ({ id, title: id, updatedAt: at });
const stored = (id: string, over: Record<string, unknown> = {}) => ({
  key: placeKey(id),
  value: good({ path: id === 'console' ? '/search' : `/s/${id}/search`, ...over }),
});
const ALL = ['agents', 'library', 'console'];

describe('the one list', () => {
  it('merges places and chats, newest first', () => {
    const rows = mergeSessions({
      stored: [stored('library', { at: NOW - 2000 }), stored('console', { at: NOW - 500 })],
      chats: [chat('c1', NOW - 1000), chat('c2', NOW - 3000)],
      openable: ALL,
      now: NOW,
    });
    expect(rows.map((r) => r.key)).toEqual([
      'place:console',
      'chat:c1',
      'place:library',
      'chat:c2',
    ]);
  });

  it('rule 10: a place at a listed chat address is shown once, as the chat', () => {
    const rows = mergeSessions({
      stored: [stored('agents', { path: '/s/agents/c1', search: '' })],
      chats: [chat('c1', NOW - 1000)],
      openable: ALL,
      now: NOW,
    });
    expect(rows.map((r) => r.key)).toEqual(['chat:c1']);
  });

  it('rule 10: a trailing slash on the place does not make it a second row', () => {
    const rows = mergeSessions({
      stored: [stored('agents', { path: '/s/agents/c1/', search: '' })],
      chats: [chat('c1', NOW - 1000)],
      openable: ALL,
      now: NOW,
    });
    expect(rows).toHaveLength(1);
  });

  it.each([
    ['/S/agents/c1', 'c1'],
    ['/s/AGENTS/c1', 'c1'],
    ['/s/agents/a%2Fb', 'a/b'],
    ['/s/agents/a%20b', 'a b'],
  ])('rule 10: the place %s is the listed chat %s, however it is spelled', (path, id) => {
    const rows = mergeSessions({
      stored: [{ key: placeKey('agents'), value: good({ path, search: '' }) }],
      chats: [chat(id, NOW - 1000)],
      openable: ALL,
      now: NOW,
    });
    expect(rows.map((r) => r.key)).toEqual([`chat:${id}`]);
  });

  it('rule 10: a chat id that differs in case is another chat', () => {
    const rows = mergeSessions({
      stored: [stored('agents', { path: '/s/agents/C1', search: '' })],
      chats: [chat('c1', NOW - 1000)],
      openable: ALL,
      now: NOW,
    });
    expect(rows).toHaveLength(2);
  });

  it('rule 10: an Agents place equal to no listed chat stays', () => {
    const rows = mergeSessions({
      stored: [stored('agents', { path: '/s/agents/gone', search: '' })],
      chats: [chat('c1', NOW - 1000)],
      openable: ALL,
      now: NOW,
    });
    expect(rows.map((r) => r.key).sort()).toEqual(['chat:c1', 'place:agents']);
  });

  it('rule 9: hides a place of a Space the user cannot open, and lists no chat without Agents', () => {
    const rows = mergeSessions({
      stored: [stored('library'), stored('console')],
      chats: [chat('c1', NOW - 1000)],
      openable: ['console'],
      now: NOW,
    });
    expect(rows.map((r) => r.key)).toEqual(['place:console']);
  });

  it('rule 9: hides a place older than 90 days, by its own time, and keeps one at the edge', () => {
    const rows = mergeSessions({
      stored: [
        stored('library', { at: NOW - PLACE_MAX_AGE_MS - 1 }),
        stored('console', { at: NOW - PLACE_MAX_AGE_MS }),
      ],
      chats: [],
      openable: ALL,
      now: NOW,
    });
    expect(rows.map((r) => r.key)).toEqual(['place:console']);
  });

  it('rule 9: a time in the future still shows', () => {
    const rows = mergeSessions({
      stored: [stored('library', { at: NOW + 60_000 })],
      chats: [],
      openable: ALL,
      now: NOW,
    });
    expect(rows).toHaveLength(1);
  });

  it('rule 7: a wrong-shape row and a row of another Space are skipped, the rest stay', () => {
    const rows = mergeSessions({
      stored: [
        { key: placeKey('library'), value: 'junk' },
        { key: placeKey('console'), value: good({ path: '/s/library/search' }) },
        stored('agents', { path: '/s/agents/', search: '' }),
      ],
      chats: [],
      openable: ALL,
      now: NOW,
    });
    expect(rows.map((r) => r.key)).toEqual(['place:agents']);
  });

  it('is empty, not an error, when nothing is stored or the read has not answered', () => {
    expect(mergeSessions({ stored: undefined, chats: [], openable: ALL, now: NOW })).toEqual([]);
  });
});

describe('rule 11: the launcher rows', () => {
  const many = (n: number) =>
    Array.from({ length: n }, (_, i) => chat(`c${i}`, NOW - i * 1000 - 1));

  it('takes the newest four', () => {
    const rows = mergeSessions({ stored: [], chats: many(9), openable: ALL, now: NOW });
    expect(launcherRows(rows).map((r) => r.key)).toEqual([
      'chat:c0',
      'chat:c1',
      'chat:c2',
      'chat:c3',
    ]);
    expect(LAUNCHER_ROWS).toBe(4);
  });

  it('puts the newest place outside Agents in the fourth row when chats would fill the list', () => {
    const rows = mergeSessions({
      stored: [stored('library', { at: NOW - 100_000 }), stored('console', { at: NOW - 200_000 })],
      chats: many(9),
      openable: ALL,
      now: NOW,
    });
    expect(launcherRows(rows).map((r) => r.key)).toEqual([
      'chat:c0',
      'chat:c1',
      'chat:c2',
      'place:library',
    ]);
  });

  it('changes nothing when such a place is already in the top four', () => {
    const rows = mergeSessions({
      stored: [stored('library', { at: NOW })],
      chats: many(9),
      openable: ALL,
      now: NOW,
    });
    expect(launcherRows(rows).map((r) => r.key)).toEqual([
      'place:library',
      'chat:c0',
      'chat:c1',
      'chat:c2',
    ]);
  });

  it('does not count an Agents place as a place outside Agents', () => {
    const rows = mergeSessions({
      stored: [stored('agents', { path: '/s/agents/zzz', search: '', at: NOW - 900_000 })],
      chats: many(9),
      openable: ALL,
      now: NOW,
    });
    expect(launcherRows(rows).map((r) => r.key)).toEqual([
      'chat:c0',
      'chat:c1',
      'chat:c2',
      'chat:c3',
    ]);
  });
});

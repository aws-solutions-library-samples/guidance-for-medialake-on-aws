/**
 * The checks the tab rules apply to text from the model and from a stored item (fix pass of the
 * ticket 05 retest: F2, F4, F5, F11, and the rule breaks the first test set missed).
 */
import { describe, expect, it } from 'vitest';
import {
  EMPTY_PREFS,
  MAX_CLOSED,
  MAX_EXTRA,
  MAX_EXTRA_BYTES,
  MAX_ID,
  MAX_ORDER,
  MAX_REFINED,
  buildTabs,
  canStoreRequest,
  closeTab,
  compactTabPrefs,
  isAssetId,
  openRequest,
  readTabPrefs,
  requestOfCall,
  selectTab,
  storedTabPrefs,
  titleOf,
  viewOf,
  type HistoryMessage,
  type TabPrefs,
} from '@/spaces/agents/src/tabRules';

const BAD_IDS = [
  '..',
  '../../users',
  '../me/spaces',
  'a/b',
  'a?b#c',
  'a?b=1#c',
  '%2e%2e',
  'a%2Fb',
  '..%2F..%2Fusers',
  '',
  ' a',
  '.a',
  'a b',
  'é',
  'x'.repeat(129),
];

describe('isAssetId: the backend shape (collections/domain/cover.py _ASSET_ID)', () => {
  it.each(BAD_IDS)('refuses %j', (id) => {
    expect(isAssetId(id)).toBe(false);
  });

  it.each(['A1', 'asset-9', 'a.b', 'asset:6f1e2d', 'x'.repeat(128)])('accepts %j', (id) => {
    expect(isAssetId(id)).toBe(true);
  });

  it('refuses a non-string', () => {
    for (const v of [undefined, null, 5, {}, ['a']]) expect(isAssetId(v)).toBe(false);
  });
});

describe('a tab request built from a tool call', () => {
  it.each(BAD_IDS)('get_asset with asset_id %j makes no tab', (id) => {
    expect(requestOfCall({ id: 'c', name: 'get_asset', args: { asset_id: id } })).toBeNull();
    expect(
      buildTabs([
        {
          id: 'm',
          role: 'assistant',
          calls: [{ id: 'c', name: 'get_asset', args: { asset_id: id } }],
        },
      ]).tabs
    ).toEqual([]);
  });

  it('a good id makes a tab whose request holds only the id (R21)', () => {
    expect(requestOfCall({ id: 'c', name: 'get_asset', args: { asset_id: 'a1', x: 1 } })).toEqual({
      tool: 'get_asset',
      args: { asset_id: 'a1' },
    });
  });
});

describe('the stored item as read back', () => {
  const wrap = (extra: unknown[]) =>
    readTabPrefs({ closed: [], order: [], active: null, extra, refined: {} });

  it.each(BAD_IDS)('drops a stored asset tab whose asset id is %j', (id) => {
    expect(wrap([{ id: 'x1', asset: id }]).extra).toEqual([]);
    expect(
      wrap([{ id: 'x1', request: { tool: 'get_asset', args: { asset_id: id } } }]).extra
    ).toEqual([]);
  });

  it('reads a compact asset tab and a compact search tab, and the older long form', () => {
    expect(
      wrap([
        { id: 'x1', asset: 'A1' },
        { id: 'x2', q: 'harbour' },
      ]).extra
    ).toEqual([
      { id: 'x1', request: { tool: 'get_asset', args: { asset_id: 'A1' } } },
      { id: 'x2', request: { tool: 'search_assets', args: { q: 'harbour' } } },
    ]);
    expect(
      wrap([{ id: 'x1', request: { tool: 'get_asset', args: { asset_id: 'A1' } } }]).extra
    ).toEqual([{ id: 'x1', request: { tool: 'get_asset', args: { asset_id: 'A1' } } }]);
  });

  it('drops a stored search tab whose text is not well-formed (a lone surrogate)', () => {
    expect(wrap([{ id: 'x1', q: 'a\ud800b' }]).extra).toEqual([]);
    expect(wrap([{ id: 'x1', q: 'a\udc00' }]).extra).toEqual([]);
    expect(wrap([{ id: 'x1', q: '語😀' }]).extra).toHaveLength(1);
  });

  it('drops ids that are not ASCII letters, digits and _.:- (bytes equal characters)', () => {
    const read = readTabPrefs({
      closed: ['ok', 'é', 'a"b', 'a b', ''],
      order: ['x\u0000'],
      active: 'é',
      extra: [{ id: 'é', asset: 'A1' }],
      refined: { 'r"1': 'c1', r2: 'é', r3: 'c1' },
    });
    expect(read).toEqual({
      closed: ['ok'],
      order: [],
      active: null,
      extra: [],
      refined: { r3: 'c1' },
    });
  });
});

describe('the item as written: caps and the size limit', () => {
  /** How the server measures it: compact JSON of the value, UTF-8 (me/api/repository.py). */
  const bytes = (value: unknown) => new TextEncoder().encode(JSON.stringify(value)).length;
  const id = (n: number) => `t${String(n).padStart(MAX_ID - 1, '0')}`;

  it('at least 40 asset tabs opened inside a tab are kept', () => {
    expect(MAX_EXTRA).toBeGreaterThanOrEqual(40);
  });

  it('the largest item the caps allow, in the stored form, fits under 16 KB', () => {
    // Every list at its cap, every id at the longest allowed, every stored tab as large as the
    // per-tab cap lets it be (a search text of 3-byte characters filling the cap).
    const qFor = (tabId: string) => {
      let q = '';
      while (bytes({ id: tabId, q: q + '語' }) <= MAX_EXTRA_BYTES) q += '語';
      while (bytes({ id: tabId, q: q + 'a' }) <= MAX_EXTRA_BYTES) q += 'a';
      return q;
    };
    const extra = Array.from({ length: MAX_EXTRA + 5 }, (_, i) => ({
      id: id(1000 + i),
      request: { tool: 'search_assets' as const, args: { q: qFor(id(1000 + i)) } },
    }));
    const prefs: TabPrefs = {
      closed: Array.from({ length: MAX_CLOSED + 5 }, (_, i) => id(i)),
      order: Array.from({ length: MAX_ORDER + 5 }, (_, i) => id(100 + i)),
      active: id(7),
      extra,
      refined: Object.fromEntries(
        Array.from({ length: MAX_REFINED + 5 }, (_, i) => [id(3000 + i), id(4000 + i)])
      ),
    };
    const stored = storedTabPrefs(compactTabPrefs(prefs));
    expect(stored.extra).toHaveLength(MAX_EXTRA);
    expect(stored.closed).toHaveLength(MAX_CLOSED);
    expect(stored.order).toHaveLength(MAX_ORDER);
    expect(Object.keys(stored.refined)).toHaveLength(MAX_REFINED);
    expect(bytes(stored.extra[0])).toBe(MAX_EXTRA_BYTES);
    expect(bytes(stored)).toBeLessThanOrEqual(16 * 1024);
  });

  it('40 asset tabs opened inside a tab survive the stored round trip (a reload)', () => {
    const history: HistoryMessage[] = [
      {
        id: 'm',
        role: 'assistant',
        calls: [{ id: 'c1', name: 'search_assets', args: { q: 'x' } }],
      },
    ];
    let prefs = EMPTY_PREFS;
    for (let i = 0; i < 40; i++) {
      prefs = openRequest(
        prefs,
        viewOf(history, prefs),
        { tool: 'get_asset', args: { asset_id: `asset-${i}` } },
        'c1',
        `tab-mabc1234-${i}`
      );
      prefs = compactTabPrefs(prefs);
    }
    const reloaded = readTabPrefs(JSON.parse(JSON.stringify(storedTabPrefs(prefs))));
    const view = viewOf(history, reloaded);
    expect(view.all).toHaveLength(41);
    expect(view.all[1].request).toEqual({ tool: 'get_asset', args: { asset_id: 'asset-0' } });
  });

  it('a stored tab larger than the per-tab cap is not stored, and canStoreRequest says so', () => {
    const long = { tool: 'search_assets' as const, args: { q: 'q'.repeat(2000) } };
    expect(canStoreRequest(long)).toBe(false);
    expect(canStoreRequest({ tool: 'search_assets', args: { q: 'harbour' } })).toBe(true);
    expect(canStoreRequest({ tool: 'get_asset', args: { asset_id: '../x' } })).toBe(false);
    expect(canStoreRequest({ tool: 'search_assets', args: { q: 'a\ud800' } })).toBe(false);
    const prefs = compactTabPrefs({ ...EMPTY_PREFS, extra: [{ id: 'x1', request: long }] });
    expect(prefs.extra).toEqual([]);
  });

  it('empty ids are not stored (R09)', () => {
    expect(compactTabPrefs({ ...EMPTY_PREFS, closed: [''], order: [''], active: '' })).toEqual(
      EMPTY_PREFS
    );
  });

  it('the cap keeps the newest closed ids (R10)', () => {
    const closed = Array.from({ length: MAX_CLOSED + 5 }, (_, i) => `t${i}`);
    const written = compactTabPrefs({ ...EMPTY_PREFS, closed });
    expect(written.closed[0]).toBe('t5');
    expect(written.closed[written.closed.length - 1]).toBe(`t${MAX_CLOSED + 4}`);
  });
});

describe('rule cases the first tests missed', () => {
  const s = (id: string, q: string) => ({ id, name: 'search_assets', args: { q } });
  const history: HistoryMessage[] = [
    { id: 'u1', role: 'user', calls: [] },
    { id: 'm1', role: 'assistant', calls: [s('a', 'a'), s('b', 'b'), s('c', 'c')] },
  ];

  it('closing the active tab moves the active tab to its right neighbour (R03)', () => {
    const prefs = selectTab(EMPTY_PREFS, viewOf(history), 'a');
    const closed = closeTab(prefs, viewOf(history, prefs), 'a');
    expect(closed.active).toBe('b');
    expect(viewOf(history, closed).active?.id).toBe('b');
  });

  it('a tab opened inside a tab is the active one in the item (R18)', () => {
    const prefs = openRequest(
      EMPTY_PREFS,
      viewOf(history),
      { tool: 'get_asset', args: { asset_id: 'A' } },
      'a',
      'x1'
    );
    expect(prefs.active).toBe('x1');
  });

  it('a later get_asset for an asset in a stored tab focuses that tab (R19)', () => {
    const prefs: TabPrefs = {
      ...EMPTY_PREFS,
      extra: [{ id: 'x1', request: { tool: 'get_asset', args: { asset_id: 'asset-9' } } }],
    };
    const later: HistoryMessage[] = [
      ...history,
      { id: 'u2', role: 'user', calls: [] },
      {
        id: 'm2',
        role: 'assistant',
        calls: [{ id: 'g', name: 'get_asset', args: { asset_id: 'asset-9' } }],
      },
    ];
    const view = viewOf(later, prefs);
    expect(view.all.filter((t) => t.kind === 'asset').map((t) => t.id)).toEqual(['x1']);
    expect(view.byMessage.m2).toEqual(['x1']);
  });

  it('a search title is trimmed (R25)', () => {
    expect(titleOf({ tool: 'search_assets', args: { q: '  x  ' } })).toBe('x');
  });

  it('a hand-made refined:false answer carrying a tab_id binds nothing (R24)', () => {
    const view = viewOf([
      ...history,
      { id: 'u2', role: 'user', calls: [] },
      {
        id: 'm2',
        role: 'assistant',
        calls: [
          { id: 'r', name: 'results_refine', args: {}, result: { refined: false, tab_id: 'a' } },
          s('d', 'd'),
        ],
      },
    ]);
    expect(view.all.map((t) => t.id)).toEqual(['a', 'b', 'c', 'd']);
  });
});

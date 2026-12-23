/**
 * The tab rules of the Agents Space (extensions/spaces/agents/1.0.0/src/tabRules.ts), one test
 * per case of the click-through prototype plus the page tool's contract.
 */
import { describe, expect, it } from 'vitest';
import {
  EMPTY_PREFS,
  MAX_EXTRA,
  MAX_OPEN,
  MAX_REFINED,
  MAX_EXTRA_BYTES,
  MAX_ID,
  closeTab,
  compactTabPrefs,
  openRequest,
  pruneTabPrefs,
  readTabPrefs,
  recordRefine,
  refineAnswer,
  selectTab,
  viewOf,
  type HistoryCall,
  type HistoryMessage,
  type TabPrefs,
} from '@/spaces/agents/src/tabRules';

let seq = 0;
const user = (id = `u${++seq}`): HistoryMessage => ({ id, role: 'user', calls: [] });
const assistant = (calls: HistoryCall[], id = `a${++seq}`): HistoryMessage => ({
  id,
  role: 'assistant',
  calls,
});
const search = (id: string, q: string, extra: Record<string, unknown> = {}): HistoryCall => ({
  id,
  name: 'medialake-api___search_assets',
  args: { q, ...extra },
});
const asset = (id: string, assetId: string): HistoryCall => ({
  id,
  name: 'get_asset',
  args: { asset_id: assetId },
});
const refine = (id: string, answer: unknown): HistoryCall => ({
  id,
  name: 'results_refine',
  args: {},
  result: answer,
});

describe('new tab', () => {
  it('opens a tab per search, keyed by the id of the call that opened it', () => {
    const view = viewOf([
      user(),
      assistant([search('c1', 'festival')]),
      user(),
      assistant([search('c2', 'mayor')]),
    ]);
    expect(view.all.map((t) => t.id)).toEqual(['c1', 'c2']);
    expect(view.all.map((t) => t.title)).toEqual(['festival', 'mayor']);
    expect(view.active?.id).toBe('c2');
  });

  it('opens no tab for a turn with no result', () => {
    expect(viewOf([user(), assistant([])]).all).toEqual([]);
  });

  it('ignores calls to other tools and an asset call without an id', () => {
    const view = viewOf([
      user(),
      assistant([
        { id: 'x', name: 'list_nodes', args: {} },
        { id: 'y', name: 'get_asset', args: {} },
      ]),
    ]);
    expect(view.all).toEqual([]);
  });

  it('a search with no query is a tab with an empty title', () => {
    expect(viewOf([user(), assistant([search('c1', '')])]).all[0].title).toBe('');
  });
});

describe('asset tabs', () => {
  it('focuses the tab an asset already has instead of opening a second one', () => {
    const history = [
      user(),
      assistant([asset('c1', 'A1')], 'm1'),
      user(),
      assistant([search('c2', 'x')]),
      user(),
      assistant([asset('c3', 'A1')], 'm3'),
    ];
    const view = viewOf(history);
    expect(view.all.map((t) => t.id)).toEqual(['c1', 'c2']);
    expect(view.byMessage.m3).toEqual(['c1']);
    expect(view.all[0].messageIds).toEqual(['m1', 'm3']);
  });

  it('two assets get two tabs', () => {
    expect(viewOf([user(), assistant([asset('c1', 'A1'), asset('c2', 'A2')])]).all).toHaveLength(2);
  });
});

describe('refine in place', () => {
  const base = [user(), assistant([search('c1', 'festival')])];

  it('a refined:true call updates the named tab in place and keeps its id', () => {
    const view = viewOf([
      ...base,
      user(),
      assistant(
        [refine('r1', { refined: true, tab_id: 'c1' }), search('c2', 'festival drone')],
        'm2'
      ),
    ]);
    expect(view.all).toHaveLength(1);
    expect(view.all[0].id).toBe('c1');
    expect(view.all[0].title).toBe('festival drone');
    expect(view.all[0].request.args.q).toBe('festival drone');
    expect(view.all[0].revisions).toBe(1);
    expect(view.byMessage.m2).toEqual(['c1']);
  });

  it('reads the stored answer when it is a JSON string', () => {
    const view = viewOf([
      ...base,
      user(),
      assistant([
        refine('r1', JSON.stringify({ refined: true, tab_id: 'c1', tabs: [] })),
        search('c2', 'b'),
      ]),
    ]);
    expect(view.all).toHaveLength(1);
  });

  it('binds across assistant messages of the same turn (the continuation run)', () => {
    const view = viewOf([
      ...base,
      user(),
      assistant([refine('r1', { refined: true, tab_id: 'c1' })]),
      assistant([search('c2', 'b')]),
    ]);
    expect(view.all).toHaveLength(1);
  });

  it('a refined:false answer opens a new tab', () => {
    const view = viewOf([
      ...base,
      user(),
      assistant([refine('r1', { refined: false, reason: 'unknown_tab' }), search('c2', 'b')]),
    ]);
    expect(view.all.map((t) => t.id)).toEqual(['c1', 'c2']);
  });

  it('a refine with no readable answer (not stored, or restored placeholder) opens a new tab', () => {
    for (const result of [
      undefined,
      'Restored from an earlier visit to this chat; not run again.',
      'null',
      42,
    ]) {
      const view = viewOf([...base, user(), assistant([refine('r1', result), search('c2', 'b')])]);
      expect(view.all.map((t) => t.id)).toEqual(['c1', 'c2']);
    }
  });

  it('the binding ends with the turn: a later turn without a refine opens a new tab', () => {
    const view = viewOf([
      ...base,
      user(),
      assistant([refine('r1', { refined: true, tab_id: 'c1' })]),
      user(),
      assistant([search('c2', 'b')]),
    ]);
    expect(view.all.map((t) => t.id)).toEqual(['c1', 'c2']);
  });

  it('only the first result after the refine is bound; the second opens a tab', () => {
    const view = viewOf([
      ...base,
      user(),
      assistant([
        refine('r1', { refined: true, tab_id: 'c1' }),
        search('c2', 'b'),
        search('c3', 'c'),
      ]),
    ]);
    expect(view.all.map((t) => t.id)).toEqual(['c1', 'c3']);
  });

  it('a refine naming a tab id that does not exist in the history opens a new tab', () => {
    const view = viewOf([
      ...base,
      user(),
      assistant([refine('r1', { refined: true, tab_id: 'ghost' }), search('c2', 'b')]),
    ]);
    expect(view.all.map((t) => t.id)).toEqual(['c1', 'c2']);
  });

  it('a refine can name a tab opened from inside a tab', () => {
    const prefs: TabPrefs = {
      ...EMPTY_PREFS,
      extra: [
        { id: 'x1', request: { tool: 'get_asset', args: { asset_id: 'A9' } }, fromTab: 'c1' },
      ],
    };
    const view = viewOf(
      [
        ...base,
        user(),
        assistant([refine('r1', { refined: true, tab_id: 'x1' }), asset('c2', 'A5')]),
      ],
      prefs
    );
    expect(view.all.map((t) => t.id)).toEqual(['c1', 'x1']);
    expect(view.all[1].request.args.asset_id).toBe('A5');
  });

  it('after a reload the history has the call but no answer; the stored binding rebinds it', () => {
    const live = [
      ...base,
      user(),
      assistant([refine('r1', { refined: true, tab_id: 'c1' }), search('c2', 'b')]),
    ];
    const prefs = recordRefine(EMPTY_PREFS, 'r1', 'c1');
    // The restored history: same call ids, the page tool's answer replaced by the placeholder.
    const restored = [
      ...base,
      user(),
      assistant([
        refine('r1', 'Restored from an earlier visit to this chat; not run again.'),
        search('c2', 'b'),
      ]),
    ];
    const reloaded = viewOf(restored, JSON.parse(JSON.stringify(prefs)) as TabPrefs);
    expect(reloaded.all.map((t) => t.id)).toEqual(viewOf(live).all.map((t) => t.id));
    expect(reloaded.all.map((t) => t.id)).toEqual(['c1']);
    expect(reloaded.all[0].title).toBe('b');
  });

  it('without the stored binding the restored refine opens a new tab', () => {
    const restored = [...base, user(), assistant([refine('r1', undefined), search('c2', 'b')])];
    expect(viewOf(restored).all.map((t) => t.id)).toEqual(['c1', 'c2']);
  });

  it('a refined:true answer in the history names a different tab than the map: history wins', () => {
    const history = [
      ...base,
      user(),
      assistant([search('c2', 'other')]),
      user(),
      assistant([refine('r1', { refined: true, tab_id: 'c2' }), search('c3', 'other 2')]),
    ];
    const view = viewOf(history, recordRefine(EMPTY_PREFS, 'r1', 'c1'));
    expect(view.all.map((t) => [t.id, t.title])).toEqual([
      ['c1', 'festival'],
      ['c2', 'other 2'],
    ]);
  });

  it('an answer in the history wins over the stored binding', () => {
    const history = [
      ...base,
      user(),
      assistant([refine('r1', { refined: false, reason: 'unknown_tab' }), search('c2', 'b')]),
    ];
    expect(viewOf(history, recordRefine(EMPTY_PREFS, 'r1', 'c1')).all).toHaveLength(2);
  });

  it('recordRefine keeps the newest MAX_REFINED bindings and makes the tab active', () => {
    let prefs = EMPTY_PREFS;
    for (let i = 0; i < MAX_REFINED + 2; i++) prefs = recordRefine(prefs, `r${i}`, 'c1');
    expect(Object.keys(prefs.refined)).toHaveLength(MAX_REFINED);
    expect(prefs.refined.r0).toBeUndefined();
    expect(prefs.active).toBe('c1');
  });
});

describe('refine answer', () => {
  const view = viewOf([user(), assistant([search('c1', 'a'), asset('c2', 'A1')])]);

  it('answers refined:true with the open tabs for an open tab', () => {
    expect(refineAnswer(view, { tab_id: 'c1' })).toEqual({
      refined: true,
      tab_id: 'c1',
      tabs: [
        { tab_id: 'c1', kind: 'search', title: 'a' },
        { tab_id: 'c2', kind: 'asset', title: 'A1' },
      ],
    });
  });

  it('answers no_tab_id for no argument, an empty one or a non-string', () => {
    for (const args of [{}, { tab_id: '' }, { tab_id: 5 }, { tab_id: null }]) {
      expect(refineAnswer(view, args)).toMatchObject({ refined: false, reason: 'no_tab_id' });
    }
  });

  it('answers unknown_tab for an id that is not an open tab', () => {
    expect(refineAnswer(view, { tab_id: 'nope' })).toMatchObject({
      refined: false,
      reason: 'unknown_tab',
    });
  });

  it('a closed tab is not open: unknown_tab, and it is left out of the list', () => {
    const prefs: TabPrefs = { ...EMPTY_PREFS, closed: ['c1'] };
    const v = viewOf([user(), assistant([search('c1', 'a'), asset('c2', 'A1')])], prefs);
    const answer = refineAnswer(v, { tab_id: 'c1' });
    expect(answer).toMatchObject({ refined: false, reason: 'unknown_tab' });
    expect(answer.tabs.map((t) => t.tab_id)).toEqual(['c2']);
  });
});

describe('close, reopen, order and the active tab', () => {
  const history = [
    user(),
    assistant([search('c1', 'a')], 'm1'),
    user(),
    assistant([search('c2', 'b')], 'm2'),
    user(),
    assistant([search('c3', 'c')], 'm3'),
  ];

  it('closing the active tab moves to its right neighbour, else the left', () => {
    let prefs = selectTab(EMPTY_PREFS, viewOf(history), 'c2');
    prefs = closeTab(prefs, viewOf(history, prefs), 'c2');
    expect(viewOf(history, prefs).active?.id).toBe('c3');
    prefs = closeTab(prefs, viewOf(history, prefs), 'c3');
    expect(viewOf(history, prefs).active?.id).toBe('c1');
  });

  it('closing a tab that is not active keeps the active one', () => {
    let prefs = selectTab(EMPTY_PREFS, viewOf(history), 'c1');
    prefs = closeTab(prefs, viewOf(history, prefs), 'c3');
    expect(prefs.active).toBe('c1');
  });

  it('selecting a closed tab (from its message) reopens it', () => {
    let prefs = closeTab(EMPTY_PREFS, viewOf(history, EMPTY_PREFS), 'c3');
    expect(viewOf(history, prefs).closed.map((t) => t.id)).toEqual(['c3']);
    prefs = selectTab(prefs, viewOf(history, prefs), 'c3');
    const view = viewOf(history, prefs);
    expect(view.closed).toEqual([]);
    expect(view.active?.id).toBe('c3');
  });

  it('tabs in the stored order move to the end in that order; the rest keep history order', () => {
    const prefs: TabPrefs = { ...EMPTY_PREFS, order: ['c3', 'c1'] };
    expect(viewOf(history, prefs).all.map((t) => t.id)).toEqual(['c2', 'c3', 'c1']);
  });

  it('with no stored active tab the newest open tab is active; a stored active that is closed is ignored', () => {
    expect(viewOf(history).active?.id).toBe('c3');
    expect(viewOf(history, { ...EMPTY_PREFS, active: 'c3', closed: ['c3'] }).active?.id).toBe('c2');
  });

  it('closing the last tab leaves no active tab', () => {
    const one = [user(), assistant([search('c1', 'a')])];
    const prefs = closeTab(EMPTY_PREFS, viewOf(one), 'c1');
    expect(viewOf(one, prefs).active).toBeNull();
  });

  it('closing an id that is not a tab changes nothing', () => {
    expect(closeTab(EMPTY_PREFS, viewOf(history), 'zzz')).toEqual(EMPTY_PREFS);
  });
});

describe('overflow past twelve', () => {
  const many = (n: number) => {
    const out: HistoryMessage[] = [];
    for (let i = 1; i <= n; i++) out.push(user(), assistant([search(`c${i}`, `t${i}`)]));
    return out;
  };

  it('twelve tabs all show', () => {
    const view = viewOf(many(MAX_OPEN));
    expect(view.visible).toHaveLength(MAX_OPEN);
    expect(view.overflow).toEqual([]);
  });

  it('the oldest go to the overflow menu at thirteen', () => {
    const view = viewOf(many(MAX_OPEN + 1));
    expect(view.overflow.map((t) => t.id)).toEqual(['c1']);
    expect(view.visible).toHaveLength(MAX_OPEN);
    expect(view.visible[0].id).toBe('c2');
  });

  it('picking an overflow tab brings it into the strip and pushes the next oldest out', () => {
    const history = many(MAX_OPEN + 1);
    const prefs = selectTab(EMPTY_PREFS, viewOf(history), 'c1');
    const view = viewOf(history, prefs);
    expect(view.active?.id).toBe('c1');
    expect(view.visible.map((t) => t.id)).toContain('c1');
    expect(view.overflow.map((t) => t.id)).toEqual(['c2']);
  });

  it('closed tabs do not count toward the twelve', () => {
    const history = many(MAX_OPEN + 1);
    const view = viewOf(history, { ...EMPTY_PREFS, closed: ['c1'] });
    expect(view.overflow).toEqual([]);
  });

  it('open tabs of the overflow menu still count as open for the page tool', () => {
    const history = many(MAX_OPEN + 1);
    const answer = refineAnswer(viewOf(history), { tab_id: 'c1' });
    expect(answer.refined).toBe(true);
    expect(answer.tabs).toHaveLength(MAX_OPEN + 1);
  });
});

describe('a tab opened from inside a tab', () => {
  const history = [user(), assistant([search('c1', 'festival')], 'm1')];
  const request = { tool: 'get_asset' as const, args: { asset_id: 'A7' } };

  it('is stored, appears after the history tabs and is active', () => {
    const view = viewOf(history);
    const prefs = openRequest(EMPTY_PREFS, view, request, 'c1', 'x1');
    expect(prefs.extra).toEqual([{ id: 'x1', request, fromTab: 'c1' }]);
    const next = viewOf(history, prefs);
    expect(next.all.map((t) => t.id)).toEqual(['c1', 'x1']);
    expect(next.active?.id).toBe('x1');
    expect(next.all[1].messageIds).toEqual([]);
  });

  it('comes back from the stored item alone (reload)', () => {
    const prefs = openRequest(EMPTY_PREFS, viewOf(history), request, 'c1', 'x1');
    const reloaded = JSON.parse(JSON.stringify(prefs)) as TabPrefs;
    expect(viewOf(history, reloaded).all.map((t) => t.id)).toEqual(['c1', 'x1']);
  });

  it('focuses the tab the asset already has (from the conversation or from inside a tab)', () => {
    const withAsset = [...history, user(), assistant([asset('c2', 'A7')])];
    const prefs = openRequest(EMPTY_PREFS, viewOf(withAsset), request, 'c1', 'x1');
    expect(prefs.extra).toEqual([]);
    expect(prefs.active).toBe('c2');
    const again = openRequest(prefs, viewOf(withAsset, prefs), request, 'c1', 'x2');
    expect(again.extra).toEqual([]);
  });

  it('a second open of the same asset from inside a tab does not add a second extra', () => {
    const first = openRequest(EMPTY_PREFS, viewOf(history), request, 'c1', 'x1');
    const second = openRequest(first, viewOf(history, first), request, 'c1', 'x2');
    expect(second.extra).toHaveLength(1);
  });

  it('a search with the same arguments is focused, a different one opens a tab', () => {
    const same = { tool: 'search_assets' as const, args: { q: 'festival' } };
    expect(openRequest(EMPTY_PREFS, viewOf(history), same, undefined, 'x1').extra).toEqual([]);
    const other = { tool: 'search_assets' as const, args: { q: 'mayor' } };
    expect(openRequest(EMPTY_PREFS, viewOf(history), other, undefined, 'x1').extra).toHaveLength(1);
  });

  it('keeps at most MAX_EXTRA stored tabs, dropping the oldest', () => {
    let prefs = EMPTY_PREFS;
    for (let i = 0; i < MAX_EXTRA + 3; i++) {
      prefs = openRequest(
        prefs,
        viewOf(history, prefs),
        { tool: 'get_asset', args: { asset_id: `A${i}` } },
        undefined,
        `x${i}`
      );
    }
    expect(prefs.extra).toHaveLength(MAX_EXTRA);
    expect(prefs.extra[0].id).toBe('x3');
  });

  it('prune drops stored ids of tabs and calls that are gone', () => {
    const pruned = pruneTabPrefs(
      {
        closed: ['c1', 'gone'],
        order: ['gone', 'c1'],
        active: 'c1',
        extra: [],
        refined: { nocall: 'c1', c1: 'gone' },
      },
      viewOf(history),
      history
    );
    expect(pruned).toEqual({ closed: ['c1'], order: ['c1'], active: 'c1', extra: [], refined: {} });
  });
});

describe('the stored item stays under the 16 KB limit', () => {
  // The largest-item test of the stored form is in agentsTabRulesChecks.test.ts.

  it('drops ids longer than MAX_ID and a tab request larger than MAX_EXTRA_BYTES', () => {
    const long = 'x'.repeat(MAX_ID + 1);
    const written = compactTabPrefs({
      closed: [long, 'c1'],
      order: [long],
      active: long,
      extra: [
        { id: 'x1', request: { tool: 'search_assets', args: { q: 'y'.repeat(MAX_EXTRA_BYTES) } } },
        { id: 'x2', request: { tool: 'get_asset', args: { asset_id: 'A' } } },
        { id: long, request: { tool: 'get_asset', args: { asset_id: 'B' } } },
      ],
      refined: { [long]: 'c1', r1: long, r2: 'c1' },
    });
    expect(written).toEqual({
      closed: ['c1'],
      order: [],
      active: null,
      extra: [{ id: 'x2', request: { tool: 'get_asset', args: { asset_id: 'A' } } }],
      refined: { r2: 'c1' },
    });
  });
});

describe('readTabPrefs (a stored item as read back)', () => {
  it('an old item with no refine map reads as an empty map and the strip still builds', () => {
    const old = readTabPrefs({ closed: ['c1'], order: [], active: null, extra: [] });
    expect(old.refined).toEqual({});
    const history = [
      user(),
      assistant([search('c1', 'a')]),
      user(),
      assistant([search('c2', 'b')]),
    ];
    expect(viewOf(history, old).visible.map((t) => t.id)).toEqual(['c2']);
  });

  it('an absent or malformed item is the empty item', () => {
    for (const v of [undefined, null, 'x', 3, []]) expect(readTabPrefs(v)).toEqual(EMPTY_PREFS);
  });

  it('keeps the good fields and drops the bad ones', () => {
    expect(
      readTabPrefs({
        closed: ['a', 3],
        order: 'nope',
        active: 7,
        extra: [
          { id: 'x1', request: { tool: 'get_asset', args: { asset_id: 'A' } } },
          { id: 'x2', request: { tool: 'delete_pipeline', args: {} } },
          { request: { tool: 'get_asset', args: {} } },
        ],
        refined: { r1: 'c1', r2: 5 },
      })
    ).toEqual({
      closed: ['a'],
      order: [],
      active: null,
      extra: [{ id: 'x1', request: { tool: 'get_asset', args: { asset_id: 'A' } } }],
      refined: { r1: 'c1' },
    });
  });
});

describe('a session with no history', () => {
  it('has no tabs and no active tab', () => {
    const view = viewOf([]);
    expect(view.all).toEqual([]);
    expect(view.active).toBeNull();
  });

  it('shows the stored tabs opened from inside a tab even with no history', () => {
    const prefs: TabPrefs = {
      ...EMPTY_PREFS,
      extra: [{ id: 'x1', request: { tool: 'get_asset', args: { asset_id: 'A1' } } }],
    };
    expect(viewOf([], prefs).all.map((t) => t.id)).toEqual(['x1']);
  });
});

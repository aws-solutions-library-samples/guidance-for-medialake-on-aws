/**
 * The tab rules of the Agents results area. Pure functions, no React and no network.
 *
 * Tabs are rebuilt from the conversation (`buildTabs`) and then shaped by one small stored
 * item per session (`TabPrefs`: closed tabs, order, the active tab and the tabs opened from
 * inside a tab). The rules:
 *
 * - A result-producing call (`search_assets`, `get_asset`) opens a new tab. A tab's id is the
 *   id of the call that first opened it, or the stored id for a tab opened from inside a tab.
 * - A `get_asset` call for an asset that already has a tab focuses that tab.
 * - A `results_refine` call answered `refined: true` binds its `tab_id` to the first
 *   result-producing call after it in the same turn (a turn runs from one user message to
 *   the next). That call updates the tab in place instead of opening one. The tab keeps its id.
 * - Beyond `MAX_OPEN` open tabs the oldest go to the overflow menu.
 */

export const MAX_OPEN = 12;

/** The two tools whose calls produce something to show, by their bare name. */
export const SEARCH_TOOL = 'search_assets';
export const ASSET_TOOL = 'get_asset';
export const REFINE_TOOL = 'results_refine';

export type TabKind = 'search' | 'asset';

/** What re-runs a tab: `search_assets` is `POST /search` with `args`, `get_asset` is `GET /assets/{asset_id}`. */
export interface TabRequest {
  tool: typeof SEARCH_TOOL | typeof ASSET_TOOL;
  args: Record<string, unknown>;
}

export interface ResultsTab {
  id: string;
  kind: TabKind;
  /** The query text, or the asset id until the asset's name is known. Empty for "all assets". */
  title: string;
  request: TabRequest;
  /** Ids of the conversation messages whose calls produced or updated this tab. */
  messageIds: string[];
  /** How many times a refine call replaced the request. */
  revisions: number;
  /** Set for a tab opened from inside a tab (it has no message). */
  fromTab?: string;
}

export interface HistoryCall {
  id: string;
  /** The tool name, with or without the gateway prefix (`medialake-api___get_asset`). */
  name: string;
  args: Record<string, unknown>;
  /** The stored or live answer: a string (stored) or an object (live). */
  result?: unknown;
}

export interface HistoryMessage {
  id: string;
  role: 'user' | 'assistant';
  calls: HistoryCall[];
}

/** A tab opened from inside a tab. It is not in the conversation, so the item stores it. */
export interface ExtraTab {
  id: string;
  request: TabRequest;
  fromTab?: string;
}

/** The stored item of one session. */
export interface TabPrefs {
  closed: string[];
  order: string[];
  active: string | null;
  extra: ExtraTab[];
  /**
   * `results_refine` call id -> the tab it refined, for each call answered `refined: true`.
   * The runtime stores no answer of a browser-run tool in the session history (its recorder
   * writes `tool.result` parts only from the stream, and the adapter does not stream a page
   * tool's answer), so without this a reload could not bind the refine again.
   */
  refined: Record<string, string>;
}

export const EMPTY_PREFS: TabPrefs = {
  closed: [],
  order: [],
  active: null,
  extra: [],
  refined: {},
};

/** Most refine bindings kept per session (see the caps beside `compactTabPrefs`). */
export const MAX_REFINED = 30;

export interface TabsView {
  /** Every tab, in display order, closed ones included. */
  all: ResultsTab[];
  /** The tabs shown in the strip (open, newest `MAX_OPEN`). */
  visible: ResultsTab[];
  /** Open tabs that did not fit; the oldest. */
  overflow: ResultsTab[];
  closed: ResultsTab[];
  active: ResultsTab | null;
  /** Message id -> ids of the tabs its calls produced or updated. */
  byMessage: Record<string, string[]>;
}

export const bareToolName = (name: string): string => {
  const i = name.indexOf('___');
  return i === -1 ? name : name.slice(i + 3);
};

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v);

/**
 * An asset id in the backend's own shape (`_ASSET_ID` in `backend/src/collections/domain/cover.py`,
 * line 40). The id goes into an API path (`GET /assets/{id}`), and it comes from the model or a
 * stored item, so anything else (a `/`, `..` first, `?`, `#`, `%`, a space) makes no tab.
 */
const ASSET_ID = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/;
export const isAssetId = (value: unknown): value is string =>
  typeof value === 'string' && ASSET_ID.test(value);

/** True when the text has no lone surrogate, which the server cannot encode as UTF-8. */
const LONE_SURROGATE = /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/;
export const isWellFormed = (text: string): boolean => !LONE_SURROGATE.test(text);

/**
 * Whether a request may become a tab: an asset request must carry an id of the backend's shape.
 * Every path that builds a tab calls it (history calls, stored and in-memory tabs opened inside
 * a tab, `openRequest`), and the results area checks it again before it renders, so no caller
 * has to remember it.
 */
export const isUsableRequest = (request: TabRequest): boolean =>
  request.tool !== ASSET_TOOL || isAssetId(request.args.asset_id);

const assetIdOf = (request: TabRequest): string | null => {
  const id = request.args.asset_id;
  return request.tool === ASSET_TOOL && isAssetId(id) ? id : null;
};

/** The request a call stands for, or null when the call is not a usable result-producing call. */
export function requestOfCall(call: HistoryCall): TabRequest | null {
  const tool = bareToolName(call.name);
  if (tool === SEARCH_TOOL) return { tool, args: isRecord(call.args) ? call.args : {} };
  if (tool === ASSET_TOOL) {
    const id = isRecord(call.args) ? call.args.asset_id : undefined;
    return isAssetId(id) ? { tool, args: { asset_id: id } } : null;
  }
  return null;
}

export const kindOf = (request: TabRequest): TabKind =>
  request.tool === ASSET_TOOL ? 'asset' : 'search';

export function titleOf(request: TabRequest): string {
  if (request.tool === ASSET_TOOL) return String(request.args.asset_id ?? '');
  const q = request.args.q;
  return typeof q === 'string' ? q.trim() : '';
}

/** The answer of a stored or live `results_refine` call, or null when it is not readable. */
export function refineAnswerOf(result: unknown): { refined: boolean; tabId: string | null } | null {
  let value = result;
  if (typeof value === 'string') {
    try {
      value = JSON.parse(value);
    } catch {
      return null;
    }
  }
  if (!isRecord(value) || typeof value.refined !== 'boolean') return null;
  const tabId = typeof value.tab_id === 'string' && value.tab_id ? value.tab_id : null;
  return { refined: value.refined, tabId };
}

function makeTab(
  id: string,
  request: TabRequest,
  messageId: string | null,
  fromTab?: string
): ResultsTab {
  return {
    id,
    kind: kindOf(request),
    title: titleOf(request),
    request,
    messageIds: messageId ? [messageId] : [],
    revisions: 0,
    ...(fromTab ? { fromTab } : {}),
  };
}

/** Rebuild the tabs from the conversation and the stored tabs opened from inside a tab. */
export function buildTabs(
  history: readonly HistoryMessage[],
  extra: readonly ExtraTab[] = [],
  refined: Readonly<Record<string, string>> = {}
): { tabs: ResultsTab[]; byMessage: Record<string, string[]> } {
  const fromHistory: ResultsTab[] = [];
  const stored = extra
    .filter((x) => isUsableRequest(x.request))
    .map((x) => makeTab(x.id, x.request, null, x.fromTab));
  const byMessage: Record<string, string[]> = {};
  const find = (id: string) =>
    fromHistory.find((t) => t.id === id) ?? stored.find((t) => t.id === id);
  const findAsset = (assetId: string) =>
    [...fromHistory, ...stored].find((t) => {
      const existing = assetIdOf(t.request);
      return existing !== null && existing === assetId;
    });

  let pendingRefine: string | null = null;
  for (const message of history) {
    if (message.role === 'user') {
      pendingRefine = null;
      continue;
    }
    for (const call of message.calls) {
      if (bareToolName(call.name) === REFINE_TOOL) {
        const answer = refineAnswerOf(call.result);
        // The answer in the history wins; the stored binding covers a reload, where the
        // history carries the call but not the browser's answer.
        const stored = Object.prototype.hasOwnProperty.call(refined, call.id)
          ? refined[call.id]
          : null;
        pendingRefine = answer ? (answer.refined && answer.tabId) || null : stored;
        continue;
      }
      const request = requestOfCall(call);
      if (!request) continue;

      let tab: ResultsTab | undefined;
      const target = pendingRefine ? find(pendingRefine) : undefined;
      pendingRefine = null;
      if (target) {
        target.request = request;
        target.kind = kindOf(request);
        target.title = titleOf(request);
        target.revisions += 1;
        tab = target;
      } else {
        const assetId = assetIdOf(request);
        tab = assetId ? findAsset(assetId) : undefined;
        if (!tab) {
          tab = makeTab(call.id, request, null);
          fromHistory.push(tab);
        }
      }
      if (!tab.messageIds.includes(message.id)) tab.messageIds.push(message.id);
      const list = (byMessage[message.id] ??= []);
      if (!list.includes(tab.id)) list.push(tab.id);
    }
  }
  return { tabs: [...fromHistory, ...stored], byMessage };
}

/** The strip's content from the rebuilt tabs and the stored item. */
export function viewOf(
  history: readonly HistoryMessage[],
  prefs: TabPrefs = EMPTY_PREFS
): TabsView {
  const built = buildTabs(history, prefs.extra, prefs.refined);
  // `order` lists the tabs moved to the end of the strip (picked from the overflow menu), oldest
  // move first. Every other tab keeps its place from the history, before them.
  const position = (id: string) => prefs.order.indexOf(id);
  const all = built.tabs
    .map((tab, index) => ({ tab, index }))
    .sort((a, b) => position(a.tab.id) - position(b.tab.id) || a.index - b.index)
    .map((x) => x.tab);
  const open = all.filter((t) => !prefs.closed.includes(t.id));
  const over = Math.max(0, open.length - MAX_OPEN);
  const active = open.find((t) => t.id === prefs.active) ?? open[open.length - 1] ?? null;
  return {
    all,
    visible: open.slice(over),
    overflow: open.slice(0, over),
    closed: all.filter((t) => prefs.closed.includes(t.id)),
    active,
    byMessage: built.byMessage,
  };
}

/** Show a tab: reopen it if closed, and bring it into the strip if it sat in the overflow menu. */
export function selectTab(prefs: TabPrefs, view: TabsView, id: string): TabPrefs {
  let order = prefs.order;
  if (view.overflow.some((t) => t.id === id)) {
    order = [...prefs.order.filter((x) => x !== id), id];
  }
  return {
    ...prefs,
    closed: prefs.closed.filter((x) => x !== id),
    order,
    active: id,
  };
}

export function closeTab(prefs: TabPrefs, view: TabsView, id: string): TabPrefs {
  const ids = [...view.overflow, ...view.visible].map((t) => t.id);
  const i = ids.indexOf(id);
  if (i < 0) return prefs;
  const next = ids[i + 1] ?? ids[i - 1] ?? null;
  const active = view.active?.id === id ? next : prefs.active;
  return {
    ...prefs,
    closed: prefs.closed.includes(id) ? prefs.closed : [...prefs.closed, id],
    active,
  };
}

/**
 * Caps that keep one session's item under the server's 16 KB limit (compact UTF-8 JSON, ticket
 * 04) at its largest; a test builds that largest item and measures it. Beyond a cap the oldest
 * entries go. Ids longer than `MAX_ID` are not stored (tool call ids are about 30 characters).
 */
export const MAX_EXTRA = 40;
export const MAX_CLOSED = 40;
export const MAX_ORDER = 12;
export const MAX_ID = 64;
/** One stored tab opened from inside a tab, in its stored form, as compact UTF-8 JSON. */
export const MAX_EXTRA_BYTES = 200;

const utf8Bytes = (text: string) => new TextEncoder().encode(text).length;

/**
 * A stored id: ASCII letters, digits and `_.:-`, at most `MAX_ID`. Bytes equal characters and
 * JSON adds no escapes, so the size caps hold. Tool call ids and minted tab ids fit.
 */
const STORED_ID = /^[A-Za-z0-9_.:-]{1,64}$/;
const okId = (id: unknown): id is string => typeof id === 'string' && STORED_ID.test(id);

/** A tab opened inside a tab, as it is stored: an asset id or a search text, and its id. */
export type StoredExtraTab = { id: string; asset: string } | { id: string; q: string };

export interface StoredTabPrefs {
  closed: string[];
  order: string[];
  active: string | null;
  extra: StoredExtraTab[];
  refined: Record<string, string>;
}

/** The stored form of one tab, or null when it cannot be stored (bad id, bad text, too large). */
function storedExtra(id: string, request: TabRequest): StoredExtraTab | null {
  if (!okId(id)) return null;
  let entry: StoredExtraTab;
  if (request.tool === ASSET_TOOL) {
    const asset = request.args.asset_id;
    if (!isAssetId(asset)) return null;
    entry = { id, asset };
  } else {
    const q = typeof request.args.q === 'string' ? request.args.q : '';
    if (!isWellFormed(q)) return null;
    entry = { id, q };
  }
  return utf8Bytes(JSON.stringify(entry)) <= MAX_EXTRA_BYTES ? entry : null;
}

/** The longest id this page mints for a new tab, used to size a tab before it has an id. */
const MINTED_ID_SAMPLE = 'tab-zzzzzzzzz-zzzzz';

/**
 * Whether a tab opened from inside a tab (or by a navigation action) with this request could be
 * stored. A request that could not would open a tab that is gone after a reload, so the caller
 * applies the action the usual way instead.
 */
export const canStoreRequest = (request: TabRequest): boolean =>
  storedExtra(MINTED_ID_SAMPLE, request) !== null;

/** The item as it is sent to the server. */
export function storedTabPrefs(prefs: TabPrefs): StoredTabPrefs {
  return {
    closed: prefs.closed,
    order: prefs.order,
    active: prefs.active,
    extra: prefs.extra
      .map((x) => storedExtra(x.id, x.request))
      .filter((x): x is StoredExtraTab => x !== null),
    refined: prefs.refined,
  };
}

/** The item as it is written: caps applied, entries that cannot be stored dropped. */
export function compactTabPrefs(prefs: TabPrefs): TabPrefs {
  const extra = prefs.extra.filter((x) => storedExtra(x.id, x.request) !== null).slice(-MAX_EXTRA);
  const refined = Object.entries(prefs.refined)
    .filter(([call, tab]) => okId(call) && okId(tab))
    .slice(-MAX_REFINED);
  return {
    closed: prefs.closed.filter(okId).slice(-MAX_CLOSED),
    order: prefs.order.filter(okId).slice(-MAX_ORDER),
    active: okId(prefs.active) ? prefs.active : null,
    extra,
    refined: Object.fromEntries(refined),
  };
}

/**
 * Open a tab from inside a tab (or from an agent navigation action). An asset that already has
 * a tab, or a search with the same arguments as an existing tab, focuses that tab.
 */
export function openRequest(
  prefs: TabPrefs,
  view: TabsView,
  request: TabRequest,
  fromTab: string | undefined,
  newId: string
): TabPrefs {
  if (!isUsableRequest(request)) return prefs;
  const assetId = assetIdOf(request);
  const key = JSON.stringify(request);
  const have = view.all.find((t) =>
    assetId ? assetIdOf(t.request) === assetId : JSON.stringify(t.request) === key
  );
  if (have) return selectTab(prefs, view, have.id);
  const extra = [...prefs.extra, { id: newId, request, ...(fromTab ? { fromTab } : {}) }];
  return { ...prefs, extra: extra.slice(-MAX_EXTRA), active: newId };
}

/** Drop ids of tabs that no longer exist so the stored item does not grow with use. */
export function pruneTabPrefs(
  prefs: TabPrefs,
  view: TabsView,
  history: readonly HistoryMessage[],
  /** Refine calls just answered: the thread may not show them yet, so their bindings stay. */
  keepCall?: string | readonly string[]
): TabPrefs {
  const ids = new Set(view.all.map((t) => t.id));
  const calls = new Set(history.flatMap((m) => m.calls.map((c) => c.id)));
  for (const keep of typeof keepCall === 'string' ? [keepCall] : (keepCall ?? [])) calls.add(keep);
  return {
    closed: prefs.closed.filter((id) => ids.has(id)),
    order: prefs.order.filter((id) => ids.has(id)),
    active: prefs.active,
    extra: prefs.extra.filter((x) => ids.has(x.id)),
    refined: Object.fromEntries(
      Object.entries(prefs.refined).filter(([call, tab]) => calls.has(call) && ids.has(tab))
    ),
  };
}

/** Remember that call `callId` refined `tabId`, keeping the newest `MAX_REFINED` bindings. */
export function recordRefine(prefs: TabPrefs, callId: string, tabId: string): TabPrefs {
  const rest = Object.entries(prefs.refined).filter(([call]) => call !== callId);
  const entries = [...rest, [callId, tabId] as const].slice(-MAX_REFINED);
  return { ...prefs, refined: Object.fromEntries(entries), active: tabId };
}

/**
 * A stored item as read back. A field that is missing or of the wrong type takes its empty
 * value, so an item written by an older build or edited by hand never breaks the strip.
 */
export function readTabPrefs(value: unknown): TabPrefs {
  if (!isRecord(value)) return EMPTY_PREFS;
  const ids = (v: unknown) => (Array.isArray(v) ? v.filter(okId) : []);
  const extra: ExtraTab[] = [];
  for (const x of Array.isArray(value.extra) ? value.extra : []) {
    const tab = extraOfStored(x);
    if (tab) extra.push(tab);
  }
  const refined = isRecord(value.refined)
    ? Object.fromEntries(
        Object.entries(value.refined).filter((e): e is [string, string] => okId(e[0]) && okId(e[1]))
      )
    : {};
  return {
    closed: ids(value.closed),
    order: ids(value.order),
    active: okId(value.active) ? value.active : null,
    extra,
    refined,
  };
}

/**
 * One stored tab read back: the compact form (`{id, asset}` or `{id, q}`) or the earlier long
 * form (`{id, request}`). The same checks as on write apply, so a hand-edited or old item cannot
 * put an unchecked id into a request.
 */
function extraOfStored(x: unknown): ExtraTab | null {
  if (!isRecord(x)) return null;
  let request: TabRequest | null = null;
  if (typeof x.asset === 'string') {
    request = { tool: ASSET_TOOL, args: { asset_id: x.asset } };
  } else if (typeof x.q === 'string') {
    request = { tool: SEARCH_TOOL, args: { q: x.q } };
  } else if (isRecord(x.request) && isRecord(x.request.args)) {
    const tool = x.request.tool;
    if (tool === ASSET_TOOL) request = { tool, args: { asset_id: x.request.args.asset_id } };
    else if (tool === SEARCH_TOOL) request = { tool, args: { q: x.request.args.q ?? '' } };
  }
  if (!request || typeof x.id !== 'string' || !storedExtra(x.id, request)) return null;
  return { id: x.id, request };
}

export interface RefineAnswer {
  refined: boolean;
  tab_id?: string;
  reason?: 'no_tab_id' | 'unknown_tab';
  tabs: { tab_id: string; kind: TabKind; title: string }[];
}

/** The `results_refine` answer: `refined` and the session's open tabs (the ones not closed). */
export function refineAnswer(view: TabsView, args: Record<string, unknown>): RefineAnswer {
  const tabs = [...view.overflow, ...view.visible].map((t) => ({
    tab_id: t.id,
    kind: t.kind,
    title: t.title,
  }));
  const tabId = isRecord(args) ? args.tab_id : undefined;
  if (typeof tabId !== 'string' || !tabId) return { refined: false, reason: 'no_tab_id', tabs };
  if (!tabs.some((t) => t.tab_id === tabId)) return { refined: false, reason: 'unknown_tab', tabs };
  return { refined: true, tab_id: tabId, tabs };
}

/**
 * What the command palette offers, as data.
 *
 * The palette's shell — modal, arrow keys, listbox ARIA — was already right. Its **content**
 * was eight hardcoded navigation links in the component body, with a `category` field nothing
 * read, no actions, no recents, and no permission filtering. So it answered "where can I go?"
 * and not the question a palette exists to answer: **"what can I do, and can I do it right
 * now?"**
 *
 * Two consequences of the old shape are worth naming because they were defects rather than
 * omissions:
 *
 * - **It offered destinations the user cannot use.** CASL rules exist in `@/authorization` and
 *   the palette never consulted them, so a viewer was shown Settings and got bounced by the
 *   route's own guard. A palette that lists what you cannot have is worse than one that lists
 *   less.
 * - **It was blank before typing.** The empty state is the moment the palette is most useful —
 *   recents and frequent actions belong there — and it rendered an unfiltered nav list instead.
 *
 * Everything here is pure and React-free so the filtering and grouping rules are testable
 * without rendering a modal.
 *
 * ## Groups are ordered by intent, not alphabetically
 *
 * Recents first (what you were just doing), then actions (what you came to do), then navigation
 * (where you can go). A palette opened with no query should read as "resume, or start
 * something", and navigation is the fallback rather than the headline.
 */

import type { Action, Subject } from '@/authorization/constants';
import { COLLECTIONS_LIST_PATH } from '@/features/collections/paths';

/** Which group a row belongs to. Order here is render order. */
export const ENTRY_GROUPS = ['recent', 'action', 'navigation'] as const;
export type EntryGroup = (typeof ENTRY_GROUPS)[number];

/** i18n keys for each group heading, so a mixed list stays scannable. */
export const GROUP_LABEL: Record<EntryGroup, string> = {
  recent: 'navigation:PALETTE.GROUP_RECENT',
  action: 'navigation:PALETTE.GROUP_ACTIONS',
  navigation: 'navigation:PALETTE.GROUP_NAVIGATION',
};

/**
 * A permission requirement, or `undefined` for "everyone".
 *
 * Expressed as the CASL `(action, subject)` pair the rest of the app uses rather than a
 * bespoke role list, so an entry cannot drift from the guard on the thing it opens.
 */
export interface EntryPermission {
  action: Action;
  subject: Subject;
}

/** Commands a palette row can run in place. The component maps each to its handler. */
export type PaletteCommand = 'toggle-agent-dock';

export interface PaletteEntry {
  id: string;
  group: EntryGroup;
  /** i18n key, or literal text for a recent query (which is user data, not a string to translate). */
  label: string;
  /** True when `label` is already display text and must not go through `t()`. */
  literal?: boolean;
  /** i18n key for the secondary line. */
  descriptionKey?: string;
  /** Icon name, resolved by the component — this module stays React-free. */
  icon:
    | 'home'
    | 'assets'
    | 'collections'
    | 'metadata'
    | 'review'
    | 'workflows'
    | 'settings'
    | 'profile'
    | 'search'
    | 'plus'
    | 'clock'
    | 'help'
    | 'assistant';
  /** Where it goes. `search` carries the query so a recent row re-runs it. */
  to?: string;
  search?: Record<string, unknown>;
  /**
   * Instead of navigating, run a command the palette component owns. Only for small,
   * reversible preference toggles that show their result at once (see `ACTION_ENTRIES`).
   */
  command?: PaletteCommand;
  permission?: EntryPermission;
}

/**
 * Navigation destinations.
 *
 * Each one now declares the permission the route it opens requires. The pairs mirror the
 * `RequirePermission` guards on those routes — an entry whose permission is looser than its
 * route's guard is a bounce, and one that is tighter hides a page the user could have used.
 */
export const NAVIGATION_ENTRIES: PaletteEntry[] = [
  {
    id: 'nav-home',
    group: 'navigation',
    label: 'navigation:NAV.HOME',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.HOME',
    icon: 'home',
    to: '/',
  },
  {
    id: 'nav-assets',
    group: 'navigation',
    label: 'navigation:NAV.ASSETS',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.ASSETS',
    icon: 'assets',
    to: '/assets',
    permission: { action: 'read', subject: 'Asset' },
  },
  {
    id: 'nav-collections',
    group: 'navigation',
    label: 'navigation:NAV.COLLECTIONS',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.COLLECTIONS',
    icon: 'collections',
    to: COLLECTIONS_LIST_PATH,
    permission: { action: 'read', subject: 'Collection' },
  },
  {
    id: 'nav-metadata',
    group: 'navigation',
    label: 'navigation:NAV.METADATA',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.METADATA',
    icon: 'metadata',
    to: '/metadata/entities',
  },
  {
    id: 'nav-review',
    group: 'navigation',
    label: 'navigation:NAV.REVIEW',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.REVIEW',
    icon: 'review',
    to: '/review',
    permission: { action: 'read', subject: 'Asset' },
  },
  {
    id: 'nav-review-identity',
    group: 'navigation',
    label: 'navigation:NAV.REVIEW_IDENTITY',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.REVIEW_IDENTITY',
    icon: 'review',
    to: '/review/identity',
    permission: { action: 'read', subject: 'Review' },
  },
  {
    id: 'nav-workflows',
    group: 'navigation',
    label: 'navigation:NAV.WORKFLOWS',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.WORKFLOWS',
    icon: 'workflows',
    to: '/workflows',
    permission: { action: 'read', subject: 'Pipeline' },
  },
  {
    id: 'nav-help',
    group: 'navigation',
    label: 'navigation:NAV.HELP',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.HELP',
    icon: 'help',
    to: '/help',
  },
  {
    id: 'nav-settings',
    group: 'navigation',
    label: 'navigation:NAV.SETTINGS',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.SETTINGS',
    icon: 'settings',
    to: '/settings',
    permission: { action: 'manage', subject: 'Setting' },
  },
  {
    id: 'nav-profile',
    group: 'navigation',
    label: 'navigation:NAV.PROFILE',
    descriptionKey: 'navigation:NAV.DESCRIPTIONS.PROFILE',
    icon: 'profile',
    to: '/me',
  },
];

/**
 * Actions — the half the palette was missing entirely.
 *
 * Deliberately few, and each one only a **navigation to the surface that performs it** rather
 * than a mutation fired from a modal. A palette entry that deleted or created something on
 * Enter, with the active row moved by an arrow key a moment earlier, is a mis-click waiting to
 * happen; taking the user to the form keeps the confirmation where it belongs.
 *
 * The exception is a `command` row (`agentDockEntry`): a show/hide preference whose result is
 * visible at once and undone by choosing the row again, so there is nothing to confirm.
 */
export const ACTION_ENTRIES: PaletteEntry[] = [
  {
    id: 'action-new-collection',
    group: 'action',
    label: 'navigation:PALETTE.NEW_COLLECTION',
    icon: 'plus',
    to: COLLECTIONS_LIST_PATH,
    search: { create: true },
    permission: { action: 'create', subject: 'Collection' },
  },
  {
    id: 'action-new-workflow',
    group: 'action',
    label: 'navigation:PALETTE.NEW_WORKFLOW',
    icon: 'plus',
    to: '/workflows/canvas',
    permission: { action: 'create', subject: 'Pipeline' },
  },
  {
    id: 'action-upload',
    group: 'action',
    label: 'navigation:PALETTE.UPLOAD_ASSETS',
    icon: 'plus',
    to: '/assets',
    search: { upload: true },
    permission: { action: 'create', subject: 'Asset' },
  },
];

/**
 * Show or hide the "Ask the assistant" box. The label follows the current state, so the row
 * reads as what it will do; both labels share the description, so "assistant" finds either.
 */
export function agentDockEntry(shown: boolean): PaletteEntry {
  return {
    id: 'action-toggle-agent-dock',
    group: 'action',
    label: shown ? 'chat:DOCK.HIDE_ACTION' : 'chat:DOCK.SHOW_ACTION',
    descriptionKey: 'chat:DOCK.TOGGLE_DESC',
    icon: 'assistant',
    command: 'toggle-agent-dock',
  };
}

/** A recent search, as the palette shows it. */
export interface RecentQuery {
  historyId: string;
  query: string;
}

/** Turn recent searches into rows that re-run them. */
export function recentEntries(queries: readonly RecentQuery[], limit = 5): PaletteEntry[] {
  return queries.slice(0, limit).map((q) => ({
    id: `recent-${q.historyId}`,
    group: 'recent' as const,
    // The user's own words — display text, never an i18n key.
    label: q.query,
    literal: true,
    icon: 'clock' as const,
    to: '/search',
    search: { q: q.query },
  }));
}

/** One rendered group. */
export interface EntrySection {
  group: EntryGroup;
  entries: PaletteEntry[];
}

export interface BuildPaletteArgs {
  query: string;
  recents?: readonly RecentQuery[];
  /** CASL check, from `usePermission().can`. */
  can: (action: Action, subject: Subject) => boolean;
  /** Resolve an i18n key for matching, so filtering works on what the user actually reads. */
  translate: (key: string) => string;
  /** Extra actions that depend on the user's state (e.g. `agentDockEntry`). */
  commands?: readonly PaletteEntry[];
}

/**
 * Everything the palette should show, grouped and filtered.
 *
 * Filtering matches the **translated** label and description, not the key: a French user typing
 * "réglages" must reach Settings, and matching `NAV.SETTINGS` would only ever match English-ish
 * key fragments.
 *
 * A leading `>` scopes to actions only — the convention VS Code established — so the same box
 * can be narrowed without a separate mode.
 */
export function buildPaletteEntries({
  query,
  recents = [],
  can,
  translate,
  commands = [],
}: BuildPaletteArgs): EntrySection[] {
  const actionsOnly = query.trimStart().startsWith('>');
  const needle = (actionsOnly ? query.trimStart().slice(1) : query).trim().toLowerCase();

  const allowed = (entry: PaletteEntry) =>
    !entry.permission || can(entry.permission.action, entry.permission.subject);

  const matches = (entry: PaletteEntry) => {
    if (!needle) return true;
    const label = entry.literal ? entry.label : translate(entry.label);
    const description = entry.descriptionKey ? translate(entry.descriptionKey) : '';
    return label.toLowerCase().includes(needle) || description.toLowerCase().includes(needle);
  };

  const pools: Record<EntryGroup, PaletteEntry[]> = {
    // Recents are hidden once the user starts typing: they are a resume affordance for the
    // empty state, and a stale query matching the prefix is a worse answer than an action.
    recent: needle || actionsOnly ? [] : recentEntries(recents),
    action: [...ACTION_ENTRIES, ...commands],
    navigation: actionsOnly ? [] : NAVIGATION_ENTRIES,
  };

  return ENTRY_GROUPS.map((group) => ({
    group,
    entries: pools[group].filter((e) => allowed(e) && matches(e)),
  })).filter((section) => section.entries.length > 0);
}

/** Flatten to the single index space arrow keys move through, across group boundaries. */
export function flattenEntries(sections: readonly EntrySection[]): PaletteEntry[] {
  return sections.flatMap((s) => s.entries);
}

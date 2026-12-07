/**
 * What the command palette offers.
 *
 * The palette's shell was already correct; its content was eight hardcoded nav links with a
 * `category` field nothing read, no actions, no recents, and — the actual defect — **no
 * permission filtering**, so a viewer was shown Settings and got bounced by the route's own
 * guard. A palette that lists what you cannot have is worse than one that lists less.
 *
 * The two assertions that carry this file: a denied entry never appears, and filtering matches
 * the TRANSLATED label rather than the i18n key.
 */

import { describe, expect, it, vi } from 'vitest';
import {
  ACTION_ENTRIES,
  NAVIGATION_ENTRIES,
  agentDockEntry,
  buildPaletteEntries,
  flattenEntries,
  recentEntries,
} from '../command-palette/entries';

/** Stand-in for i18next: keys become their last segment, so matching is on readable text. */
const translate = (key: string) => key.split('.').pop() ?? key;

const allowAll = () => true;
const denyAll = () => false;

function build(over: Partial<Parameters<typeof buildPaletteEntries>[0]> = {}) {
  return buildPaletteEntries({ query: '', can: allowAll, translate, ...over });
}

describe('permission filtering', () => {
  it('hides an entry the user cannot reach', () => {
    // Settings requires manage/Setting. A viewer must not be shown a page that will bounce.
    const can = vi.fn((_action: string, subject: string) => subject !== 'Setting');
    const ids = flattenEntries(build({ can: can as never })).map((e) => e.id);
    expect(ids).not.toContain('nav-settings');
    expect(ids).toContain('nav-home');
  });

  it('keeps entries that declare no permission', () => {
    const ids = flattenEntries(build({ can: denyAll })).map((e) => e.id);
    // Home, Metadata, Help and Profile are unconditional; everything gated is gone. Help is
    // for everyone who can sign in. Metadata is
    // ungated on purpose: `/metadata/entities` has no `RequirePermission` wrapper — it gates
    // individual actions internally with `usePermission` — and an entry TIGHTER than its route
    // hides a page the user could have used.
    expect(ids).toEqual(['nav-home', 'nav-metadata', 'nav-help', 'nav-profile']);
  });

  it('checks with the CASL pair the entry declares', () => {
    const can = vi.fn(() => true);
    build({ can });
    expect(can).toHaveBeenCalledWith('read', 'Asset');
    expect(can).toHaveBeenCalledWith('create', 'Collection');
  });

  it('every gated entry names both an action and a subject', () => {
    // A half-declared permission silently passes the filter.
    for (const entry of [...NAVIGATION_ENTRIES, ...ACTION_ENTRIES]) {
      if (!entry.permission) continue;
      expect(entry.permission.action).toBeTruthy();
      expect(entry.permission.subject).toBeTruthy();
    }
  });
});

describe('the empty state is useful before typing', () => {
  it('leads with recents, then actions, then navigation', () => {
    const sections = build({
      recents: [{ historyId: 'h1', query: 'sunset' }],
    });
    expect(sections.map((s) => s.group)).toEqual(['recent', 'action', 'navigation']);
  });

  it('omits the recents group entirely for a user with none', () => {
    expect(build().map((s) => s.group)).toEqual(['action', 'navigation']);
  });

  it('hides recents once typing starts — a stale query is a worse answer than an action', () => {
    const sections = build({
      query: 'new',
      recents: [{ historyId: 'h1', query: 'new sunset' }],
    });
    expect(sections.map((s) => s.group)).not.toContain('recent');
  });
});

describe('recentEntries', () => {
  it('marks the query as literal so it is never run through t()', () => {
    // A query that happened to look like an i18n key would render as something else entirely.
    const [row] = recentEntries([{ historyId: 'h1', query: 'NAV.HOME' }]);
    expect(row).toMatchObject({ label: 'NAV.HOME', literal: true });
  });

  it('re-runs the query through the search route', () => {
    const [row] = recentEntries([{ historyId: 'h1', query: 'sunset' }]);
    expect(row).toMatchObject({ to: '/search', search: { q: 'sunset' } });
  });

  it('caps the list', () => {
    const many = Array.from({ length: 12 }, (_, i) => ({ historyId: `h${i}`, query: `q${i}` }));
    expect(recentEntries(many)).toHaveLength(5);
  });
});

describe('filtering', () => {
  it('matches the TRANSLATED label, not the i18n key', () => {
    // A French user typing "réglages" must reach Settings; matching `NAV.SETTINGS` would only
    // ever match English-ish key fragments.
    const sections = buildPaletteEntries({
      query: 'réglages',
      can: allowAll,
      translate: (key) => (key === 'navigation:NAV.SETTINGS' ? 'Réglages' : key),
    });
    expect(flattenEntries(sections).map((e) => e.id)).toEqual(['nav-settings']);
  });

  it('matches the description too', () => {
    const sections = buildPaletteEntries({
      query: 'unique-description-text',
      can: allowAll,
      translate: (key) =>
        key === 'navigation:NAV.DESCRIPTIONS.ASSETS' ? 'unique-description-text' : key,
    });
    expect(flattenEntries(sections).map((e) => e.id)).toEqual(['nav-assets']);
  });

  it('is case-insensitive', () => {
    const sections = build({ query: 'HOME' });
    expect(flattenEntries(sections).map((e) => e.id)).toContain('nav-home');
  });

  it('returns no sections when nothing matches, so the caller renders a dead-end escape', () => {
    expect(build({ query: 'zzzzz' })).toEqual([]);
  });
});

describe('the > scope', () => {
  it('narrows to actions only', () => {
    const sections = build({ query: '>', recents: [{ historyId: 'h1', query: 'sunset' }] });
    expect(sections.map((s) => s.group)).toEqual(['action']);
  });

  it('still filters within actions', () => {
    const sections = buildPaletteEntries({
      query: '>collection',
      can: allowAll,
      translate: (key) => (key === 'navigation:PALETTE.NEW_COLLECTION' ? 'New collection' : key),
    });
    expect(flattenEntries(sections).map((e) => e.id)).toEqual(['action-new-collection']);
  });

  it('tolerates leading whitespace before the scope character', () => {
    expect(build({ query: '  >' }).map((s) => s.group)).toEqual(['action']);
  });
});

describe('flattenEntries', () => {
  it('produces one contiguous index space across groups', () => {
    const sections = build({ recents: [{ historyId: 'h1', query: 'sunset' }] });
    const flat = flattenEntries(sections);
    expect(flat.length).toBe(sections.reduce((n, s) => n + s.entries.length, 0));
    expect(new Set(flat.map((e) => e.id)).size).toBe(flat.length);
  });
});

describe('command rows (the assistant box toggle)', () => {
  const dockTranslate = (key: string) =>
    ({
      'chat:DOCK.SHOW_ACTION': 'Show assistant box',
      'chat:DOCK.HIDE_ACTION': 'Hide assistant box',
      'chat:DOCK.TOGGLE_DESC': 'The Ask the assistant box at the bottom of the page',
    })[key] ?? translate(key);
  const ids = (query: string, shown: boolean) =>
    flattenEntries(
      build({ query, translate: dockTranslate, commands: [agentDockEntry(shown)] })
    ).map((e) => e.id);

  it('is an action that runs a command rather than a destination', () => {
    const entry = agentDockEntry(false);
    expect(entry.group).toBe('action');
    expect(entry.command).toBe('toggle-agent-dock');
    expect(entry.to).toBeUndefined();
    expect(entry.label).toBe('chat:DOCK.SHOW_ACTION');
    expect(agentDockEntry(true).label).toBe('chat:DOCK.HIDE_ACTION');
  });

  it('is found by "assistant", "show" and the actions-only prefix', () => {
    expect(ids('assistant', false)).toContain('action-toggle-agent-dock');
    expect(ids('show', false)).toContain('action-toggle-agent-dock');
    expect(ids('> assistant', true)).toEqual(['action-toggle-agent-dock']);
  });

  it('is absent unless the caller supplies it', () => {
    expect(flattenEntries(build({ query: 'assistant' })).map((e) => e.id)).not.toContain(
      'action-toggle-agent-dock'
    );
  });
});

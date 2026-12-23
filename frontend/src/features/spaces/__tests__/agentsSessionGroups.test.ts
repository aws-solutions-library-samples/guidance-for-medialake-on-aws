/**
 * Agents session list rules: date groups, title search, pins. Pure functions; `now` is passed in.
 */
import { describe, expect, it } from 'vitest';
import {
  groupSessions,
  MAX_PINS,
  prunePin,
  readPins,
  togglePin,
  type GroupId,
} from '@/spaces/agents/src/sessionGroups';

// Friday 2026-12-18 15:00 local time.
const NOW = new Date(2026, 11, 18, 15, 0, 0).getTime();
const at = (dayOffset: number, hour = 10) =>
  new Date(2026, 11, 18 + dayOffset, hour, 0, 0).getTime();

const s = (id: string, title: string, updatedAt: number | undefined) => ({ id, title, updatedAt });
const ids = (groups: { id: GroupId; sessions: { id: string }[] }[]) =>
  groups.map((g) => [g.id, g.sessions.map((x) => x.id)]);

describe('groupSessions', () => {
  it('splits by local calendar day: today, yesterday, the 7 days before, older', () => {
    const list = [
      s('old', 'Old', at(-30)),
      s('wk', 'Week', at(-7, 23)),
      s('wk2', 'Week2', at(-2, 0)),
      s('yd', 'Yesterday', at(-1, 23)),
      s('td', 'Today', at(0, 0)),
      s('edge', 'Eight days', at(-8, 23)),
    ];
    expect(ids(groupSessions(list, [], NOW, ''))).toEqual([
      ['today', ['td']],
      ['yesterday', ['yd']],
      ['week', ['wk2', 'wk']],
      ['older', ['edge', 'old']],
    ]);
  });

  it('sorts each group newest first and leaves empty groups out', () => {
    const list = [s('a', 'A', at(0, 8)), s('b', 'B', at(0, 12))];
    expect(ids(groupSessions(list, [], NOW, ''))).toEqual([['today', ['b', 'a']]]);
  });

  it('puts a session with no usable time in older, never in today', () => {
    const list = [s('x', 'X', undefined), s('z', 'Z', 0), s('n', 'N', Number.NaN)];
    expect(ids(groupSessions(list, [], NOW, ''))).toEqual([['older', ['x', 'z', 'n']]]);
  });

  it('puts a time in the future (clock skew) in today', () => {
    expect(ids(groupSessions([s('f', 'F', at(3))], [], NOW, ''))).toEqual([['today', ['f']]]);
  });

  it('lists pinned sessions first, once, whatever their day', () => {
    const list = [s('a', 'A', at(0)), s('b', 'B', at(-20)), s('c', 'C', at(-1))];
    expect(ids(groupSessions(list, ['b', 'ghost'], NOW, ''))).toEqual([
      ['pinned', ['b']],
      ['today', ['a']],
      ['yesterday', ['c']],
    ]);
  });

  it('filters by title, ignoring case and surrounding spaces, in every group', () => {
    const list = [
      s('a', 'Interviews from last week', at(0)),
      s('b', 'TAMS connector', at(-30)),
      s('c', 'interview prep', at(-1)),
    ];
    expect(ids(groupSessions(list, ['b'], NOW, '  INTERVIEW '))).toEqual([
      ['today', ['a']],
      ['yesterday', ['c']],
    ]);
    expect(ids(groupSessions(list, ['b'], NOW, 'tams'))).toEqual([['pinned', ['b']]]);
    expect(groupSessions(list, [], NOW, 'zzz')).toEqual([]);
  });

  it('treats the query as text, not a pattern', () => {
    const list = [s('a', 'a.b (x)', at(0)), s('b', 'axb x', at(0))];
    expect(ids(groupSessions(list, [], NOW, '.'))).toEqual([['today', ['a']]]);
    expect(ids(groupSessions(list, [], NOW, '(x'))).toEqual([['today', ['a']]]);
  });
});

describe('pins', () => {
  it('reads only an array of non-empty strings, once each, within the cap', () => {
    expect(readPins(['a', 'b', 'a', '', 3, null, 'c'])).toEqual(['a', 'b', 'c']);
    expect(readPins('a')).toEqual([]);
    expect(readPins(undefined)).toEqual([]);
    expect(readPins({ 0: 'a' })).toEqual([]);
    const many = Array.from({ length: MAX_PINS + 5 }, (_, i) => `s${i}`);
    expect(readPins(many)).toHaveLength(MAX_PINS);
  });

  it('toggles a pin on at the front and off again', () => {
    expect(togglePin(['a'], 'b')).toEqual(['b', 'a']);
    expect(togglePin(['b', 'a'], 'b')).toEqual(['a']);
  });

  it('refuses a pin past the cap, but still unpins at the cap', () => {
    const full = Array.from({ length: MAX_PINS }, (_, i) => `s${i}`);
    expect(togglePin(full, 'new')).toBeNull();
    expect(togglePin(full, 's0')).toHaveLength(MAX_PINS - 1);
  });

  it('prunes the id of a deleted session, and says nothing changed when it was not pinned', () => {
    expect(prunePin(['a', 'b'], 'a')).toEqual(['b']);
    expect(prunePin(['a', 'b'], 'z')).toBeNull();
  });
});

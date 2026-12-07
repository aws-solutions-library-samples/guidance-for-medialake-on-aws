/**
 * Slash-command parsing and matching (plan C.4a).
 *
 * The parse rule is the load-bearing part: a menu that opens on any slash would hijack
 * `AC/DC` and `24/7`, which are ordinary searches.
 */

import { describe, expect, it } from 'vitest';
import { matchCommands, parseCommandToken } from '../components/inline-commands';
import type { SearchInlineCommand } from '../types';

const cmd = (id: string, over: Partial<SearchInlineCommand> = {}): SearchInlineCommand => ({
  commandId: id,
  label: id,
  fieldIds: [`fld-${id}`],
  ...over,
});

describe('parseCommandToken', () => {
  it('returns the token for a leading slash', () => {
    expect(parseCommandToken('/rights')).toBe('rights');
  });

  it('returns an empty token for a bare slash, meaning "show everything"', () => {
    expect(parseCommandToken('/')).toBe('');
  });

  it('is null for ordinary text', () => {
    expect(parseCommandToken('sunset')).toBeNull();
  });

  it.each(['AC/DC', '24/7', 'either/or'])(
    'does NOT treat a mid-string slash as a command: %s',
    (query) => {
      expect(parseCommandToken(query)).toBeNull();
    }
  );

  it('is null once the token contains a space, because the command is finished', () => {
    // `/rights cleared` is a query, not a command being typed — keeping the menu open
    // would cover results while the user types the rest of a search.
    expect(parseCommandToken('/rights cleared')).toBeNull();
  });

  it('is null for an empty input', () => {
    expect(parseCommandToken('')).toBeNull();
  });
});

describe('matchCommands', () => {
  const commands = [
    cmd('clearance', { label: 'Clearance', aliases: ['rights'], priority: 10 }),
    cmd('duration', { label: 'Duration', priority: 20 }),
    cmd('speaker', { label: 'Speaker', priority: 20 }),
  ];

  it('returns everything for an empty token', () => {
    expect(matchCommands(commands, '').map((c) => c.commandId)).toEqual([
      'clearance',
      'duration',
      'speaker',
    ]);
  });

  it('matches on the label', () => {
    expect(matchCommands(commands, 'dur').map((c) => c.commandId)).toEqual(['duration']);
  });

  it('matches on an ALIAS, so a tenant vocabulary is reachable by its own words', () => {
    expect(matchCommands(commands, 'rights').map((c) => c.commandId)).toEqual(['clearance']);
  });

  it('is case-insensitive', () => {
    expect(matchCommands(commands, 'CLEAR').map((c) => c.commandId)).toEqual(['clearance']);
  });

  it('orders by the profile-declared priority, then label', () => {
    // Stability matters: the menu narrows as the user types, and re-sorting on each
    // keystroke moves the item under the cursor.
    expect(matchCommands(commands, '').map((c) => c.commandId)).toEqual([
      'clearance',
      'duration',
      'speaker',
    ]);
  });

  it('defaults a missing priority rather than dropping the command', () => {
    const withoutPriority = [cmd('zeta'), cmd('alpha', { priority: 500 })];
    expect(matchCommands(withoutPriority, '').map((c) => c.commandId)).toEqual(['zeta', 'alpha']);
  });

  it('returns nothing when no command matches', () => {
    expect(matchCommands(commands, 'nonesuch')).toEqual([]);
  });

  it('does not mutate the input array', () => {
    const original = [...commands];
    matchCommands(commands, '');
    expect(commands).toEqual(original);
  });
});

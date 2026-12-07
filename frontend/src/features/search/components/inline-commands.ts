/**
 * Slash-command parsing and matching for the search bar (plan C.4a).
 *
 * Its own module (like `sort-options.ts`) so the pure logic is testable without
 * rendering, and so the menu component exports only a component.
 */

import type { SearchInlineCommand } from '../types';

/**
 * The token being typed, when the input holds a slash command — else `null`.
 *
 * Anchored to the START of the input: a mid-string slash is an ordinary character in
 * `AC/DC` or `24/7`, and popping a command menu over those would hijack the query the
 * user is actually typing. Returns `''` for a bare `/`, which means "show everything".
 */
export function parseCommandToken(query: string): string | null {
  const match = /^\/(\S*)$/.exec(query);
  return match ? (match[1] ?? '') : null;
}

/**
 * Commands whose id, label or aliases contain the typed token, best first.
 *
 * Sorted by the profile's declared `priority` then label, so the menu is stable between
 * keystrokes instead of reshuffling as the list narrows.
 */
export function matchCommands(
  commands: SearchInlineCommand[],
  token: string
): SearchInlineCommand[] {
  const needle = token.trim().toLowerCase();
  const matched = needle
    ? commands.filter(
        (c) =>
          c.commandId.toLowerCase().includes(needle) ||
          c.label.toLowerCase().includes(needle) ||
          (c.aliases ?? []).some((a) => a.toLowerCase().includes(needle))
      )
    : commands;
  return [...matched].sort(
    (a, b) => (a.priority ?? 100) - (b.priority ?? 100) || a.label.localeCompare(b.label)
  );
}

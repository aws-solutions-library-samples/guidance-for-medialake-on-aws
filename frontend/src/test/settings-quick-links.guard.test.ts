/**
 * Every Settings overview card asks for exactly the permission its destination page
 * requires, as the overview's own comment promises: "a card is never offered to
 * someone the target page will deny."
 *
 * The Users card asked for `read User` while /settings/users requires `list User`.
 * `read User` is granted to EVERY user for their own profile (a conditional
 * self-service rule in authorization/rules/user.restrictions.ts), and a type-level
 * `can('read', 'User')` passes on any conditional rule, so viewers and editors saw a
 * Users card that opened "Access Denied". Found by the users visual suite's
 * signed-in-as-viewer capture.
 */

import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';

// eslint-disable-next-line no-undef -- Node context: vitest runs this from the frontend root
const ROOT = path.join(process.cwd(), 'src');
const INDEX = path.join(ROOT, 'routes/_layout/settings/index.tsx');

interface Card {
  to: string;
  action: string;
  subject: string;
}

function cards(): Card[] {
  const src = fs.readFileSync(INDEX, 'utf8');
  const block = src.slice(
    src.indexOf('const QUICK_LINKS'),
    src.indexOf('];', src.indexOf('const QUICK_LINKS'))
  );
  const found: Card[] = [];
  const entry =
    /to:\s*'([^']+)'[\s\S]*?(?:permission:\s*\{\s*action:\s*'([^']+)',\s*subject:\s*'([^']+)'\s*\}|\})/g;
  for (const m of block.matchAll(entry)) {
    if (m[2]) found.push({ to: m[1], action: m[2], subject: m[3] });
  }
  return found;
}

function pageGate(route: string): { action: string; subject: string } | null {
  const file = path.join(ROOT, 'routes/_layout', `${route.replace(/^\//, '')}.tsx`);
  if (!fs.existsSync(file)) return null;
  const m = /<RequirePermission\s+action="([^"]+)"\s+subject="([^"]+)"/.exec(
    fs.readFileSync(file, 'utf8')
  );
  return m ? { action: m[1], subject: m[2] } : null;
}

describe('settings overview cards', () => {
  it('finds the gated cards', () => {
    expect(cards().length).toBeGreaterThanOrEqual(6);
  });

  it.each(cards())('$to asks for what the page requires', (card) => {
    const gate = pageGate(card.to);
    if (!gate) return; // a page without its own RequirePermission has nothing to match
    expect({ action: card.action, subject: card.subject }).toEqual(gate);
  });
});

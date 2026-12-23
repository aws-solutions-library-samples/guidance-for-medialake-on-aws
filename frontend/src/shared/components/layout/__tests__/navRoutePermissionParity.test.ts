/**
 * Sidebar links must gate on the same CASL permission as the route they open.
 *
 * Found on a test deployment: the AI Models link gated on `read Integration`
 * (which Viewers hold) while its route gates on `read Model`, so Viewers saw the
 * link and landed on Access Denied. This scans the sidebar's nav items and each
 * target route's `<RequirePermission>` and fails on any disagreement, so the next
 * mismatch is caught here rather than by a user.
 */
import { describe, it, expect } from 'vitest';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'url';
import { createAbilityFor } from '@/authorization/ability';
import { createUser } from '@/authorization/__tests__/fixtures';

const here = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(here, '../../../..');
// Both menus: the Spaces one, and the console one (main's menu, drawn while the `spaces`
// release flag is off). Each must gate a link on what its route enforces.
const SIDEBARS = [
  path.join(SRC, 'shared/components/layout/LeftMenuSidebar.tsx'),
  path.join(SRC, 'shared/components/layout/console/ConsoleLeftMenuSidebar.tsx'),
];

/**
 * Deliberate differences, each with its reason. Keep this list short.
 */
const INTENTIONAL: Record<string, string> = {
  // The Platform rail opens for observability-only operators (documented at the
  // nav item); items inside the lane keep their own stricter gates.
  '/platform': 'rail gate is read PlatformObservability by design',
};

interface NavGate {
  path: string;
  action: string;
  subject: string;
}

function navGates(sidebar: string): NavGate[] {
  const src = fs.readFileSync(sidebar, 'utf8');
  const gates: NavGate[] = [];
  // Each nav item object literal: find `path` and `permission` within it.
  const itemRe = /\{[^{}]*?(?:\{[^{}]*\}[^{}]*?)*\}/g;
  for (const block of src.match(itemRe) ?? []) {
    const p = /path:\s*'([^']+)'/.exec(block);
    const g = /permission:\s*\{\s*action:\s*'([a-z_]+)',\s*subject:\s*'([A-Za-z]+)'\s*\}/.exec(
      block
    );
    if (p && g) gates.push({ path: p[1], action: g[1], subject: g[2] });
  }
  return gates;
}

function routeGate(routePath: string): { action: string; subject: string } | null {
  const candidates = [
    `routes/_layout${routePath}.tsx`,
    `routes/_layout${routePath}/index.tsx`,
    `routes/_layout${routePath}/route.tsx`,
  ].map((c) => path.join(SRC, c));
  const file = candidates.find((c) => fs.existsSync(c));
  if (!file) return null;
  const m = /<RequirePermission\s+action="([a-z_]+)"\s+subject="([A-Za-z]+)"/.exec(
    fs.readFileSync(file, 'utf8')
  );
  return m ? { action: m[1], subject: m[2] } : null;
}

describe.each(SIDEBARS)('sidebar ↔ route permission parity: %s', (sidebar) => {
  const gates = navGates(sidebar);

  it('finds the nav items (anti-vacuity)', () => {
    expect(gates.length).toBeGreaterThan(20);
    expect(gates.some((g) => g.path === '/workflows/ai-models')).toBe(true);
  });

  it('gates each link on the permission its route enforces', () => {
    const mismatches = gates
      .filter((g) => !(g.path in INTENTIONAL))
      .map((g) => ({ g, r: routeGate(g.path) }))
      .filter(({ r, g }) => r && (r.action !== g.action || r.subject !== g.subject))
      .map(
        ({ g, r }) => `${g.path}: nav ${g.action} ${g.subject} ≠ route ${r!.action} ${r!.subject}`
      );
    expect(mismatches).toEqual([]);
  });

  it('gates AI Models on read Model', () => {
    expect(gates.find((g) => g.path === '/workflows/ai-models')).toMatchObject({
      action: 'read',
      subject: 'Model',
    });
  });
});

describe('AI Models visibility by role', () => {
  // Scope lists mirror the seeded system sets' relevant entries.
  const viewer = createUser({ scopes: ['integrations:read', 'integrations:list', 'assets:read'] });
  const editor = createUser({ scopes: ['integrations:read', 'models:read', 'assets:create'] });

  it('hides it from a Viewer (no models scope)', () => {
    expect(createAbilityFor(viewer).can('read', 'Model')).toBe(false);
  });

  it('shows it to an Editor (models:read)', () => {
    expect(createAbilityFor(editor).can('read', 'Model')).toBe(true);
  });
});

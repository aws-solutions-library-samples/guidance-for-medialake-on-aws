/**
 * Every ability check and API route reachable from the Agents Space (its results tabs, the
 * session list and the page tool), against the four scopes its manifest declares.
 *
 * The table is the reviewed list. The test fails when:
 * - the Space's source calls an API path the table does not list (a new route needs a row);
 * - a row's scope is not what the API's route table (`route_permissions.py`) says;
 * - a row needs a scope outside the manifest (a new scope must be named in the merge request).
 */
import { readFileSync, readdirSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = join(HERE, '../../../../..');
const SPACE = join(REPO, 'extensions/spaces/agents/1.0.0');
const ROUTES = readFileSync(
  join(REPO, 'backend/src/auth/custom_authorizer/route_permissions.py'),
  'utf8'
);
const MANIFEST = JSON.parse(readFileSync(join(SPACE, 'space-manifest.json'), 'utf8')) as {
  scopes: string[];
};

/** null: open to any signed-in user (the `/me` routes). */
const TABLE: { what: string; method: string; route: string; scope: string | null; from: string }[] =
  [
    {
      what: 'Session status',
      method: 'GET',
      route: 'agents/runs',
      scope: 'agents:invoke',
      from: 'sessionStatus.ts',
    },
    {
      what: 'A search tab',
      method: 'POST',
      route: 'search',
      scope: 'search:read',
      from: 'ResultsArea.tsx',
    },
    {
      what: 'An asset tab (ChatAssetCard)',
      method: 'GET',
      route: 'assets/*',
      scope: 'assets:read',
      from: 'ResultsArea.tsx',
    },
    {
      what: 'The tab item: read',
      method: 'GET',
      route: 'me/spaces/*/prefs/*',
      scope: null,
      from: 'useSessionTabs.ts',
    },
    {
      what: 'The tab item: write',
      method: 'PUT',
      route: 'me/spaces/*/prefs/*',
      scope: null,
      from: 'useSessionTabs.ts',
    },
    {
      what: 'The tab item: delete',
      method: 'DELETE',
      route: 'me/spaces/*/prefs/*',
      scope: null,
      from: 'index.tsx',
    },
    {
      what: 'Delete a session (chat store)',
      method: 'DELETE',
      route: 'agents/sessions/*',
      scope: 'agents:invoke',
      from: 'index.tsx',
    },
    {
      what: 'Session list (chat store)',
      method: 'GET',
      route: 'agents/sessions',
      scope: 'agents:invoke',
      from: 'index.tsx',
    },
  ];

/** Ability checks in the Space's code (`can(action, subject)`), with the scope each reads. */
const ABILITY: { check: string; scope: string; from: string }[] = [
  { check: "can('read', 'Agent')", scope: 'agents:read', from: 'useCanUseAssistant' },
  { check: "can('invoke', 'Agent')", scope: 'agents:invoke', from: 'useCanUseAssistant' },
];

const sources = () =>
  readdirSync(join(SPACE, 'src')).map((f) => ({
    f,
    text: readFileSync(join(SPACE, 'src', f), 'utf8'),
  }));

describe('Agents scopes', () => {
  it.each(TABLE)('$what: $method $route needs $scope', ({ method, route, scope }) => {
    const value = scope === null ? 'None' : `"${scope}"`;
    expect(ROUTES).toContain(`("${method}", "${route}"): ${value}`);
    if (scope) expect(MANIFEST.scopes).toContain(scope);
  });

  it.each(ABILITY)('$check reads $scope, which the manifest declares', ({ scope }) => {
    expect(MANIFEST.scopes).toContain(scope);
  });

  it('every API call in the Space source is a row of the table', () => {
    const called = new Set<string>();
    for (const { text } of sources()) {
      for (const m of text.matchAll(/api\.(get|post|put|delete)(?:<[^>]*>)?\(\s*'([^'?]+)/g)) {
        called.add(`${m[1].toUpperCase()} ${m[2]}`);
      }
    }
    const listed = new Set(TABLE.map((r) => `${r.method} ${r.route}`));
    for (const call of called) expect(listed, call).toContain(call);
    expect(called.size).toBeGreaterThan(0);
  });

  it('the Space source makes no ability check of its own beyond the listed ones', () => {
    for (const { f, text } of sources()) {
      expect(text, f).not.toMatch(/\bcan\(|usePermission|useAbility/);
    }
  });

  it('assets:read is the only scope the tabs need beyond chat and search', () => {
    const needed = new Set(TABLE.map((r) => r.scope).filter(Boolean));
    expect([...needed].sort()).toEqual(['agents:invoke', 'assets:read', 'search:read']);
  });
});

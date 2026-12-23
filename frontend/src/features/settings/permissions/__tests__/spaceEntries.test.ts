/**
 * The permission editor offers the Space entry permission: the `spaces` resource with the
 * `open` action, and the `space` action category with `open`. Both are tied to the server's
 * catalog (`SPACE_ACTIONS` in the shared permissions module, the `space` category of
 * `GET /permissions/registry`), read from the source, so the editor and the server cannot
 * drift apart.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { ACTION_APPLICABILITY_MATRIX, ACTION_CATEGORIES, RESOURCE_GROUPS } from '../constants';
import en from '@/i18n/locales/en/permissions.json';
import fr from '@/i18n/locales/fr/permissions.json';

const REPO = join(dirname(fileURLToPath(import.meta.url)), '../../../../../..');
const read = (path: string) => readFileSync(join(REPO, path), 'utf8');

function setLiteral(source: string, name: string): string[] {
  const match = new RegExp(`^${name}: set\\[str\\] = \\{([^}]*)\\}`, 'm').exec(source);
  if (!match) throw new Error(`${name} not found`);
  return [...match[1].matchAll(/"([^"]+)"/g)].map((m) => m[1]).sort();
}

const SHARED = read('layers/shared-utilities/python/shared_utilities/permissions.py');
const SERVER_SPACE_ACTIONS = setLiteral(SHARED, 'SPACE_ACTIONS');

describe('permission editor: Space entry permission', () => {
  it('reads the server catalog (the test is not vacuous)', () => {
    expect(SERVER_SPACE_ACTIONS).toEqual(['open']);
    expect(SHARED).toMatch(/^ {4}"spaces",$/m);
  });

  it('has the `space` category with exactly the server SPACE_ACTIONS', () => {
    const registry = read('backend/src/permissions/api/routes/get_registry.py');
    // The registry route projects SPACE_ACTIONS under the `space` key.
    expect(registry).toMatch(/"space": sorted\(SPACE_ACTIONS\)/);
    const category = ACTION_CATEGORIES.find((c) => c.id === 'space');
    expect(category, 'editor category `space`').toBeDefined();
    expect(category!.actions.map((a) => a.action).sort()).toEqual(SERVER_SPACE_ACTIONS);
  });

  it('has the `spaces` resource with exactly the server SPACE_ACTIONS', () => {
    const resource = RESOURCE_GROUPS.flatMap((g) => g.resources).find(
      (r) => r.resource === 'spaces'
    );
    expect(resource, 'editor resource `spaces`').toBeDefined();
    expect([...resource!.applicableActions].sort()).toEqual(SERVER_SPACE_ACTIONS);
    expect([...ACTION_APPLICABILITY_MATRIX.spaces].sort()).toEqual(SERVER_SPACE_ACTIONS);
  });

  it('labels them in English and French', () => {
    const category = ACTION_CATEGORIES.find((c) => c.id === 'space')!;
    const resource = RESOURCE_GROUPS.flatMap((g) => g.resources).find(
      (r) => r.resource === 'spaces'
    )!;
    const keys = [category.labelKey, resource.labelKey, ...category.actions.map((a) => a.labelKey)];
    const get = (obj: unknown, key: string) =>
      key.split('.').reduce<unknown>((o, k) => (o as Record<string, unknown>)?.[k], obj);
    for (const key of keys) {
      expect(get(en, key), `en ${key}`).toEqual(expect.any(String));
      expect(get(fr, key), `fr ${key}`).toEqual(expect.any(String));
    }
  });
});

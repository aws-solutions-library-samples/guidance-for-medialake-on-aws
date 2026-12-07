/**
 * Every shipped pipeline node's icon must resolve to a real component.
 *
 * A node manifest's `icon` is looked up verbatim in `ICON_MAP`, and a name that
 * is absent renders the generic `Box` fallback — silently. The node still works;
 * it just becomes visually indistinguishable from every other unregistered node
 * in the palette and on the canvas. Nothing else catches that: no functional
 * test renders the palette, and the fallback is by design so there is no error
 * to notice.
 *
 * This test reads the SHIPPED manifests rather than restating icon names, so a
 * new node (or a changed icon) fails here until it is registered.
 *
 * Note that a registered name is NOT required to be a lucide icon name — the map
 * exists to translate a manifest's vocabulary onto a real component, which is why
 * `heroicons:*`, `cpu-chip` and `database-edit` are all legitimate keys.
 */

import { describe, it, expect } from 'vitest';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { getIconComponent, DynamicIcon } from '../iconMap';

// ESM module: `__dirname` does not exist, so derive it from the module URL.
const HERE = dirname(fileURLToPath(import.meta.url));
const NODES_DIR = resolve(HERE, '../../../../..', 'extensions/nodes');

interface NodeManifest {
  node_id: string;
  version: string;
  title?: string;
  category?: string;
  icon?: string;
  path: string;
}

/** Read every `extensions/nodes/{id}/{version}/node-manifest.json`. */
function readManifests(): NodeManifest[] {
  const out: NodeManifest[] = [];
  for (const nodeId of readdirSync(NODES_DIR)) {
    const nodeDir = join(NODES_DIR, nodeId);
    if (!statSync(nodeDir).isDirectory()) continue;
    for (const version of readdirSync(nodeDir)) {
      const manifestPath = join(nodeDir, version, 'node-manifest.json');
      try {
        if (!statSync(manifestPath).isFile()) continue;
      } catch {
        continue; // not a version directory
      }
      const parsed = JSON.parse(readFileSync(manifestPath, 'utf-8')) as Omit<NodeManifest, 'path'>;
      out.push({ ...parsed, path: `${nodeId}@${version}` });
    }
  }
  return out;
}

const MANIFESTS = readManifests();

describe('pipeline node manifest icons', () => {
  it('finds the shipped node catalog', () => {
    // Guards the test itself: a broken path would make every assertion below
    // vacuously pass.
    expect(MANIFESTS.length).toBeGreaterThan(20);
  });

  it('every manifest declares an icon', () => {
    const missing = MANIFESTS.filter((m) => !m.icon).map((m) => m.path);
    expect(missing, `manifests with no icon: ${missing.join(', ')}`).toEqual([]);
  });

  it('every declared icon resolves to a real component', () => {
    const unregistered = MANIFESTS.filter((m) => m.icon && !getIconComponent(m.icon)).map(
      (m) => `${m.path} (icon: ${m.icon})`
    );
    expect(
      unregistered,
      'These nodes render the generic Box fallback. Register their icon in ' +
        `ICON_MAP (frontend/src/shared/utils/iconMap.tsx):\n  ${unregistered.join('\n  ')}`
    ).toEqual([]);
  });

  it('all versions of a node agree on its icon', () => {
    // A node whose icon changed between versions renders differently depending on
    // which version a pipeline pinned — confusing rather than broken, so it is
    // worth catching deliberately.
    const byNode = new Map<string, Set<string>>();
    for (const m of MANIFESTS) {
      if (!m.icon) continue;
      const id = m.path.split('@')[0]!;
      byNode.set(id, (byNode.get(id) ?? new Set()).add(m.icon));
    }
    const divergent = [...byNode.entries()]
      .filter(([, icons]) => icons.size > 1)
      .map(([id, icons]) => `${id}: ${[...icons].join(' vs ')}`);
    expect(
      divergent,
      `nodes whose icon differs across versions:\n  ${divergent.join('\n  ')}`
    ).toEqual([]);
  });

  it('does not collapse the whole catalog onto one icon', () => {
    // The failure this whole file exists to prevent, stated positively: if the
    // map were empty, every node would resolve to Box and the palette would be a
    // wall of identical squares. A healthy catalog uses many distinct icons.
    const distinct = new Set(MANIFESTS.map((m) => getIconComponent(m.icon!)).filter(Boolean));
    expect(distinct.size).toBeGreaterThan(10);
  });
});

describe('DynamicIcon fallback', () => {
  it('still falls back rather than throwing on an unknown name', () => {
    // The fallback is intentional — a node with a typo'd icon must render, not
    // crash the canvas. This pins that contract so the test above is the only
    // thing enforcing registration.
    expect(() => DynamicIcon({ icon: 'definitely-not-an-icon' })).not.toThrow();
    expect(getIconComponent('definitely-not-an-icon')).toBeUndefined();
  });
});

/**
 * The search, assets, asset-detail, all-collections and entity-list pages live in
 * feature modules; their route files are thin wrappers (a route file keeps its
 * `validateSearch` schema and `Route` export). A second caller can render a page
 * without importing a route file. Each page is a LEAF module: a feature barrel
 * (`@/features/<x>`) must not export it, or it could land in the entry chunk.
 */
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const read = (rel: string) => readFileSync(join(SRC, rel), 'utf8');

const PAGES = [
  {
    route: 'routes/_layout/search.tsx',
    module: 'features/search/pages/SearchPage',
    exported: 'SearchPage',
    barrel: 'features/search/index.ts',
  },
  {
    route: 'routes/_layout/assets/index.tsx',
    module: 'features/assets/pages/AssetsPage',
    exported: 'AssetsPage',
    barrel: 'features/assets/index.ts',
  },
  {
    route: 'routes/_layout/assets/$assetId.tsx',
    module: 'features/asset-detail/pages/AssetDetailRoutePage',
    exported: 'AssetDetailRoutePage',
    barrel: 'features/asset-detail/index.ts',
  },
  {
    route: 'routes/_layout/collections/index.tsx',
    module: 'features/collections/pages/AllCollectionsPage',
    exported: 'AllCollectionsPage',
    barrel: 'features/collections/index.ts',
  },
  {
    route: 'routes/_layout/metadata/entities.index.tsx',
    module: 'features/entities/pages/EntitiesPage',
    exported: 'EntitiesPage',
    barrel: 'features/entities/index.ts',
  },
];

describe.each(PAGES)('$exported', ({ route, module, exported, barrel }) => {
  it('is exported by its feature module', () => {
    expect(existsSync(join(SRC, `${module}.tsx`))).toBe(true);
    expect(read(`${module}.tsx`)).toMatch(new RegExp(`export function ${exported}\\b`));
  });

  it('is rendered by the route file, which keeps its Route export and is thin', () => {
    const source = read(route);
    expect(source).toContain(`from '@/${module}'`);
    expect(source).toMatch(/export const Route = createFileRoute\(/);
    expect(source).not.toMatch(new RegExp(`\\b(function|const|let|var|class)\\s+${exported}\\b`));
    expect(source.split('\n').length).toBeLessThan(180);
  });

  it('is not exported from the feature barrel', () => {
    expect(read(barrel)).not.toContain(module.split('/').slice(-2).join('/'));
    expect(read(barrel)).not.toMatch(/\/pages\b/);
    expect(read(barrel)).not.toMatch(new RegExp(`\\b${exported}\\b`));
  });

  it('does not import a route file', () => {
    // Any quoted path into routes/ (`from`, side-effect `import '...'`, `import('...')`, either quote).
    expect(read(`${module}.tsx`)).not.toMatch(
      /['"](?:@\/routes\/|(?:\.\.?\/)+(?:[^'"]*\/)?routes\/)/
    );
  });
});

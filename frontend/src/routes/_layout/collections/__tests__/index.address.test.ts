import { describe, expect, it } from 'vitest';
import { COLLECTIONS_LIST_PATH } from '@/features/collections/paths';
// The generated tree as text: importing the module itself would load every page in the app.
import routeTreeSource from '@/routeTree.gen.ts?raw';

/**
 * The collections list has one address: the section root. `/collections` used to match the
 * permission-gate layout and nothing under it, which painted an empty page, while the list
 * sat at `/collections/all`.
 */
describe('collections list address', () => {
  it('serves the list from the section root', () => {
    expect(COLLECTIONS_LIST_PATH).toBe('/collections');
    expect(routeTreeSource).toContain("id: '/_layout/collections/'");
    expect(routeTreeSource).toContain("fullPath: '/collections/'");
  });

  it('has no /collections/all route', () => {
    expect(routeTreeSource).not.toContain('/collections/all');
  });
});

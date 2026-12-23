/**
 * A registry of two fixed Spaces (`agents`, `console`) for the tests of the shell, so they do
 * not depend on which Spaces the build holds (the starter, Library and the examples come and go).
 * Use it through `vi.mock('../registry', async (original) => withFakeRegistry(await original()))`.
 */
import type { SpaceManifest } from '../types';

const manifest = (
  over: Partial<SpaceManifest> & Pick<SpaceManifest, 'id' | 'name'>
): SpaceManifest => ({
  icon: 'LayoutGrid',
  description: 'd',
  version: '1.0.0',
  entry: 'src/index.tsx',
  scopes: [],
  handles: [],
  example: false,
  accent: 'slate',
  tagline: '',
  ...over,
});

export const FAKE_MANIFESTS: Record<string, SpaceManifest> = {
  agents: manifest({
    id: 'agents',
    name: 'Agents',
    icon: 'MessagesSquare',
    accent: 'violet',
    tagline: 'Ask, find and act in chat',
  }),
  console: manifest({
    id: 'console',
    name: 'Console',
    icon: 'LayoutDashboard',
    accent: 'slate',
    tagline: 'Manage assets and settings',
  }),
};

export function withFakeRegistry<T extends { createSpaceRegistry: (...a: never[]) => unknown }>(
  actual: T
): T & { spaceRegistry: unknown } {
  const create = actual.createSpaceRegistry as unknown as (
    entries: Record<string, () => Promise<unknown>>,
    manifests: Record<string, () => Promise<unknown>>
  ) => unknown;
  const entries = Object.fromEntries(
    Object.keys(FAKE_MANIFESTS).map((id) => [
      `/src/spaces/${id}/src/index.tsx`,
      async () => ({ default: () => null }),
    ])
  );
  const manifests = Object.fromEntries(
    Object.entries(FAKE_MANIFESTS).map(([id, m]) => [
      `/src/spaces/${id}/space-manifest.json`,
      async () => m,
    ])
  );
  return { ...actual, spaceRegistry: create(entries, manifests) };
}

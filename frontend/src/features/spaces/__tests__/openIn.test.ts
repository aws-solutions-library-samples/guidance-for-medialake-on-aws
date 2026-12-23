/**
 * `openIn(spaceId, resource)`: the named Space when the user can open it and it handles the
 * kind, otherwise where the resolver sends a root link; never a Space the user may not open.
 */
import { QueryClient } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { bindOpenIn, openIn } from '../openIn';
import { createSpaceRegistry } from '../registry';
import type { SpaceManifest } from '../types';

const manifest = (
  id: string,
  route: string,
  kind: 'asset' | 'collection' = 'asset'
): SpaceManifest => ({
  id,
  name: id,
  icon: 'Sparkles',
  description: 'd',
  version: '1.0.0',
  entry: 'src/index.tsx',
  scopes: [],
  handles: [{ kind, route }],
  example: false,
  accent: 'teal',
  tagline: '',
});

const manifests = [
  manifest('library', '/s/library/assets/$assetId'),
  manifest('console', '/assets/$assetId'),
  manifest('photos', '/s/photos/a/$assetId'),
  manifest('docs', '/s/docs/c/$collectionId', 'collection'),
];
const registry = createSpaceRegistry(
  Object.fromEntries(
    manifests.map((m) => [
      `/src/spaces/${m.id}/src/index.tsx`,
      async () => ({ default: () => null }),
    ])
  ),
  Object.fromEntries(
    manifests.map((m) => [`/src/spaces/${m.id}/space-manifest.json`, async () => m])
  )
);

let unbind: (() => void) | undefined;
function bind(scopes: string[], lastUsed?: string) {
  const navigate = vi.fn();
  const queryClient = new QueryClient();
  if (lastUsed) {
    queryClient.setQueryData(['space-preferences', 'item', 'shell', 'last-space'], {
      exists: true,
      value: lastUsed,
    });
  }
  unbind = bindOpenIn({ navigate, scopes, registry, queryClient });
  return navigate;
}
afterEach(() => unbind?.());

const asset = { kind: 'asset', id: 'a1' } as const;

describe('openIn', () => {
  it('opens the resource in the named Space', async () => {
    const navigate = bind(['spaces.library:open', 'spaces.photos:open']);
    await expect(openIn('photos', asset)).resolves.toBe(true);
    expect(navigate).toHaveBeenCalledWith('/s/photos/a/a1');
  });

  it('"Open in Library" from a user who holds Library', async () => {
    const navigate = bind(['spaces.library:open', 'spaces.console:open'], 'console');
    await openIn('library', asset);
    expect(navigate).toHaveBeenCalledWith('/s/library/assets/a1');
  });

  it('a Space the user cannot open resolves like a root link (last used first)', async () => {
    const navigate = bind(['spaces.console:open', 'spaces.library:open'], 'console');
    await openIn('photos', asset);
    expect(navigate).toHaveBeenCalledWith('/assets/a1');
  });

  it('a Space that does not handle the kind resolves like a root link', async () => {
    const navigate = bind(['spaces.library:open', 'spaces.docs:open']);
    await openIn('docs', asset);
    expect(navigate).toHaveBeenCalledWith('/s/library/assets/a1');
  });

  it('an id that needs encoding is encoded', async () => {
    const navigate = bind(['spaces.library:open']);
    await openIn('library', { kind: 'asset', id: 'a/b c' });
    expect(navigate).toHaveBeenCalledWith('/s/library/assets/a%2Fb%20c');
  });

  it('a user who can open nothing that handles it: false, no navigation', async () => {
    const navigate = bind(['spaces.docs:open']);
    await expect(openIn('library', asset)).resolves.toBe(false);
    expect(navigate).not.toHaveBeenCalled();
  });

  it('a wildcard holder opens the named Space', async () => {
    const navigate = bind(['*:*']);
    await openIn('photos', asset);
    expect(navigate).toHaveBeenCalledWith('/s/photos/a/a1');
  });

  it.each(['', '   ', '.', '..'])('an id of %j navigates nowhere', async (id) => {
    const navigate = bind(['*:*']);
    await expect(openIn('library', { kind: 'asset', id })).resolves.toBe(false);
    expect(navigate).not.toHaveBeenCalled();
  });

  it.each(['...', '.a', 'a.b', 'a/..', '%2e%2e'])(
    'the id %j is a name, and is encoded',
    async (id) => {
      const navigate = bind(['spaces.library:open']);
      await expect(openIn('library', { kind: 'asset', id })).resolves.toBe(true);
      const href = navigate.mock.calls[0][0] as string;
      expect(href.startsWith('/s/library/assets/')).toBe(true);
      expect(href.slice('/s/library/assets/'.length)).not.toContain('/');
    }
  );

  it('throws outside the shell', async () => {
    await expect(openIn('library', asset)).rejects.toThrow(/only available inside the shell/);
  });

  it('is unbound again after the shell unmounts', async () => {
    bind(['*:*']);
    unbind?.();
    await expect(openIn('library', asset)).rejects.toThrow();
  });
});

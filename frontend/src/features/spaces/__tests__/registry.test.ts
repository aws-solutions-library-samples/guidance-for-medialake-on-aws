/**
 * The Space registry: lazy imports over the generated copy, keyed by Space id.
 *
 * `createSpaceRegistry` takes the two glob tables, so every case here runs on fakes. The
 * real tables come from `import.meta.glob` (see `registry.ts`).
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it, vi } from 'vitest';
import { MANIFEST_KEYS, type SpaceManifest } from '../types';
import { createSpaceRegistry, spaceIdFromEntryPath } from '../registry';

const HERE = dirname(fileURLToPath(import.meta.url));

const manifest = (id: string): SpaceManifest => ({
  id,
  name: id,
  icon: 'Sparkles',
  description: 'd',
  version: '1.0.0',
  entry: 'src/index.tsx',
  scopes: [],
  handles: [],
  example: false,
  accent: 'teal',
  tagline: 't',
});

const entry = (id: string) => `/src/spaces/${id}/src/index.tsx`;
const manifestPath = (id: string) => `/src/spaces/${id}/space-manifest.json`;
const okModule = async () => ({ default: () => null });

function registryOf(ids: string[], importer: () => Promise<unknown> = okModule) {
  return createSpaceRegistry(
    Object.fromEntries(ids.map((id) => [entry(id), importer])) as never,
    Object.fromEntries(ids.map((id) => [manifestPath(id), async () => manifest(id)])) as never
  );
}

describe('createSpaceRegistry', () => {
  it('lists ids in sorted order, from the glob keys alone', () => {
    const registry = registryOf(['library', 'agents', 'console']);
    expect(registry.ids()).toEqual(['agents', 'console', 'library']);
    expect(registry.has('agents')).toBe(true);
  });

  it('does not import anything until a Space is loaded', async () => {
    const importer = vi.fn(okModule);
    const registry = registryOf(['agents'], importer);
    expect(registry.ids()).toEqual(['agents']);
    expect(importer).not.toHaveBeenCalled();
    await registry.load('agents');
    expect(importer).toHaveBeenCalledTimes(1);
  });

  it('loads the manifest and the root component together', async () => {
    const Root = () => null;
    const registry = registryOf(['agents'], async () => ({ default: Root }));
    const loaded = await registry.load('agents');
    expect(loaded.manifest.id).toBe('agents');
    expect(loaded.Component).toBe(Root);
  });

  it('reads the full-height export of the entry module, true only for exactly true', async () => {
    const Root = () => null;
    const plain = await registryOf(['agents'], async () => ({ default: Root })).load('agents');
    const full = await registryOf(['agents'], async () => ({
      default: Root,
      fullHeight: true,
    })).load('agents');
    const odd = await registryOf(['agents'], async () => ({
      default: Root,
      fullHeight: 'yes',
    })).load('agents');
    expect([plain.fullHeight, full.fullHeight, odd.fullHeight]).toEqual([false, true, false]);
  });

  it('knows nothing of an unknown id, a wrong-case id, or an id shaped like a path', () => {
    const registry = registryOf(['agents']);
    for (const id of [
      'nope',
      'Agents',
      'AGENTS',
      'agents ',
      '../agents',
      'agents/x',
      'agents.x',
      '%61gents',
      '',
    ]) {
      expect(registry.has(id), id).toBe(false);
    }
  });

  it('rejects loading an unknown id', async () => {
    await expect(registryOf(['agents']).load('nope')).rejects.toThrow(/unknown Space/);
  });

  it('passes a failed import through, so the error boundary can catch it', async () => {
    const registry = registryOf(['agents'], async () => {
      throw new Error('boom at import');
    });
    await expect(registry.load('agents')).rejects.toThrow('boom at import');
  });

  it('refuses a module with no default export', async () => {
    const registry = registryOf(['agents'], async () => ({}));
    await expect(registry.load('agents')).rejects.toThrow(/default export/);
  });

  it('ignores an entry that has no manifest, and a manifest that has no entry', () => {
    const registry = createSpaceRegistry(
      { [entry('a1')]: okModule } as never,
      { [manifestPath('b1')]: async () => manifest('b1') } as never
    );
    expect(registry.ids()).toEqual([]);
  });

  it('ignores a glob key that is not a Space entry', () => {
    const registry = createSpaceRegistry(
      { '/src/spaces/xx/src/deep/index.tsx': okModule } as never,
      { '/src/spaces/xx/space-manifest.json': async () => manifest('xx') } as never
    );
    expect(registry.ids()).toEqual([]);
  });

  it('refuses a manifest whose id differs from its folder', async () => {
    const registry = createSpaceRegistry(
      { [entry('agents')]: okModule } as never,
      { [manifestPath('agents')]: async () => manifest('other') } as never
    );
    await expect(registry.load('agents')).rejects.toThrow(/manifest id/);
  });

  it('with an empty copy (no Spaces) has no ids', () => {
    expect(createSpaceRegistry({}, {}).ids()).toEqual([]);
  });
});

describe('Space strings in the registry', () => {
  const localePath = (id: string, lang: string) => `/src/spaces/${id}/locales/${lang}.json`;

  function withLocales(locales: Record<string, () => Promise<unknown>>) {
    return createSpaceRegistry(
      { [entry('agents')]: okModule } as never,
      { [manifestPath('agents')]: async () => manifest('agents') } as never,
      locales as never
    );
  }

  it('loads a Space with the language files of its own folder only', async () => {
    const registry = withLocales({
      [localePath('agents', 'en')]: async () => ({ A: { B: 'one' } }),
      [localePath('agents', 'fr')]: async () => ({ A: { B: 'un' } }),
      [localePath('other', 'en')]: async () => ({ A: { B: 'not mine' } }),
    });
    const loaded = await registry.load('agents');
    expect(loaded.locales).toEqual({ en: { A: { B: 'one' } }, fr: { A: { B: 'un' } } });
  });

  it('gives a Space with no language file none, even when another Space has some', async () => {
    const registry = createSpaceRegistry(
      { [entry('agents')]: okModule, [entry('library')]: okModule } as never,
      {
        [manifestPath('agents')]: async () => manifest('agents'),
        [manifestPath('library')]: async () => manifest('library'),
      } as never,
      { [localePath('library', 'en')]: async () => ({ A: { B: 'library only' } }) } as never
    );
    expect((await registry.load('agents')).locales).toEqual({});
    expect((await registry.load('library')).locales).toEqual({ en: { A: { B: 'library only' } } });
  });

  it('imports no language file until the Space is loaded', async () => {
    const importer = vi.fn(async () => ({ A: { B: 'x' } }));
    const registry = withLocales({ [localePath('agents', 'en')]: importer });
    expect(registry.ids()).toEqual(['agents']);
    expect(importer).not.toHaveBeenCalled();
    await registry.load('agents');
    expect(importer).toHaveBeenCalledTimes(1);
  });

  it('loads a Space with no strings, and ignores a file that is not a language code', async () => {
    const registry = withLocales({ [localePath('agents', 'Not A Lang')]: async () => ({}) });
    expect((await registry.load('agents')).locales).toEqual({});
    expect((await registryOf(['agents']).load('agents')).locales).toEqual({});
  });

  it('passes a failed language file through, so the error boundary can catch it', async () => {
    const registry = withLocales({
      [localePath('agents', 'en')]: async () => {
        throw new Error('bad strings');
      },
    });
    await expect(registry.load('agents')).rejects.toThrow('bad strings');
  });
});

describe('spaceIdFromEntryPath', () => {
  it('reads the id from the entry path and nothing else', () => {
    expect(spaceIdFromEntryPath('/src/spaces/feed-triage/src/index.tsx')).toBe('feed-triage');
    expect(spaceIdFromEntryPath('/src/spaces/Feed/src/index.tsx')).toBeNull();
    expect(spaceIdFromEntryPath('/src/spaces/a/b/src/index.tsx')).toBeNull();
    expect(spaceIdFromEntryPath('/src/other/aa/src/index.tsx')).toBeNull();
  });
});

describe('the manifest type follows the generated schema', () => {
  it('names exactly the fields of the committed schema', () => {
    const schema = JSON.parse(
      readFileSync(
        join(HERE, '../../../../../extensions/spaces/space-manifest.schema.json'),
        'utf8'
      )
    );
    expect([...MANIFEST_KEYS].sort()).toEqual(Object.keys(schema.properties).sort());
  });
});

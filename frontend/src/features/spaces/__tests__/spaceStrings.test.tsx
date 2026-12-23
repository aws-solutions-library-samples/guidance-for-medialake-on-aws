/**
 * Strings of a Space: registered under the Space's own namespace when it loads, read through
 * `useSpaceT()`, and switched with the app's language.
 */
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n/i18n';
import { createSpaceRegistry } from '../registry';
import { SpaceContext, type SpaceContextValue } from '../context';
import { loadOnce, resetSpaceLoads } from '../spaceLoads';
import { registerSpaceStrings, spaceNamespace } from '../strings';
import { useSpaceT } from '../useSpaceT';
import type { SpaceManifest } from '../types';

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

function Probe({ keyName }: { keyName: string }) {
  const t = useSpaceT();
  return <p>{t(keyName)}</p>;
}

function inSpace(id: string, keyName: string) {
  const value: SpaceContextValue = {
    id,
    manifest: manifest(id),
    subpath: '',
    missingScopes: [],
    navigate: () => {},
  };
  return (
    <SpaceContext.Provider value={value}>
      <Probe keyName={keyName} />
    </SpaceContext.Provider>
  );
}

beforeEach(async () => {
  resetSpaceLoads();
  await i18n.changeLanguage('en');
});

afterEach(async () => {
  for (const lang of ['en', 'fr']) i18n.removeResourceBundle(lang, spaceNamespace('demo'));
  await i18n.changeLanguage('en');
});

describe('registerSpaceStrings', () => {
  it('adds one namespace per Space, holding each language file', () => {
    registerSpaceStrings('demo', {
      en: { HELLO: { WORLD: 'Hello' } },
      fr: { HELLO: { WORLD: 'Bonjour' } },
    });
    expect(i18n.getResource('en', 'space-demo', 'HELLO.WORLD')).toBe('Hello');
    expect(i18n.getResource('fr', 'space-demo', 'HELLO.WORLD')).toBe('Bonjour');
  });

  it('keeps one Space out of another and out of the shell namespaces', () => {
    registerSpaceStrings('demo', { en: { SPACES: { LOADING: 'mine' } } });
    expect(i18n.getResource('en', 'common', 'SPACES.LOADING')).not.toBe('mine');
    expect(i18n.getResource('en', 'space-other', 'SPACES.LOADING')).toBeUndefined();
  });

  it('is safe to call twice', () => {
    registerSpaceStrings('demo', { en: { A: { B: 'x' } } });
    registerSpaceStrings('demo', { en: { A: { B: 'x' } } });
    expect(i18n.getResource('en', 'space-demo', 'A.B')).toBe('x');
  });
});

describe('useSpaceT', () => {
  it('reads the strings of the active Space', () => {
    registerSpaceStrings('demo', { en: { HELLO: { WORLD: 'Hello' } } });
    render(inSpace('demo', 'HELLO.WORLD'));
    expect(screen.getByText('Hello')).toBeInTheDocument();
  });

  it('follows the language of the app', async () => {
    registerSpaceStrings('demo', {
      en: { HELLO: { WORLD: 'Hello' } },
      fr: { HELLO: { WORLD: 'Bonjour' } },
    });
    render(inSpace('demo', 'HELLO.WORLD'));
    await act(() => i18n.changeLanguage('fr'));
    expect(screen.getByText('Bonjour')).toBeInTheDocument();
  });

  it('falls back to English for a key the language file lacks', async () => {
    registerSpaceStrings('demo', { en: { HELLO: { WORLD: 'Hello' } }, fr: {} });
    await i18n.changeLanguage('fr');
    render(inSpace('demo', 'HELLO.WORLD'));
    expect(screen.getByText('Hello')).toBeInTheDocument();
  });

  it('throws outside a Space, like useSpace', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(() => render(<Probe keyName="A.B" />)).toThrow(/only available inside a Space/);
    spy.mockRestore();
  });
});

describe('loading a Space registers its strings', () => {
  it('has them in place before the Space renders', async () => {
    const registry = createSpaceRegistry(
      { '/src/spaces/demo/src/index.tsx': async () => ({ default: () => null }) } as never,
      { '/src/spaces/demo/space-manifest.json': async () => manifest('demo') } as never,
      {
        '/src/spaces/demo/locales/en.json': async () => ({ HELLO: { WORLD: 'Hello' } }),
        '/src/spaces/demo/locales/fr.json': async () => ({ HELLO: { WORLD: 'Bonjour' } }),
      } as never
    );
    expect(i18n.getResource('fr', 'space-demo', 'HELLO.WORLD')).toBeUndefined();
    await loadOnce(registry, 'demo');
    expect(i18n.getResource('fr', 'space-demo', 'HELLO.WORLD')).toBe('Bonjour');
  });
});

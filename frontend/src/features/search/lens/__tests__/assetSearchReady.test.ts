/**
 * assetSearchReady — the asset rail's request must not run before its inputs exist.
 *
 * Found live (test deployment, `/search?q=harbour`): the results query ran once unscoped while
 * capabilities were loading, then again scoped to the asset rail's kinds once they arrived
 * (then a `content.documentKind` pin; now the request's `types`). The
 * first `POST /search` — the most expensive read in the product — was abandoned
 * (0 observers in the query cache) on every search-page load.
 */
import { describe, expect, it } from 'vitest';
import { assetSearchReady, resolveScope } from '../resolveScope';
import type { SearchCapabilities } from '../../types';

const withEntities = {
  scope: {
    available: ['all', 'assets', 'entities'],
    userSelectable: true,
    defaultScope: 'all',
  },
} as unknown as SearchCapabilities;
const withoutEntities = {
  scope: { available: ['all', 'assets'] },
} as unknown as SearchCapabilities;

const scopeFor = (capabilities: SearchCapabilities | undefined, hasEntityTokens = false) =>
  resolveScope({ urlScope: undefined, capabilities, hasEntityTokens });

describe('assetSearchReady', () => {
  it('waits while capabilities are loading (they decide the request pinning)', () => {
    expect(
      assetSearchReady({
        capabilitiesSettled: false,
        resolved: scopeFor(undefined),
        query: 'harbour',
        entityCatalogSettled: true,
      })
    ).toBe(false);
  });

  it('runs once capabilities have loaded', () => {
    expect(
      assetSearchReady({
        capabilitiesSettled: true,
        resolved: scopeFor(withEntities),
        query: 'harbour',
        entityCatalogSettled: false,
      })
    ).toBe(true);
  });

  it('runs when capabilities failed — a missing profile must not hide results forever', () => {
    expect(
      assetSearchReady({
        capabilitiesSettled: true,
        resolved: scopeFor(undefined),
        query: 'harbour',
        entityCatalogSettled: false,
      })
    ).toBe(true);
  });

  it('never runs under the entities scope', () => {
    expect(
      assetSearchReady({
        capabilitiesSettled: true,
        resolved: scopeFor(withEntities, true),
        query: '#person',
        entityCatalogSettled: true,
      })
    ).toBe(false);
  });

  it('waits for the entity catalog when the query carries # tokens it compiles', () => {
    const resolved = resolveScope({
      urlScope: 'assets',
      capabilities: withEntities,
      hasEntityTokens: false,
    });
    const args = { capabilitiesSettled: true, resolved, query: 'interview #person' };
    expect(assetSearchReady({ ...args, entityCatalogSettled: false })).toBe(false);
    expect(assetSearchReady({ ...args, entityCatalogSettled: true })).toBe(true);
  });

  it('waits for the entity catalog when the query carries @ tokens too', () => {
    // `@topic` is an entity selection only once the catalog says `topic` is a type; firing
    // before that sent one media request with the token as literal text.
    const resolved = resolveScope({
      urlScope: 'assets',
      capabilities: withEntities,
      hasEntityTokens: false,
    });
    const args = { capabilitiesSettled: true, resolved, query: '@topic election' };
    expect(assetSearchReady({ ...args, entityCatalogSettled: false })).toBe(false);
    expect(assetSearchReady({ ...args, entityCatalogSettled: true })).toBe(true);
  });

  it('does not wait for an entity catalog the profile does not have', () => {
    expect(
      assetSearchReady({
        capabilitiesSettled: true,
        resolved: scopeFor(withoutEntities),
        query: 'interview #person',
        entityCatalogSettled: false,
      })
    ).toBe(true);
  });
});

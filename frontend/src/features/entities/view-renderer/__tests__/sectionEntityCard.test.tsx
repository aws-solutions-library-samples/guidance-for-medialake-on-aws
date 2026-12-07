/**
 * `SectionEntityCard` — the ONE card a section draws for an entity.
 *
 * The point of the component is that no section decides any of this for itself, so the tests
 * are about what it guarantees to every caller: the list's card, the page's detail toggle,
 * and the cued poster.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { SectionEntityCard } from '../SectionEntityCard';
import { ancestorCardModel } from '../relationships/relationshipSectionModel';
import type { EntityIdentity } from '../identity';

const IDENTITY: EntityIdentity = {
  slug: 'person',
  label: 'Person',
  icon: 'user',
  isKnown: true,
  presentation: null,
  sourceSchemaId: null,
} as EntityIdentity;

const MODEL = ancestorCardModel(
  { entityId: 'e1', entityTypeId: 'person', label: 'Marianne Delcour' },
  IDENTITY
);

describe('SectionEntityCard', () => {
  it('draws the list card, so an entity looks the same wherever you meet it', () => {
    render(<SectionEntityCard model={MODEL} identity={IDENTITY} />);

    expect(screen.getByTestId('entity-presentation-card')).toBeInTheDocument();
    expect(screen.getByTestId('entity-presentation-card-title')).toHaveTextContent(
      'Marianne Delcour'
    );
  });

  it('renders with NO QueryClient and no CardConfigProvider', () => {
    // Both are real constraints, not incidental: the card is deliberately provider-free
    // (identity is passed in), and a section that wrapped it in a config provider is exactly
    // the divergence this component removed.
    expect(() => render(<SectionEntityCard model={MODEL} identity={IDENTITY} />)).not.toThrow();
  });

  it('passes a cued poster through to the media', () => {
    render(
      <SectionEntityCard
        model={{ ...MODEL, art: { kind: 'video', assetId: 'a1' } }}
        identity={IDENTITY}
        cuedPosterUrl="https://example.test/frame_.0000044.jpg"
      />
    );

    const img = screen.getByTestId('entity-presentation-card').querySelector('img');
    expect(img?.getAttribute('src')).toContain('frame_.0000044.jpg');
  });
});

describe('ancestorCardModel', () => {
  it('states that the chain carries no thumbnail, so the card is a monogram', () => {
    expect(MODEL.thumbnail).toBeNull();
    expect(MODEL.monogram).toBeTruthy();
  });

  it('survives a tombstoned node with no id', () => {
    const model = ancestorCardModel(
      { entityId: null, entityTypeId: null, label: 'Gone' },
      IDENTITY
    );

    expect(model.id).toBe('');
    expect(model.title).toBe('Gone');
  });
});

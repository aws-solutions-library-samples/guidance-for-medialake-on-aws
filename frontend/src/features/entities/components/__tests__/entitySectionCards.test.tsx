/**
 * `EntitySection` renders Presentation-Block cards.
 *
 * This is the seam the story actually changed: the section used to build `EntityCardData` and
 * render `EntityCard`, whose header came from a registry hardcoding six slugs. So the tests
 * that matter here are about the WIRING — that the section resolves each entity's type from the
 * catalog, hands the Block to the model, and renders one component for every type.
 *
 * Two wiring bugs this suite exists to catch, both of which would leave the card's own suite
 * green:
 *
 * * the section passing the WRONG type's Block to a card (a per-entity resolve that keys on the
 *   section instead of the entity, which is invisible until a section holds a mixed set — and
 *   the `__other__` bucket always does);
 * * the section resolving the catalog once PER CARD, which is dozens of subscriptions to one
 *   shared query.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const onEntityClick = vi.fn();

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}));
vi.mock('../../contexts', () => ({
  useEntityActionsContext: () => ({ onEntityClick }),
}));

/*
  The cued-poster resolver, counted like the catalog resolver below it and for the same
  reason: the poster frame is ONE filmstrip read per distinct asset for the whole page, so
  the section must call the hook once and reuse the function it returns. Mocked rather than
  provided because that hook reads through TanStack Query and this section is deliberately
  rendered without a `QueryClient` — the cards are presentational.
*/
const cuedPosterResolverCalls = { count: 0, arts: [] as unknown[] };
vi.mock('../../model/cuedPoster', () => ({
  useCuedPosterResolver: (arts: unknown[]) => {
    cuedPosterResolverCalls.count += 1;
    cuedPosterResolverCalls.arts = arts;
    return () => null;
  },
}));

// The catalog resolver, counted. The section must call it ONCE and reuse the function — not
// subscribe per card.
const resolverCalls = vi.hoisted(() => ({ count: 0 }));
vi.mock('../../view-renderer/identity', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../view-renderer/identity')>();
  return {
    ...actual,
    useEntityIdentityResolver: () => {
      resolverCalls.count += 1;
      return (slug: string | null | undefined) => {
        const key = slug ?? '';
        if (key === 'episode') {
          return {
            slug: 'episode',
            label: 'Episode',
            icon: 'film',
            isKnown: true,
            sourceSchemaId: null,
            presentation: { subtitleField: 'airDate', listColumns: ['episodeNumber', 'airDate'] },
          };
        }
        if (key === 'season') {
          return {
            slug: 'season',
            label: 'Season',
            icon: 'layers',
            isKnown: true,
            sourceSchemaId: null,
            presentation: { subtitleField: 'seasonNumber', listColumns: ['seasonNumber'] },
          };
        }
        return {
          slug: key,
          label: 'Entity',
          icon: 'heroicons:cube',
          isKnown: false,
          sourceSchemaId: null,
          presentation: null,
        };
      };
    },
  };
});

import type { Entity } from '../../types';
import { EntitySection } from '../EntitySection';

function entity(overrides: Partial<Entity> = {}): Entity {
  return {
    id: 'ent-1',
    entityTypeId: 'episode',
    name: 'The Reckoning',
    aliases: [],
    externalIds: {},
    metadata: { episodeNumber: '7', airDate: '2026-03-04', seasonNumber: '2' },
    status: 'active',
    assetCount: 0,
    relationshipCount: 0,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-02T00:00:00Z',
    ...overrides,
  } as Entity;
}

function renderSection(entities: Entity[]) {
  resolverCalls.count = 0;
  return render(
    <EntitySection
      typeDefinition={{ id: 'episode', name: 'Episodes', icon: 'film' }}
      entities={entities}
      isExpanded
      onToggle={vi.fn()}
    />
  );
}

describe('the section renders Presentation-Block cards', () => {
  it('renders one card per entity, from the Block', () => {
    renderSection([entity(), entity({ id: 'ent-2', name: 'Aftermath' })]);

    expect(screen.getAllByTestId('entity-presentation-card')).toHaveLength(2);
    /*
      The Block reaching the card is proved by its COLUMNS (`EntityCard` never populated
      `headerFields`, so before this story no card on this surface showed Block content at
      all). It is deliberately NOT proved by a subtitle: this type names `airDate` as both
      its `subtitleField` and a list column, and a card that rendered both would say
      "2026-03-04 / Air date 2026-03-04". The labelled row wins and the bare line is dropped.
    */
    expect(screen.getAllByTestId('entity-presentation-card-column-airDate')[0]).toHaveTextContent(
      '2026-03-04'
    );
    expect(screen.queryByTestId('entity-presentation-card-subtitle')).not.toBeInTheDocument();
  });

  it('renders the columns the TYPE named, in order', () => {
    renderSection([entity()]);

    expect(screen.getByTestId('entity-presentation-card-column-episodeNumber')).toHaveTextContent(
      '7'
    );
    expect(screen.getByTestId('entity-presentation-card-column-airDate')).toHaveTextContent(
      '2026-03-04'
    );
  });

  it('gives each entity ITS OWN type’s Block, not the section’s', () => {
    /*
      The wiring bug this suite exists for. A resolve keyed on the SECTION instead of on the
      entity looks correct in every homogeneous section and is wrong in every mixed one — and
      the surface's `__other__` bucket (entities whose slug is not in the catalog) is always
      mixed. Here a season sits in the episode section, and it must render the SEASON's
      Block — its own columns, not the episode's.
    */
    renderSection([entity(), entity({ id: 'ent-2', entityTypeId: 'season', name: 'Season 2' })]);

    /*
      The discriminator is each card's COLUMNS, not its subtitle: both fixture Blocks name
      their `subtitleField` as a list column too, so the card drops the duplicate bare line
      and the labelled row is the only place that value appears. Columns are the stronger
      probe anyway — they carry the field NAMES, so a section-keyed resolve shows up as the
      wrong labels rather than merely the wrong text.
    */
    const cards = screen.getAllByTestId('entity-presentation-card');
    expect(cards).toHaveLength(2);

    expect(
      cards[0].querySelector('[data-testid="entity-presentation-card-column-airDate"]')
    ).toHaveTextContent('2026-03-04');
    expect(
      cards[0].querySelector('[data-testid="entity-presentation-card-column-seasonNumber"]')
    ).toBeNull();

    expect(
      cards[1].querySelector('[data-testid="entity-presentation-card-column-seasonNumber"]')
    ).toHaveTextContent('2');
    expect(
      cards[1].querySelector('[data-testid="entity-presentation-card-column-airDate"]')
    ).toBeNull();

    // And the CHIP too, which is a separate prop from the model and was separately wrong: a
    // mutation passing the section's identity to every chip left the model-derived assertions
    // above green, because those come from the model.
    expect(
      screen.getAllByTestId('entity-presentation-card-type-chip').map((n) => n.textContent)
    ).toEqual(['Episode', 'Season']);
  });

  it('resolves the catalog ONCE for the whole section', () => {
    // Not once per card. A section can hold dozens, and `useEntityIdentity` per card would be
    // dozens of subscriptions to the same shared query.
    renderSection([entity(), entity({ id: 'ent-2' }), entity({ id: 'ent-3' })]);

    expect(resolverCalls.count).toBe(1);
  });

  it('shows an unknown type’s card without a Block rather than hiding it', () => {
    // A type the catalog does not hold still gets a card: title, identity chip, no columns.
    // The old registry's `DefaultHeader` was the same outcome reached by a different route —
    // the difference is that now a type WITH a Block is no longer treated the same way.
    renderSection([entity({ id: 'ent-9', entityTypeId: 'mystery', name: 'Unnamed' })]);

    expect(screen.getByTestId('entity-presentation-card-title')).toHaveTextContent('Unnamed');
    expect(screen.queryByTestId('entity-presentation-card-columns')).not.toBeInTheDocument();
  });

  it('opens the entity the card was built from', async () => {
    // The card's click-through, through the section's own handler rather than a copy.
    const user = userEvent.setup();
    renderSection([entity(), entity({ id: 'ent-2', name: 'Aftermath' })]);

    await user.click(screen.getAllByRole('article')[1]);

    expect(onEntityClick).toHaveBeenCalledWith(expect.objectContaining({ id: 'ent-2' }));
  });
});

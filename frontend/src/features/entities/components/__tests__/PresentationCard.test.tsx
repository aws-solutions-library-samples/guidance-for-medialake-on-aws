/**
 * The one-card-for-every-type component.
 *
 * The AC's load-bearing claim is *"cards for different types render visibly differently with
 * **no per-type card code**"*, and the two halves need different tests:
 *
 * * **visibly differently** — the identity tint/gradient/chip vary by slug. Asserted through
 *   the attributes the identity module publishes (`data-identity-slug`, `data-identity-slot`,
 *   `data-key-art-state`) rather than through colours, because jsdom computes no styles and a
 *   `toHaveClass` on a literal would pin a string, not a paint. The colours themselves are
 *   covered by `config/__tests__/contrast-audit.test.ts`, which measures all eight hues.
 * * **no per-type card code** — the same component, given two slugs and identical content,
 *   renders identical CONTENT. There is no branch here naming a slug, and that is checkable.
 *
 * Plus the three rules a card can silently get wrong: a missing thumbnail is the monogram and
 * never a broken image; a missing summary value keeps its slot; and an absent subtitle is an
 * absent ELEMENT.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

import type { EntityCardModel } from '../../model/entityCard';
import type { EntityIdentity } from '../../view-renderer/identity';
import { PresentationCard, ENTITY_CARD_ASPECT } from '../PresentationCard';

function identity(overrides: Partial<EntityIdentity> = {}): EntityIdentity {
  return {
    slug: 'episode',
    label: 'Episode',
    icon: 'film',
    isKnown: true,
    presentation: null,
    sourceSchemaId: null,
    ...overrides,
  } as EntityIdentity;
}

function model(overrides: Partial<EntityCardModel> = {}): EntityCardModel {
  return {
    // Required on the model since identity landed on the card. `null` is the
    // no-identity-model case, which is what every fixture in this file is.
    verification: null,
    id: 'ent-1',
    typeSlug: 'episode',
    title: 'The Reckoning',
    subtitle: '2026-03-04',
    thumbnail: null,
    // Image art is the documented default; playable art has its own tests.
    art: { kind: 'image', assetId: null },
    monogram: 'TR',
    columns: [
      { id: 'episodeNumber', label: 'Episode number', value: '7' },
      { id: 'airDate', label: 'Air date', value: '2026-03-04' },
      { id: 'venue', label: 'Venue', value: null },
    ],
    ...overrides,
  };
}

describe('what the card shows', () => {
  it('renders the title, the subtitle and the type chip', () => {
    render(<PresentationCard model={model()} identity={identity()} />);

    expect(screen.getByTestId('entity-presentation-card-title')).toHaveTextContent('The Reckoning');
    expect(screen.getByTestId('entity-presentation-card-subtitle')).toHaveTextContent('2026-03-04');
    expect(screen.getByTestId('entity-presentation-card-type-chip')).toHaveTextContent('Episode');
  });

  it('renders NO subtitle element when there is no subtitle', () => {
    // `null` and `''` are different instructions. An empty element is a blank line that
    // pushes every sibling's columns out of alignment down the grid.
    render(<PresentationCard model={model({ subtitle: null })} identity={identity()} />);

    expect(screen.queryByTestId('entity-presentation-card-subtitle')).not.toBeInTheDocument();
  });

  it('renders the description clamped to four lines with the full text in title', () => {
    const summary =
      'The Finance Minister defended the spring statement. She said borrowing would fall by ' +
      'two billion next year. She rejected calls for a windfall tax.';
    render(<PresentationCard model={model({ description: summary })} identity={identity()} />);

    const description = screen.getByTestId('entity-presentation-card-description');
    expect(description).toHaveTextContent(summary);
    expect(description).toHaveTextContent('entities:CARD.DESCRIPTION');
    expect(description).toHaveAttribute('title', summary);
    expect(description).toHaveClass('line-clamp-4');
  });

  it('renders NO description element when there is none', () => {
    render(<PresentationCard model={model({ description: null })} identity={identity()} />);
    expect(screen.queryByTestId('entity-presentation-card-description')).not.toBeInTheDocument();

    render(<PresentationCard model={model()} identity={identity()} data-testid="no-description" />);
    expect(screen.queryByTestId('no-description-description')).not.toBeInTheDocument();
  });

  it('names the card by title AND type for assistive tech', () => {
    /*
      A grid read as a list of bare titles gives a screen-reader user no way to tell an
      Episode from the Season above it — which is exactly the distinction the tint conveys
      visually. `CardRoot` puts the label on a `role="article"`.
    */
    render(<PresentationCard model={model()} identity={identity()} />);

    expect(screen.getByRole('article', { name: 'The Reckoning, Episode' })).toBeInTheDocument();
  });

  it('opens the entity when pressed', async () => {
    const onPress = vi.fn();
    const user = userEvent.setup();
    render(<PresentationCard model={model()} identity={identity()} onPress={onPress} />);

    await user.click(screen.getByRole('article'));

    expect(onPress).toHaveBeenCalledTimes(1);
  });
});

describe('the cued poster', () => {
  /*
    An entity whose art stands for a MOMENT inside a longer file shows the frame at that
    moment. The host resolves it (one filmstrip read per distinct asset for a page) and
    hands it down, because this card is deliberately renderable without a `QueryClient`.
  */
  it('renders the cued frame instead of the asset thumbnail', () => {
    render(
      <PresentationCard
        model={model({ thumbnail: 'https://cdn.example/asset-opening-shot.jpg' })}
        identity={identity()}
        cuedPosterUrl="https://cdn.example/frame-at-569.jpg"
      />
    );

    expect(screen.getByTestId('entity-presentation-card-media-image')).toHaveAttribute(
      'src',
      'https://cdn.example/frame-at-569.jpg'
    );
  });

  it('falls back to the asset thumbnail when there is no cued frame', () => {
    render(
      <PresentationCard
        model={model({ thumbnail: 'https://cdn.example/asset-opening-shot.jpg' })}
        identity={identity()}
        cuedPosterUrl={null}
      />
    );

    expect(screen.getByTestId('entity-presentation-card-media-image')).toHaveAttribute(
      'src',
      'https://cdn.example/asset-opening-shot.jpg'
    );
  });
});

describe('the identity fallback — never a broken image', () => {
  it('renders the monogram when no thumbnail resolved', () => {
    // The ORDINARY case: `GET /entities` emits no thumbnail at all today.
    render(<PresentationCard model={model({ thumbnail: null })} identity={identity()} />);

    const media = screen.getByTestId('entity-presentation-card-media');
    expect(media).toHaveAttribute('data-key-art-state', 'monogram');
    expect(screen.getByTestId('entity-presentation-card-media-monogram')).toHaveTextContent('TR');
  });

  it('renders the image when one resolved', () => {
    render(
      <PresentationCard
        model={model({ thumbnail: 'https://cdn.example/still.jpg' })}
        identity={identity()}
      />
    );

    const media = screen.getByTestId('entity-presentation-card-media');
    expect(media).toHaveAttribute('data-key-art-state', 'image');
    expect(screen.getByTestId('entity-presentation-card-media-image')).toHaveAttribute(
      'alt',
      'The Reckoning'
    );
  });

  it('falls back to the monogram when the image FAILS to load', async () => {
    /*
      This is the AC's "never a broken image" in its literal form: a URL that resolves from the
      Block but 404s at the CDN. Reused from `KeyArt` rather than re-implemented, and asserted
      here because a card is where a broken image is most visible — a grid of them.
    */
    render(
      <PresentationCard
        model={model({ thumbnail: 'https://cdn.example/gone.jpg' })}
        identity={identity()}
      />
    );
    const image = screen.getByTestId('entity-presentation-card-media-image');

    const { fireEvent } = await import('@testing-library/react');
    fireEvent.error(image);

    expect(screen.getByTestId('entity-presentation-card-media')).toHaveAttribute(
      'data-key-art-state',
      'monogram'
    );
  });

  it('does not offer to CHANGE the key art from a grid cell', () => {
    // A card is a read surface whose press handler navigates away; a write affordance inside
    // one is a click that could mean two things.
    render(<PresentationCard model={model()} identity={identity()} />);

    // The test ID, not an accessible-name regex: `t` is mocked as a key echo here, so the
    // chip's name is `VIEW_RENDERER.CHANGE_KEY_ART` and a `/key art/i` match never fired —
    // the row passed against a card that DID render the chip, which a mutation caught.
    expect(screen.queryByTestId('entity-presentation-card-media-change')).not.toBeInTheDocument();
  });
});

describe('the summary columns', () => {
  it('renders each column as a term/value pair', () => {
    render(<PresentationCard model={model()} identity={identity()} />);

    expect(screen.getByTestId('entity-presentation-card-column-episodeNumber')).toHaveTextContent(
      '7'
    );
    expect(screen.getByText('Episode number')).toBeInTheDocument();
  });

  it('keeps a MISSING value’s slot and marks it empty', () => {
    /*
      The slot belongs to the TYPE, not the entity. Collapsing it would make two entities of
      one type show different columns and the grid would stop being scannable — see
      `model/entityCard.ts`. The dash is visible; `data-column-empty` is what a test and a
      future filter can read; the `aria-label` is what a screen reader says instead of
      announcing "em dash".
    */
    render(<PresentationCard model={model()} identity={identity()} />);

    const empty = screen.getByTestId('entity-presentation-card-column-venue');
    expect(empty).toHaveAttribute('data-column-empty', 'true');
    expect(empty).toHaveTextContent('—');
    // `sr-only` TEXT, not an `aria-label`. A `dd` is a generic element with no role, and
    // `aria-label` on one is not reliably exposed — so the first version of this was silent
    // and the dash was read instead. The repo's precedent for the same problem is sr-only
    // text (`LazySection.tsx:170`).
    expect(empty).not.toHaveAttribute('aria-label');
    expect(empty.querySelector('.sr-only')).toHaveTextContent('CARD.COLUMN_EMPTY:Venue');
    expect(empty.querySelector('[aria-hidden="true"]')).toHaveTextContent('—');
  });

  it('renders NO column block when the type named none', () => {
    render(<PresentationCard model={model({ columns: [] })} identity={identity()} />);

    expect(screen.queryByTestId('entity-presentation-card-columns')).not.toBeInTheDocument();
  });

  it('renders the columns in the model’s order', () => {
    const { container } = render(<PresentationCard model={model()} identity={identity()} />);

    const terms = [...container.querySelectorAll('dt')].map((node) => node.textContent);
    expect(terms).toEqual(['Episode number', 'Air date', 'Venue']);
  });
});

describe('surface-specific card context', () => {
  it('hides only empty selected rows when the appearance preference is on', () => {
    render(<PresentationCard model={model()} identity={identity()} hideEmptyMetadataFields />);

    expect(screen.getByTestId('entity-presentation-card-column-episodeNumber')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-presentation-card-column-venue')).not.toBeInTheDocument();
  });

  it('omits the visible type chip for a grouped card but keeps type in its accessible name', () => {
    render(<PresentationCard model={model()} identity={identity()} showTypeChip={false} />);

    expect(screen.queryByTestId('entity-presentation-card-type-chip')).not.toBeInTheDocument();
    expect(screen.getByRole('article', { name: 'The Reckoning, Episode' })).toBeInTheDocument();
  });

  it('renders the same-name cue as informational wording only when requested', () => {
    const first = render(
      <PresentationCard model={model()} identity={identity()} possibleDuplicate />
    );
    expect(screen.getByTestId('entity-presentation-card-same-name-cue')).toHaveTextContent(
      'entities:CARD.SAME_NAME_LOADED'
    );
    first.unmount();

    render(<PresentationCard model={model()} identity={identity()} />);
    expect(screen.queryByTestId('entity-presentation-card-same-name-cue')).not.toBeInTheDocument();
  });

  it('disables selection without dropping the selected card state', () => {
    const onSelectionChange = vi.fn();
    render(
      <PresentationCard
        model={model()}
        identity={identity()}
        selectable
        isSelected
        isSelectionDisabled
        onSelectionChange={onSelectionChange}
      />
    );

    expect(screen.getByRole('article')).toHaveAttribute('data-selected', 'true');
    expect(screen.getByRole('checkbox')).toBeDisabled();
  });

  it('renders Favorite in the bottom action bar without activating the card', async () => {
    const onPress = vi.fn();
    const onFavorite = vi.fn();
    const user = userEvent.setup();
    const { container } = render(
      <PresentationCard
        model={model()}
        identity={identity()}
        onPress={onPress}
        actions={[
          {
            id: 'favorite',
            labelKey: 'CARD_ACTIONS.FAVORITE',
            icon: () => <span data-testid="favorite-icon" />,
            placement: 'inline',
            isActive: () => true,
            onAction: onFavorite,
          },
        ]}
      />
    );

    const favorite = screen.getByRole('button', { name: 'CARD_ACTIONS.FAVORITE' });
    expect(favorite).toHaveAttribute('aria-pressed', 'true');
    expect(container.querySelector('[data-slot="entity-card-actions-overlay"]')).toBeNull();
    const actionBar = container.querySelector('[data-slot="card-action-bar"]');
    expect(actionBar).not.toBeNull();
    expect(container.querySelector('[data-slot="card-media"]')!.contains(actionBar)).toBe(false);

    await user.click(favorite);
    expect(onFavorite).toHaveBeenCalledTimes(1);
    expect(onPress).not.toHaveBeenCalled();
  });
});

describe('the asset-card anatomy', () => {
  it('renders the media edge-to-edge in an aspect-locked CardMedia box', () => {
    const { container } = render(<PresentationCard model={model()} identity={identity()} />);

    // The aspect lock is what keeps virtualized rows at deterministic heights.
    const media = container.querySelector('[data-slot="card-media"]');
    expect(media).not.toBeNull();
    expect(media!.querySelector('[data-testid="entity-presentation-card-media"]')).not.toBeNull();
  });

  it('CENTERS the type chip over the media, in the asset card’s badge slot', () => {
    const { container } = render(<PresentationCard model={model()} identity={identity()} />);

    const chip = container.querySelector('[data-testid="entity-presentation-card-type-chip"]');
    expect(chip).not.toBeNull();
    // The asset card's badges sit at `overlay-center`; matching that slot is the point,
    // so the chip's own wrapper must centre it rather than pin a corner.
    const slot = chip!.closest('div');
    expect(slot?.className).toContain('justify-center');
    // Still over the media, not in the body.
    expect(container.querySelector('[data-slot="card-media"]')!.contains(chip!)).toBe(true);
  });

  it('locks the media to a FIXED asset-card box, not to the type', () => {
    const { container } = render(<PresentationCard model={model()} identity={identity()} />);

    /*
      `square` is what an asset card is on /assets (`FIXED_DEFAULTS.aspectRatio`, and the
      shipped `cardPreferencesStore` default), and the entity card uses the SAME
      `AspectRatio` union through the SAME `CardMedia` lock — so the two are the same size in
      a grid because they share a value, not because two numbers happen to agree.
    */
    expect(ENTITY_CARD_ASPECT).toBe('square');
    expect(
      (container.querySelector('[data-slot="card-media"]') as HTMLElement).style.aspectRatio
    ).toBe('1 / 1');
  });

  it('takes the surrounding grid’s box, so the row estimate can never disagree', () => {
    const { container } = render(
      <PresentationCard model={model()} identity={identity()} aspectRatio="landscape" />
    );

    expect(
      (container.querySelector('[data-slot="card-media"]') as HTMLElement).style.aspectRatio
    ).toBe('16 / 9');
  });

  it('scales the media to fit that box, keeping the asset’s own proportions', () => {
    /*
      The pair that makes "fits the card without being cropped or stretched" true: the BOX is
      fixed by the aspect lock, and the media inside it is `contain` — scaled up or down to
      fit, never re-proportioned. The leftover bands get a blurred copy of the same image so
      they read as framing rather than as a gap.
    */
    const { container } = render(
      <PresentationCard
        model={model({ thumbnail: '/media/thumb/x/400.webp' })}
        identity={identity()}
      />
    );

    expect(
      container.querySelector('[data-testid="entity-presentation-card-media-image"]')
    ).toHaveAttribute('data-image-fit', 'contain');
    const letterbox = container.querySelector('[data-slot="card-media"] img[aria-hidden="true"]');
    expect(letterbox).toHaveAttribute('src', '/media/thumb/x/400.webp');
  });

  it('COVERS and drops the letterbox when Appearance asks for fill', () => {
    /*
      `fill` is the asset card's other `thumbnailScale`, so the Appearance dropdown's Fit/Fill
      choice has to mean the same thing here. The letterbox goes with it: a blurred backdrop
      behind an image that already covers the box is invisible work.
    */
    const { container } = render(
      <PresentationCard
        model={model({ thumbnail: '/media/thumb/x/400.webp' })}
        identity={identity()}
        thumbnailScale="fill"
      />
    );

    expect(
      container.querySelector('[data-testid="entity-presentation-card-media-image"]')
    ).toHaveAttribute('data-image-fit', 'cover');
    expect(container.querySelector('[data-slot="card-media"] img[aria-hidden="true"]')).toBeNull();
  });

  it('drops the metadata block entirely when Appearance turns it off', () => {
    /*
      Absent, not hidden — so it leaves the focus order and the accessibility tree rather than
      being read out by a screen reader the user cannot see it with. The media, chip and action
      bar stay: those are identification and navigation, not metadata.
    */
    const { container } = render(
      <PresentationCard
        model={model()}
        identity={identity()}
        showMetadata={false}
        actions={[
          {
            id: 'open',
            labelKey: 'CARD_ACTIONS.DETAILS',
            icon: () => null,
            placement: 'primary',
            onAction: vi.fn(),
          },
        ]}
      />
    );

    expect(screen.queryByTestId('entity-presentation-card-metadata')).not.toBeInTheDocument();
    expect(screen.queryByTestId('entity-presentation-card-title')).not.toBeInTheDocument();
    expect(container.querySelector('[data-slot="card-media"]')).not.toBeNull();
    expect(
      container.querySelector('[data-testid="entity-presentation-card-type-chip"]')
    ).not.toBeNull();
    expect(container.querySelector('[data-slot="card-action-bar"]')).not.toBeNull();
  });

  it('backs the type chip with an opaque badge ground so it stays legible over media', () => {
    /*
      `EntityTypeChip` paints `text-text` over the identity tint, and that pair is only
      guaranteed to clear 4.5:1 because `contrast-audit` measures it composited over the
      resolved theme SURFACE. Over a pale thumbnail there is no surface, so the bare chip is
      white-on-washed-teal — measured before this backing was added. The asset card's
      own badges use this token for the same reason.
    */
    const { container } = render(<PresentationCard model={model()} identity={identity()} />);

    const backing = container.querySelector('[data-slot="entity-type-chip-backing"]');
    expect(backing).not.toBeNull();
    expect((backing as HTMLElement).style.background).toContain('--card-badge-background');
    expect(
      backing!.querySelector('[data-testid="entity-presentation-card-type-chip"]')
    ).not.toBeNull();
  });

  it('carries the hover overlay slot the asset card has', () => {
    const { container } = render(<PresentationCard model={model()} identity={identity()} />);

    expect(container.querySelector('[data-slot="card-overlay"]')).not.toBeNull();
  });

  it('renders an action bar when actions are supplied, and none when they are not', () => {
    const { container: bare } = render(<PresentationCard model={model()} identity={identity()} />);
    expect(bare.querySelector('[data-slot="card-action-bar"]')).toBeNull();

    const onAction = vi.fn();
    const { container: withBar } = render(
      <PresentationCard
        model={model()}
        identity={identity()}
        actions={[
          {
            id: 'open',
            labelKey: 'CARD_ACTIONS.DETAILS',
            icon: () => null,
            placement: 'primary',
            onAction,
          },
        ]}
      />
    );
    expect(withBar.querySelector('[data-slot="card-action-bar"]')).not.toBeNull();
  });
});

describe('no per-type card code — the AC, as a property of this component', () => {
  it('two slugs get different IDENTITY from the same component', () => {
    /*
      Asserted through the attributes the identity module publishes, not through colours:
      jsdom computes no styles, so a class assertion would pin a string rather than a paint.
      The paint itself is measured by `config/__tests__/contrast-audit.test.ts` across all
      eight hues.
    */
    const episode = render(
      <PresentationCard model={model({ typeSlug: 'episode' })} identity={identity()} />
    );
    const episodeChip = episode.getByTestId('entity-presentation-card-type-chip');
    const episodeSlot = episodeChip.getAttribute('data-identity-slot');
    episode.unmount();

    const season = render(
      <PresentationCard
        model={model({ typeSlug: 'season' })}
        identity={identity({ slug: 'season', label: 'Season', icon: 'layers' })}
      />
    );
    const seasonChip = season.getByTestId('entity-presentation-card-type-chip');

    expect(episodeSlot).not.toBe(seasonChip.getAttribute('data-identity-slot'));
    expect(seasonChip).toHaveAttribute('data-identity-slug', 'season');
  });

  it('a TENANT-authored slug is rendered by the same component, not a fallback', () => {
    /*
      The whole reason this component exists. The old `HEADER_REGISTRY` hardcoded six slugs, so
      a type authored in the Schema Builder got a generic card no matter what its Block said.
      Here an unknown slug renders its Block's content in full.
    */
    render(
      <PresentationCard
        model={model({ typeSlug: 'a-tenant-type', title: 'Widget 9' })}
        identity={identity({ slug: 'a-tenant-type', label: 'Widget', isKnown: false })}
      />
    );

    expect(screen.getByTestId('entity-presentation-card-title')).toHaveTextContent('Widget 9');
    expect(screen.getByTestId('entity-presentation-card-columns')).toBeInTheDocument();
    expect(screen.getByTestId('entity-presentation-card-type-chip')).toHaveTextContent('Widget');
  });

  it('identical content on two slugs renders identical TEXT', () => {
    // The other direction, and the one that proves there is no hidden per-type branch: if the
    // component treated a known slug specially, the text would diverge.
    const shared = model({ subtitle: 'same', columns: [{ id: 'x', label: 'X', value: 'v' }] });

    const first = render(
      <PresentationCard model={{ ...shared, typeSlug: 'person' }} identity={identity()} />
    );
    const firstText = first.getByRole('article').textContent;
    first.unmount();

    const second = render(
      <PresentationCard model={{ ...shared, typeSlug: 'a-tenant-type' }} identity={identity()} />
    );

    expect(second.getByRole('article').textContent).toBe(firstText);
  });

  it('publishes the type on the card, so a surface can group without re-deriving it', () => {
    const { container } = render(<PresentationCard model={model()} identity={identity()} />);

    expect(container.querySelector('[data-entity-type="episode"]')).not.toBeNull();
  });
});

/**
 * Long titles get up to two lines without forcing every short title to reserve both.
 */
describe('the title uses content-sized two-line clamping', () => {
  const LONG = 'Taiwan Semiconductor beats second-quarter estimates as AI chip demand accelerates';

  it('clamps to two lines instead of one', () => {
    render(<PresentationCard model={model({ title: LONG })} identity={identity()} showMetadata />);

    const title = screen.getByTestId('entity-presentation-card-title');
    expect(title.className).toContain('line-clamp-2');
    expect(title.className).not.toContain('truncate');
  });

  it('does not reserve an empty second line for a short title', () => {
    render(<PresentationCard model={model({ title: 'Ada' })} identity={identity()} showMetadata />);

    expect(screen.getByTestId('entity-presentation-card-title').className).not.toContain('min-h-');
  });

  it('keeps the full title in `title` — two lines is more room, not unlimited', () => {
    render(<PresentationCard model={model({ title: LONG })} identity={identity()} showMetadata />);

    expect(screen.getByTestId('entity-presentation-card-title')).toHaveAttribute('title', LONG);
  });
});

describe('entity selection affordance', () => {
  it('shows selected state and toggles from the checkbox without opening the card', async () => {
    const onPress = vi.fn();
    const onSelectionChange = vi.fn();
    const user = userEvent.setup();
    render(
      <PresentationCard
        model={model()}
        identity={identity()}
        onPress={onPress}
        selectable
        isSelected
        onSelectionChange={onSelectionChange}
      />
    );

    const card = screen.getByRole('article');
    expect(card).toHaveAttribute('data-selected', 'true');
    expect(card.className).toContain('ring-2');

    await user.click(screen.getByRole('checkbox'));

    expect(onSelectionChange).toHaveBeenCalledWith(false);
    expect(onPress).not.toHaveBeenCalled();
  });

  it('keeps search and embedded cards unselectable when selectable is omitted', () => {
    render(<PresentationCard model={model()} identity={identity()} />);
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });
});

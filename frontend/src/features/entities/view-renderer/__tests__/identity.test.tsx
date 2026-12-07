/**
 * Per-type identity: resolution, the raw/ink discipline, and the
 * totality that makes the 4.5:1 contrast rule true by construction.
 *
 * The chip is rendered rather than unit-tested because the claim under test is about
 * which CLASSES and which inline style reach the DOM — a helper's return value would
 * prove the helper agrees with itself.
 */

import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import type { ReactElement } from 'react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

import {
  IDENTITY_HUE_SLOTS,
  IDENTITY_SEED_HUES,
  identityHueFor,
  isSeededIdentitySlug,
  seededIdentitySlot,
} from '@/config/identity-hues';
import { EntityTypeChip } from '../identity/EntityTypeChip';
import { identityGradientStyle, identitySurface } from '../identity/identityClasses';
import { humanizeSlug, resolveEntityIdentity } from '../identity/useEntityIdentity';
import type { EntityTypeOption } from '../../api';

function renderChip(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const option = (overrides: Partial<EntityTypeOption> & { id: string }): EntityTypeOption => ({
  displayName: overrides.id,
  pluralDisplayName: overrides.id,
  icon: 'heroicons:cube',
  origin: 'tenant',
  sourceSchemaId: null,
  presentation: null,
  ...overrides,
});

// Label resolution

describe('identity label resolution', () => {
  const catalog = [
    option({
      id: 'person',
      displayName: 'Person',
      icon: 'user',
      presentation: { titleField: 'name' },
    }),
  ];

  it('takes displayName, icon and the Presentation Block from the catalog', () => {
    const identity = resolveEntityIdentity('person', catalog, 'Unknown type');
    expect(identity).toMatchObject({
      slug: 'person',
      label: 'Person',
      icon: 'user',
      isKnown: true,
    });
    expect(identity.presentation).toEqual({ titleField: 'name' });
  });

  it('matches case-insensitively and normalizes the slug it reports', () => {
    expect(resolveEntityIdentity('  PERSON ', catalog, 'Unknown type')).toMatchObject({
      slug: 'person',
      label: 'Person',
      isKnown: true,
    });
  });

  /**
   * Tier 2. The catalog is a shared cached read, so on a deep link the header
   * renders before it lands — and a raw `sound-stage` in a page header leaks an
   * internal identifier.
   */
  it('humanizes an unresolved slug rather than rendering the slug itself', () => {
    const identity = resolveEntityIdentity('sound-stage', undefined, 'Unknown type');
    expect(identity.label).toBe('Sound Stage');
    expect(identity.isKnown).toBe(false);
    expect(identity.presentation).toBeNull();
  });

  it('humanizes dashes, underscores and camelCase alike', () => {
    expect(humanizeSlug('sound-stage')).toBe('Sound Stage');
    expect(humanizeSlug('sound_stage')).toBe('Sound Stage');
    expect(humanizeSlug('soundStage')).toBe('Sound Stage');
  });

  /** Tier 3 — no slug at all. */
  it('uses the neutral i18n label when there is no slug', () => {
    for (const slug of ['', '   ', null, undefined]) {
      const identity = resolveEntityIdentity(slug, catalog, 'Unknown type');
      expect(identity.label, String(slug)).toBe('Unknown type');
      expect(identity.slug).toBe('');
    }
  });

  it('falls back to the humanized slug when the catalog row has a blank displayName', () => {
    const blank = [option({ id: 'sound-stage', displayName: '' })];
    expect(resolveEntityIdentity('sound-stage', blank, 'Unknown type').label).toBe('Sound Stage');
  });
});

// The chip

describe('EntityTypeChip renders all three of icon, tint and label', () => {
  it('renders a seeded type with the INK glyph class and the RAW tint class', () => {
    renderChip(
      <EntityTypeChip
        identity={{
          slug: 'person',
          label: 'Person',
          icon: 'user',
          isKnown: true,
          presentation: null,
          sourceSchemaId: null,
        }}
      />
    );

    const chip = screen.getByTestId('entity-type-chip');
    // Label — identity is never colour-alone.
    expect(chip).toHaveTextContent('Person');
    // Icon — a real svg element, not a class claiming one.
    expect(chip.querySelector('svg')).not.toBeNull();
    // Tint from the RAW hue, glyph and ring from the clamped INK.
    expect(chip.className).toContain('bg-identity-person-raw/28');
    expect(chip.className).toContain('text-identity-person');
    expect(chip.className).toContain('ring-identity-person');
    // No inline tint for a seeded slug — the token pair does the work.
    expect(chip.getAttribute('style')).toBeNull();
  });

  /**
   * `organization` is seeded (it aliases onto `person`'s teal) but has no
   * `--identity-organization` var, so `bg-identity-organization-raw` is not a real
   * utility. Resolving the SLOT is what keeps the class name valid — the bug this
   * pins is a chip with no styling at all.
   */
  it('paints an ALIASED seeded slug through its slot, not through its own name', () => {
    renderChip(
      <EntityTypeChip
        identity={{
          slug: 'organization',
          label: 'Organization',
          icon: 'building',
          isKnown: true,
          presentation: null,
          sourceSchemaId: null,
        }}
      />
    );

    const chip = screen.getByTestId('entity-type-chip');
    expect(chip).toHaveAttribute('data-identity-slot', 'person');
    expect(chip.className).toContain('bg-identity-person-raw/28');
    expect(chip.className).not.toContain('identity-organization');
  });

  /**
   * An unseeded slug has a hue but no clamped ink, so the tint is inline and the
   * glyph stays on a SEMANTIC token. Painting the raw hue as a glyph is the bug the
   * ink half exists to prevent (all eight seeds measure 1.10–2.98:1 on a light
   * theme's surface tier).
   */
  it('gives an unseeded slug an inline tint and keeps its glyph off the raw hue', () => {
    renderChip(
      <EntityTypeChip
        identity={{
          slug: 'sound-stage',
          label: 'Sound Stage',
          icon: 'heroicons:cube',
          isKnown: false,
          presentation: null,
          sourceSchemaId: null,
        }}
      />
    );

    const chip = screen.getByTestId('entity-type-chip');
    expect(chip).toHaveTextContent('Sound Stage');
    expect(chip).toHaveAttribute('data-identity-slot', '');
    // The hue arrives as data, so it is an inline style value — the case the
    // raw-colour eslint rule documents as legitimate.
    expect(chip.style.backgroundColor).not.toBe('');
    // And nothing paints an unclamped hue as text or as a ring.
    expect(chip.className).not.toMatch(/text-identity-/);
    expect(chip.className).not.toMatch(/ring-identity-/);
    expect(chip.className).toContain('text-text-secondary');
    expect(chip.style.color).toBe('');
  });

  it('resolves from a slug when no pre-resolved identity is passed', () => {
    renderChip(<EntityTypeChip slug="person" />);
    expect(screen.getByTestId('entity-type-chip')).toHaveAttribute('data-identity-slug', 'person');
  });
});

// identitySurface / gradient

describe('identitySurface', () => {
  it('returns a slot and no inline style for every seeded slug', () => {
    for (const slug of Object.keys(IDENTITY_SEED_HUES)) {
      const surface = identitySurface(slug);
      expect(surface.slot, slug).toBe(slug);
      expect(surface.style, slug).toBeUndefined();
      expect(surface.className, slug).toContain(`bg-identity-${slug}-raw/28`);
    }
  });

  it('never emits a class containing an unseeded slug name', () => {
    const surface = identitySurface('tenant-authored-thing');
    expect(surface.className).not.toContain('tenant-authored-thing');
    expect(surface.slot).toBeNull();
  });

  it('derives the monogram gradient from the same hue the chip uses', () => {
    // The gradient is two alphas of ONE hue, so a monogram cannot disagree with
    // its own chip about what type it is.
    const gradient = identityGradientStyle('person') as { backgroundImage: string };
    expect(gradient.backgroundImage).toContain('linear-gradient');
    // `identityTint` renders the seeded person teal (#5eead4) as rgba(94, 234, 212).
    expect(gradient.backgroundImage).toContain('94, 234, 212');
  });
});

// The 4.5:1 rule, made provable rather than assumed

describe('identityHueFor is total onto the gated hue set', () => {
  /**
   * The hue set the contrast gate actually covers.
   *
   * `config/__tests__/contrast-audit.test.ts`'s unconditional row iterates
   * `Object.keys(IDENTITY_SEED_HUES)` and measures `identityTint(slug, α)`, i.e.
   * `identityHueFor(slug)` composited over the surface. So THIS is the gated set —
   * derived the way the gate derives it, not from `IDENTITY_HUE_SLOTS`.
   *
   * The distinction is the whole point. Asserting membership in
   * `IDENTITY_HUE_SLOTS` compares two views of one literal (`Object.values` of the
   * same object the hash arm indexes), which is close to a tautology. Comparing the
   * emitted set against the set the GATE enumerates closes the actual chain: any
   * change that lets `identityHueFor` emit a hue the gate does not measure — a
   * ninth slot, a generated hue, the asset blue — fails here.
   */
  const gatedHues = new Set(
    (Object.keys(IDENTITY_SEED_HUES) as Array<keyof typeof IDENTITY_SEED_HUES>).map((slug) =>
      identityHueFor(slug)
    )
  );

  /**
   * The load-bearing half of "the 4.5:1 rule holds by construction": the gate
   * covers eight hues, and this says every hue the open slug space can produce is
   * one of those eight.
   *
   * If it fails, the fix is to restore totality or to widen the gate — NOT to start
   * calling `identityTintOrFallback` with invented text and backdrop colours.
   */
  it('every hue the hash arm can emit is one the contrast gate measures', () => {
    // The hash arm indexes `IDENTITY_HUE_SLOTS`, so its whole range must be gated.
    // This is the closure the sample below cannot provide: a slot the sample never
    // happens to hit is still reachable in production.
    for (const hue of IDENTITY_HUE_SLOTS) {
      expect(gatedHues.has(hue), hue).toBe(true);
    }
    expect(gatedHues.size).toBe(IDENTITY_HUE_SLOTS.length);
  });

  /**
   * A spread of slug SHAPES, not a proof by volume.
   *
   * 200 samples plus the degenerate cases. The previous 2007 bought nothing over
   * the first one — every arm of `identityHueFor` returns an element of one array,
   * so the sample cannot discriminate between inputs; what it does check is that no
   * shape (unicode, punctuation, whitespace, empty) escapes through a throw or a
   * `NaN` index. The range closure above is the assertion with teeth.
   */
  it('resolves arbitrary slug shapes into the gated hue set without escaping', () => {
    const samples: string[] = [];
    // Deterministic pseudo-random slugs: unicode, punctuation, digits, mixed case,
    // and lengths from 1 to 40 — the shapes a tenant type slug can actually take.
    const alphabet = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_ éüßж漢';
    let seed = 0x2f6e2b1;
    for (let i = 0; i < 200; i++) {
      seed = (seed * 1103515245 + 12345) & 0x7fffffff;
      const length = (seed % 40) + 1;
      let slug = '';
      let local = seed;
      for (let j = 0; j < length; j++) {
        local = (local * 1103515245 + 12345) & 0x7fffffff;
        slug += alphabet[local % alphabet.length];
      }
      samples.push(slug);
    }
    // Plus the shapes most likely to break a hash: empty-ish and single characters.
    samples.push('', ' ', '-', '_', 'a', 'Z', '0');

    for (const slug of samples) {
      expect(gatedHues.has(identityHueFor(slug)), JSON.stringify(slug)).toBe(true);
    }
  });

  it('gives the same slug the same hue every time (a rename is a recolour, nothing else is)', () => {
    expect(identityHueFor('sound-stage')).toBe(identityHueFor('sound-stage'));
    expect(identityHueFor('Sound-Stage')).toBe(identityHueFor('sound-stage'));
  });

  it('keeps the asset KIND hue unreachable through the entity-type slug space', () => {
    // Assets are a KIND, not an entity type; the entity/asset distinction survives
    // only while no entity slug can resolve to the asset blue.
    expect(new Set(IDENTITY_HUE_SLOTS).has('#60a5fa')).toBe(false);
    expect(gatedHues.has('#60a5fa')).toBe(false);
  });

  it('agrees with isSeededIdentitySlug about which slugs have a slot', () => {
    for (const slug of ['person', 'organization', 'episode', 'sound-stage', '']) {
      expect(seededIdentitySlot(slug) !== null, slug).toBe(isSeededIdentitySlug(slug));
    }
  });
});

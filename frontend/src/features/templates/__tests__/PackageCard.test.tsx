/**
 * `PackageCard` — the featured rail's card.
 *
 * Two things here are load-bearing rather than cosmetic:
 *
 * 1. **The card is ONE target.** A link inside a link is invalid HTML and
 *    unreachable by keyboard, and importing a package has real downstream effects,
 *    so there is no second control on the card at all.
 * 2. **`imported` is three-valued.** `true`, `false`, and absent are three different
 *    facts — absent means the server was never asked, which is what the degraded
 *    listing does — and only `true` may render an Imported badge. A badge shown for
 *    absent would be a claim the server never made.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'templates:CATALOG.RAIL.VIEW': 'View package',
  'templates:CATALOG.RAIL.RESOURCE_COUNT_one': '{{count}} resource',
  'templates:CATALOG.RAIL.RESOURCE_COUNT_other': '{{count}} resources',
  'templates:CATALOG.RAIL.TAG_OVERFLOW_one': '+{{count}} more',
  'templates:CATALOG.RAIL.TAG_OVERFLOW_other': '+{{count}} more',
  'templates:CATALOG.BADGE.IMPORTED': 'Imported',
  'templates:CATALOG.BADGE.DEPRECATED': 'Deprecated',
  'templates:CATALOG.BADGE.REGION_RESTRICTED': 'Region restricted',
  'templates:CATALOG.NONE': 'none',
};

const mockT = (key: string, options?: Record<string, unknown>) => {
  // Crude plural selection, enough to prove the component asks for a count.
  const count = options?.count;
  const candidates =
    typeof count === 'number' ? [`${key}_${count === 1 ? 'one' : 'other'}`, key] : [key];
  const found = candidates.map((k) => TRANSLATIONS[k]).find((v) => v !== undefined);
  const raw = found ?? (options?.defaultValue as string) ?? key;
  return raw.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
};

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    to,
    params,
    ...rest
  }: {
    children: React.ReactNode;
    to: string;
    params?: Record<string, string>;
  }) => {
    const href = Object.entries(params ?? {}).reduce(
      (path, [key, value]) => path.replace(`$${key}`, value),
      to
    );
    return (
      <a href={href} {...rest}>
        {children}
      </a>
    );
  },
}));

import { PackageCard } from '../components/PackageCard';
import type { CatalogEntry } from '../types';

function entry(over: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    docType: 'package',
    packageId: 'sports-review-suite',
    name: 'Sports Review Suite',
    description: 'Reviewable highlights from broadcast sport.',
    category: 'broadcast',
    tags: ['sport', 'review', 'highlights'],
    kind: ['pipeline', 'prompt'],
    origin: 'external',
    tenantId: 't-1',
    latestReleaseVersion: '1.2.0',
    ...over,
  };
}

describe('PackageCard', () => {
  it('is a single link to the entry detail', () => {
    render(<PackageCard entry={entry()} />);
    const links = screen.getAllByRole('link');
    // Exactly one target. A category chip that also linked would be a nested
    // interactive element — invalid, and unreachable by keyboard.
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute('href', '/workflows/templates/sports-review-suite');
  });

  it('shows the name, description, category and tags', () => {
    render(<PackageCard entry={entry()} />);
    expect(screen.getByRole('heading', { name: 'Sports Review Suite' })).toBeInTheDocument();
    expect(screen.getByText('Reviewable highlights from broadcast sport.')).toBeInTheDocument();
    // The category leads the chip row now that the header band is gone — nothing
    // was dropped with the band, it just moved.
    expect(screen.getByText('broadcast')).toBeInTheDocument();
    for (const tag of ['sport', 'review']) {
      expect(screen.getByText(tag)).toBeInTheDocument();
    }
  });

  it('caps the tag list and counts the remainder', () => {
    render(<PackageCard entry={entry({ tags: ['a', 'b', 'c', 'd', 'e'] })} />);
    expect(screen.getByText('a')).toBeInTheDocument();
    expect(screen.getByText('b')).toBeInTheDocument();
    expect(screen.queryByText('c')).not.toBeInTheDocument();
    expect(screen.getByText('+3 more')).toBeInTheDocument();
  });

  it('totals the resource counts the server sent', () => {
    render(
      <PackageCard entry={entry({ resourceCounts: { pipeline: 1, prompt: 2, schema: 7 } })} />
    );
    expect(screen.getByText('10 resources')).toBeInTheDocument();
  });

  it('uses the singular for one resource', () => {
    render(<PackageCard entry={entry({ resourceCounts: { pipeline: 1 } })} />);
    expect(screen.getByText('1 resource')).toBeInTheDocument();
  });

  it('omits the count entirely when the server did not say', () => {
    // NOT "0 resources": a package with no resources would be a broken package, so
    // reporting zero for "the field is absent" invents a fault. Absent happens on
    // the degraded path and on roots written before `resource_counts` existed.
    render(<PackageCard entry={entry({ resourceCounts: undefined })} />);
    expect(screen.queryByText(/resource/)).not.toBeInTheDocument();
  });

  it('badges an imported package', () => {
    render(<PackageCard entry={entry({ imported: true })} />);
    expect(screen.getByText('Imported')).toBeInTheDocument();
  });

  it('shows no imported badge when the answer was no', () => {
    render(<PackageCard entry={entry({ imported: false })} />);
    expect(screen.queryByText('Imported')).not.toBeInTheDocument();
  });

  it('shows no imported badge when the question was never asked', () => {
    // `undefined` is the degraded listing, which issues no imports read at all.
    render(<PackageCard entry={entry({ imported: undefined })} />);
    expect(screen.queryByText('Imported')).not.toBeInTheDocument();
  });

  it('carries the deprecated and region badges too, so a featured card cannot hide them', () => {
    render(
      <PackageCard
        entry={entry({ publicationState: 'deprecated', availabilityState: 'region_blocked' })}
      />
    );
    expect(screen.getByText('Deprecated')).toBeInTheDocument();
    expect(screen.getByText('Region restricted')).toBeInTheDocument();
  });

  it('renders no em-dash empty cell when there are no badges', () => {
    // `CatalogBadges` falls back to an em-dash, which is right in a table column
    // and wrong floating inside a card.
    render(<PackageCard entry={entry()} />);
    expect(screen.queryByText('—')).not.toBeInTheDocument();
    expect(screen.queryByText('none')).not.toBeInTheDocument();
  });

  it('shows the release version', () => {
    render(<PackageCard entry={entry()} />);
    expect(screen.getByText('1.2.0')).toBeInTheDocument();
  });

  it('survives an entry with no description, tags or version', () => {
    render(
      <PackageCard
        entry={entry({ description: '', tags: [], latestReleaseVersion: null, category: '' })}
      />
    );
    expect(screen.getByRole('heading', { name: 'Sports Review Suite' })).toBeInTheDocument();
    expect(screen.getByText('View package')).toBeInTheDocument();
  });
});

/**
 * Badge and empty-cell rendering.
 *
 * The em-dash test is the one that catches a real regression: an unlabelled dash
 * is either silence or "em dash" to a screen reader, and `#9aa3b0` fails contrast
 * as informational text — so the dash has to be decoration with the meaning
 * carried in text.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'templates:CATALOG.NONE': 'none',
  'templates:CATALOG.BADGE.DEPRECATED': 'Deprecated',
  'templates:CATALOG.BADGE.IMPORTED': 'Imported',
  'templates:CATALOG.BADGE.REGION_RESTRICTED': 'Region restricted',
};

const mockT = (key: string, options?: Record<string, unknown>) =>
  TRANSLATIONS[key] ?? (options?.defaultValue as string) ?? key;

// `vi.mock` is hoisted above every declaration in the file, so the factory has to
// be inline — referencing a `const` here throws "cannot access before
// initialization". `mockT` survives because it is reached only when the mock runs.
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
vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

import { CatalogBadges, EmptyCell } from '../components/CatalogBadges';
import type { CatalogEntry } from '../types';

function entry(over: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    docType: 'package',
    name: 'Broadcast Review',
    description: '',
    category: 'review',
    tags: [],
    kind: ['pipeline'],
    origin: 'external',
    tenantId: 'SYSTEM',
    publicationState: 'published',
    availabilityState: 'active',
    ...over,
  };
}

describe('EmptyCell', () => {
  it('renders an em-dash a screen reader hears as "none"', () => {
    const { container } = render(<EmptyCell />);
    expect(screen.getByText('none')).toBeInTheDocument();
    // The dash itself is decoration and must be out of the accessibility tree.
    const dash = container.querySelector('[aria-hidden="true"]');
    expect(dash?.textContent).toBe('—');
  });

  it('never renders a blank cell', () => {
    const { container } = render(<EmptyCell />);
    expect(container.textContent?.trim()).not.toBe('');
  });
});

describe('CatalogBadges', () => {
  it('falls back to the labelled em-dash when an entry carries no badge', () => {
    render(<CatalogBadges entry={entry()} />);
    expect(screen.getByText('none')).toBeInTheDocument();
  });

  it('renders a literal label beside the glyph, never colour alone', () => {
    render(<CatalogBadges entry={entry({ publicationState: 'deprecated' })} />);
    expect(screen.getByText('Deprecated')).toBeInTheDocument();
  });

  it('renders both badges distinguishably when an entry carries two', () => {
    render(
      <CatalogBadges
        entry={entry({ publicationState: 'deprecated', availabilityState: 'region_blocked' })}
      />
    );
    expect(screen.getByText('Deprecated')).toBeInTheDocument();
    expect(screen.getByText('Region restricted')).toBeInTheDocument();
  });

  it('keeps badges at full opacity on a deprecated entry', () => {
    // The badge is the thing saying "deprecated" — dimming it would soften the
    // only honest signal on the row.
    const { container } = render(
      <CatalogBadges entry={entry({ publicationState: 'deprecated' })} />
    );
    expect(container.querySelector('.opacity-60')).toBeNull();
  });

  it('resolves every colour through a tier token, with no hardcoded hex', () => {
    const { container } = render(
      <CatalogBadges
        entry={entry({ publicationState: 'deprecated', availabilityState: 'region_blocked' })}
      />
    );
    const styled = [...container.querySelectorAll('[style]')].map((el) => el.getAttribute('style'));
    expect(styled.length).toBeGreaterThan(0);
    for (const style of styled) {
      expect(style).not.toMatch(/#[0-9a-fA-F]{3,8}/);
      expect(style).toMatch(/var\(--tier-/);
    }
  });
});

/**
 * The two empty states.
 *
 * They must be *visibly distinct*, not the same panel with different words, and
 * the no-content copy must not read as a permission denial. "No templates are
 * available to you" tells a new tenant it has been excluded from something; the
 * honest statement is that nothing has been published yet.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'templates:CATALOG.EMPTY_NO_CONTENT.TITLE': 'Your catalog is empty',
  'templates:CATALOG.EMPTY_NO_CONTENT.BODY':
    'Nothing has been published to your tenant yet. Entries appear here as soon as they are published.',
  'templates:CATALOG.ZERO_RESULTS.TITLE': 'No results for these filters',
  'templates:CATALOG.ZERO_RESULTS.BODY':
    'No entry matches this combination. Widening the search or removing a filter will bring results back.',
  'templates:CATALOG.ZERO_RESULTS.CLEAR_QUERY': 'Clear search',
  'templates:CATALOG.ZERO_RESULTS.CLEAR_FILTERS': 'Clear filters',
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

import { CatalogEmptyState } from '../components/CatalogEmptyState';

describe('no-content state', () => {
  it('explains the situation without implying the user did anything wrong', () => {
    render(<CatalogEmptyState variant="no-content" />);
    expect(screen.getByText('Your catalog is empty')).toBeInTheDocument();
    expect(screen.getByText(/Nothing has been published to your tenant yet/)).toBeInTheDocument();
  });

  it('offers no exit, because there is nothing to clear', () => {
    render(
      <CatalogEmptyState variant="no-content" onClearQuery={vi.fn()} onClearFilters={vi.fn()} />
    );
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });

  it('does not use language that implies entries were withheld', () => {
    render(<CatalogEmptyState variant="no-content" />);
    const text = screen.getByRole('status').textContent ?? '';
    for (const forbidden of ['not available to you', 'permission', 'denied', 'hidden']) {
      expect(text.toLowerCase()).not.toContain(forbidden);
    }
  });
});

describe('zero-results state', () => {
  it('is a different state, not the same one reworded', () => {
    const { container: noContent } = render(<CatalogEmptyState variant="no-content" />);
    const { container: zero } = render(<CatalogEmptyState variant="zero-results" />);

    expect(
      noContent.querySelector('[data-empty-variant]')?.getAttribute('data-empty-variant')
    ).toBe('no-content');
    expect(zero.querySelector('[data-empty-variant]')?.getAttribute('data-empty-variant')).toBe(
      'zero-results'
    );
    expect(screen.getByText('No results for these filters')).toBeInTheDocument();
  });

  it('offers the exits that actually apply', async () => {
    const onClearQuery = vi.fn();
    const onClearFilters = vi.fn();
    render(
      <CatalogEmptyState
        variant="zero-results"
        onClearQuery={onClearQuery}
        onClearFilters={onClearFilters}
      />
    );

    await userEvent.click(screen.getByRole('button', { name: 'Clear search' }));
    await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }));
    expect(onClearQuery).toHaveBeenCalledTimes(1);
    expect(onClearFilters).toHaveBeenCalledTimes(1);
  });

  it('offers only the filter exit when no query is active', () => {
    render(<CatalogEmptyState variant="zero-results" onClearFilters={vi.fn()} />);
    expect(screen.queryByRole('button', { name: 'Clear search' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Clear filters' })).toBeInTheDocument();
  });
});

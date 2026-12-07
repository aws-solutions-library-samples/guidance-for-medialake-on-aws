/**
 * The search box shows the search on screen, and keeps what the reader is typing.
 *
 * The bug: the box was `useState('')` and never read the committed query, so a reloaded,
 * shared or replayed search rendered results under an empty box, and the text a reader
 * backspaced was not the query those results came from.
 */
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render } from '@/test/utils';

const i18nStub = {
  t: (key: string) => key,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};
vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/config/design-system', () => ({
  Kbd: () => <span />,
  Tooltip: ({ children }: { children: React.ReactNode }) => <span>{children}</span>,
}));
vi.mock('@/features/me/api/searchStateHooks', () => ({
  useSearchHistory: () => ({ data: [] }),
  useDeleteSearchHistoryEntry: () => ({ mutate: vi.fn() }),
  useClearSearchHistory: () => ({ mutate: vi.fn() }),
}));
vi.mock('@/features/search/api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, useSearchCapabilities: () => ({ data: undefined }) };
});
vi.mock('@/features/search/store', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    useSearchFilters: () => ({ semantic: false }),
    useSearchActions: () => ({
      setFilters: vi.fn(),
      setFocusedFacetField: vi.fn(),
      setFiltersModalOpen: vi.fn(),
    }),
  };
});

import { SearchInput } from '../SearchInput';

const input = () => screen.getByRole('combobox') as HTMLInputElement;

beforeEach(() => vi.clearAllMocks());

describe('hydration from the committed query', () => {
  it('shows the committed query on first render (deep link, reload)', () => {
    render(<SearchInput committedQuery="dana rivers" committedKey="0" />);
    expect(input().value).toBe('dana rivers');
  });

  it('follows the committed query while the reader has not typed', () => {
    const { rerender } = render(<SearchInput committedQuery="harbour" committedKey="0" />);
    rerender(<SearchInput committedQuery="harbour night" committedKey="0" />);
    expect(input().value).toBe('harbour night');
  });

  it('keeps a draft when an unrelated address change re-renders it', async () => {
    const { rerender } = render(<SearchInput committedQuery="harbour" committedKey="0" />);
    await userEvent.type(input(), ' at dusk');
    // A facet click or sort change re-renders with the SAME committed query and key.
    rerender(<SearchInput committedQuery="harbour" committedKey="0" />);
    expect(input().value).toBe('harbour at dusk');
  });

  it('replaces a draft on back/forward or a replay (key change)', async () => {
    const { rerender } = render(<SearchInput committedQuery="harbour" committedKey="0" />);
    await userEvent.type(input(), ' at dusk');
    rerender(<SearchInput committedQuery="sunset" committedKey="1" />);
    expect(input().value).toBe('sunset');
  });

  it('is empty off the search route', () => {
    render(<SearchInput />);
    expect(input().value).toBe('');
  });
});

describe('submission origin', () => {
  it('editing the committed query is an edit', async () => {
    const onSearch = vi.fn();
    render(<SearchInput committedQuery="harbour" committedKey="0" onSearch={onSearch} />);
    await userEvent.type(input(), ' night{Enter}');
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ query: 'harbour night', origin: 'edit' })
    );
  });

  it('clearing the box and typing something else is a new search', async () => {
    const onSearch = vi.fn();
    render(<SearchInput committedQuery="harbour" committedKey="0" onSearch={onSearch} />);
    await userEvent.clear(input());
    await userEvent.type(input(), 'sunset{Enter}');
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ query: 'sunset', origin: 'new' })
    );
  });

  it('an empty search page box is a new search', async () => {
    const onSearch = vi.fn();
    render(<SearchInput committedQuery="" committedKey="0" onSearch={onSearch} />);
    await userEvent.type(input(), 'sunset{Enter}');
    expect(onSearch).toHaveBeenCalledWith(expect.objectContaining({ origin: 'new' }));
  });

  it('typing on another page is a new search', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), 'sunset{Enter}');
    expect(onSearch).toHaveBeenCalledWith(expect.objectContaining({ origin: 'new' }));
  });

  it('erasing the whole query and pressing Enter submits an empty new search', async () => {
    const onSearch = vi.fn();
    render(<SearchInput committedQuery="#person" committedKey="0" onSearch={onSearch} />);
    await userEvent.clear(input());
    await userEvent.type(input(), '{Enter}');
    expect(onSearch).toHaveBeenCalledWith(expect.objectContaining({ query: '', origin: 'new' }));
  });
});

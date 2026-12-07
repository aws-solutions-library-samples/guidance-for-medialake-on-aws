/**
 * The Semantic switch in the global search bar — who gets to see it.
 *
 * The switch used to be a fixed part of the search bar and its value was dropped on the
 * way to the route, so it looked like a working control on every profile in the product
 * while changing nothing at all. Its visibility now follows the resolved profile: only a
 * `hybrid`/`embedding` profile can claim `semantic.toggleAvailable`, and only if the
 * operator turned it on.
 *
 * The tests that matter most are the last two: a hidden switch must not keep sending a
 * flag the user cannot see, and a visible-but-not-executable switch must say so rather
 * than answer with keyword results under a switch that reads ON.
 */

import { screen } from '@testing-library/react';
// Provider-wrapped: the bar runs a real `useQuery` for inline `@` value suggestions. The
// query stays disabled here — these stubs advertise no `valueSuggestAvailable`.
import { render } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'SEARCH_BAR.SEMANTIC': 'Semantic',
  'SEARCH_BAR.SEMANTIC_HINT': 'Match on meaning as well as words',
  'SEARCH_BAR.SEMANTIC_UNAVAILABLE': 'Semantic matching is not active yet',
  'SEARCH_BAR.PLACEHOLDER_DEFAULT': 'Search (e.g., sunset)',
  'SEARCH_BAR.PLACEHOLDER_SEMANTIC': 'Search (e.g., a peaceful place)',
  'SEARCH_BAR.OPEN_FILTERS': 'Open filters',
  'SEARCH_BAR.FILTERS_TITLE': 'Search Filters',
  'SEARCH_BAR.FILTERS_PLACEHOLDER': 'Filter options coming soon.',
  'common:ACTIONS.SEARCH': 'Search',
};

const i18nStub = {
  t: (key: string) => TRANSLATIONS[key] ?? key,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};
vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

// Stubbed to keep the test about the switch: the real Tooltip needs a provider and the
// real Dialog portals, neither of which decides whether the control is rendered.
vi.mock('@/config/design-system', () => ({
  Dialog: ({ isOpen, children }: { isOpen: boolean; children: React.ReactNode }) =>
    isOpen ? <div>{children}</div> : null,
  Kbd: () => <span />,
  Tooltip: ({ content, children }: { content: string; children: React.ReactNode }) => (
    <span data-tooltip={content}>{children}</span>
  ),
}));

const capabilitiesMock = vi.fn();
// The switch reads and writes the shared search filters, so the store is stubbed with a
// tiny mutable stand-in rather than mocked away: the tests below assert on what the
// component PUT there, which is what the route and the query both read.
const filtersMock = { semantic: false };
const setFiltersMock = vi.fn((next: { semantic?: boolean }) => {
  if (next.semantic !== undefined) filtersMock.semantic = next.semantic;
});
const setFocusedFacetFieldMock = vi.fn();
vi.mock('@/features/search', () => ({
  // The bar reads the chosen profile so its capabilities — and therefore whether the
  // Semantic switch exists at all — describe the profile actually in use.
  useSelectedProfileId: () => null,
  useSearchCapabilities: () => capabilitiesMock(),
  useSearchFilters: () => filtersMock,
  useSearchActions: () => ({
    setFilters: setFiltersMock,
    setFocusedFacetField: setFocusedFacetFieldMock,
    setFiltersModalOpen: vi.fn(),
  }),
  // The suggestion popup is stubbed to nothing so these tests stay about the toggle. The
  // exports still have to exist or the mock throws, which is what keeps this honest when
  // the bar's suggestion wiring changes. Keyboard/ARIA behaviour is covered in
  // `SearchInput.suggestions.test.tsx`.
  SearchSuggestionMenu: () => null,
  useSearchSuggestions: () => ({
    sections: [],
    rows: [],
    unmatchedCommandToken: null,
    removeRecent: vi.fn(),
    clearRecent: vi.fn(),
    hasHistory: false,
  }),
  // Inline `@` value tokens are stubbed to "no tokens, nothing to compile", which is what
  // the bar sees for the plain queries these tests type. `compile` still has to behave like
  // the real one — returning the text unchanged — or the toggle assertions would be reading
  // a query this stub invented.
  useValueTokens: () => ({
    active: null,
    groups: [],
    compile: (text: string) => ({ query: text.trim(), values: {}, unresolved: [] }),
  }),
  valueRows: () => [],
  facetLabel: (field: string) => field,
  replaceActiveToken: (text: string) => ({ text, caret: text.length }),
  // No tokens in these plain queries, so nothing is already-chosen and the picker filters
  // nothing out. Real scanning is exercised in `SearchInput.tokens.test.tsx`.
  scanValueTokens: () => [],
  writeFieldPrefix: (text: string) => ({ text, caret: text.length }),
  // Nothing is staged in these tests, and the real component renders null when empty — so a stub
  // that renders nothing is the same thing, without pulling the chip primitives in.
  SearchFilterChips: () => null,
}));

import { SearchInput } from '../SearchInput';

beforeEach(() => {
  capabilitiesMock.mockReturnValue({ data: undefined });
  filtersMock.semantic = false;
  setFiltersMock.mockClear();
  setFocusedFacetFieldMock.mockClear();
});

const semanticSwitch = () => screen.queryByRole('switch');

describe('a profile that does not offer the toggle', () => {
  it('hides it for a keyword profile', () => {
    capabilitiesMock.mockReturnValue({
      data: { searchMode: 'keyword', semantic: { toggleAvailable: false, executable: false } },
    });
    render(<SearchInput />);
    expect(semanticSwitch()).not.toBeInTheDocument();
  });

  it('hides it for a semantic-mode profile that chose not to expose it', () => {
    capabilitiesMock.mockReturnValue({
      data: { searchMode: 'hybrid', semantic: { toggleAvailable: false, executable: false } },
    });
    render(<SearchInput />);
    expect(semanticSwitch()).not.toBeInTheDocument();
  });

  it('hides it while capabilities are unknown — an unresolved profile cannot promise anything', () => {
    capabilitiesMock.mockReturnValue({ data: undefined });
    render(<SearchInput />);
    expect(semanticSwitch()).not.toBeInTheDocument();
  });

  it('never sends the flag it does not show, even after the profile changes', async () => {
    // The switch remembers its own state. A profile that stops offering it must not keep
    // sending a flag the user can no longer see or turn off.
    capabilitiesMock.mockReturnValue({
      data: { searchMode: 'hybrid', semantic: { toggleAvailable: true, executable: true } },
    });
    const onSearch = vi.fn();
    const { rerender } = render(<SearchInput onSearch={onSearch} />);
    await userEvent.click(semanticSwitch()!);

    capabilitiesMock.mockReturnValue({
      data: { searchMode: 'keyword', semantic: { toggleAvailable: false, executable: false } },
    });
    rerender(<SearchInput onSearch={onSearch} />);
    await userEvent.type(screen.getByRole('combobox'), 'sunset{Enter}');

    expect(onSearch).toHaveBeenCalledWith(expect.objectContaining({ semantic: false }));
  });
});

describe('a profile that offers the toggle', () => {
  beforeEach(() => {
    capabilitiesMock.mockReturnValue({
      data: { searchMode: 'hybrid', semantic: { toggleAvailable: true, executable: false } },
    });
  });

  it('renders it, off by default', () => {
    render(<SearchInput />);
    expect(semanticSwitch()).toHaveAttribute('aria-checked', 'false');
  });

  it('sends the flag once switched on', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.click(semanticSwitch()!);
    await userEvent.type(screen.getByRole('combobox'), 'a peaceful place{Enter}');
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ query: 'a peaceful place', semantic: true })
    );
  });

  it('re-runs the committed query on the results page when switched', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} committedQuery="the economy" />);
    await userEvent.click(semanticSwitch()!);
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ query: 'the economy', semantic: true, origin: 'edit' })
    );
  });

  it('does not search when there is no committed query to re-run', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.click(semanticSwitch()!);
    expect(onSearch).not.toHaveBeenCalled();
  });

  it('says the semantic half cannot run rather than answering with keyword results silently', () => {
    render(<SearchInput />);
    expect(screen.getByRole('switch').closest('[data-tooltip]')).toHaveAttribute(
      'data-tooltip',
      'Semantic matching is not active yet'
    );
  });

  it('drops the caveat once semantic retrieval is executable', () => {
    capabilitiesMock.mockReturnValue({
      data: { searchMode: 'hybrid', semantic: { toggleAvailable: true, executable: true } },
    });
    render(<SearchInput />);
    expect(screen.getByRole('switch').closest('[data-tooltip]')).toHaveAttribute(
      'data-tooltip',
      'Match on meaning as well as words'
    );
  });
});

describe('a search that arrived already semantic', () => {
  // Verified in a browser first: opening /search?q=auto&semantic=true ran a semantic
  // request while the switch rendered OFF, because the state was local to this
  // component. A control that contradicts the query it produced is the exact failure
  // this feature exists to remove.
  beforeEach(() => {
    capabilitiesMock.mockReturnValue({
      data: { searchMode: 'hybrid', semantic: { toggleAvailable: true, executable: false } },
    });
  });

  it('renders on when the shared filters already carry the flag (deep link, refresh)', () => {
    filtersMock.semantic = true;
    render(<SearchInput />);
    expect(semanticSwitch()).toHaveAttribute('aria-checked', 'true');
  });

  it('shows the semantic placeholder in that state, not the keyword one', () => {
    filtersMock.semantic = true;
    render(<SearchInput />);
    expect(screen.getByRole('combobox')).toHaveAttribute(
      'placeholder',
      'Search (e.g., a peaceful place)'
    );
  });

  it('publishes the flag to the shared filters when clicked, so the query sees it too', async () => {
    render(<SearchInput />);
    await userEvent.click(semanticSwitch()!);
    expect(setFiltersMock).toHaveBeenCalledWith({ semantic: true });
  });
});

describe('keyboard focus', () => {
  // WCAG 2.4.7: the input drops its own outline, so the pill around it has to show focus.
  // A `shadow-[…]/10` modifier used to stand in for that and rendered no visible ring.
  it('rings the pill while the input has focus', async () => {
    render(<SearchInput />);
    const pill = screen.getByRole('combobox').closest('.rounded-full');
    expect(pill).not.toHaveClass('ring-2');
    await userEvent.tab();
    expect(screen.getByRole('combobox')).toHaveFocus();
    expect(pill).toHaveClass('ring-2', 'ring-[var(--color-primary)]');
  });
});

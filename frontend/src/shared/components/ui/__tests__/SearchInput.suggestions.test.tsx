/**
 * The search bar's suggestion popup, as a combobox.
 *
 * What shipped before: slash commands only, **mouse-only**, every option hardcoded
 * `aria-selected={false}`, no `aria-activedescendant`, and a plain `<input>` rather than a
 * combobox — so a keyboard user could not reach the profile's own commands at all. Query
 * auto-completion is keyboard-first, which made that a functional gap and not only an
 * accessibility one.
 *
 * The single most important assertion here is `submits raw typed text when no row is active`:
 * most queries are typed straight through and never touch the list, so a popup that claimed
 * Enter would break the common case to serve the rare one.
 *
 * Ranking is tested without rendering in `features/search/__tests__/suggestions.test.ts`;
 * this file is about the DOM contract and the keyboard.
 */

import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
// Provider-wrapped render: the bar now runs a real `useQuery` for inline `@` value
// suggestions (`useValueTokens`), so a bare render has no QueryClient. The query stays
// DISABLED throughout this file because the stubbed capabilities report no
// `valueSuggestAvailable`, so nothing here is fetched.
import { render } from '@/test/utils';

const i18nStub = {
  t: (key: string, vars?: Record<string, unknown>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};
vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));

vi.mock('@/config/design-system', () => ({
  Dialog: ({ isOpen, children }: { isOpen: boolean; children: React.ReactNode }) =>
    isOpen ? <div>{children}</div> : null,
  Kbd: () => <span />,
  Tooltip: ({ children }: { children: React.ReactNode }) => <span>{children}</span>,
}));

/**
 * History is stubbed at the `me` data-plane boundary, not at `useSearchSuggestions`.
 *
 * Stubbing the hook would test the mock; stubbing the query leaves the real composition,
 * ranking, capping and section assembly in the assertion path.
 */
const historyMock = vi.fn();
const deleteEntryMock = vi.fn();
const clearAllMock = vi.fn();
vi.mock('@/features/me/api/searchStateHooks', () => ({
  useSearchHistory: (...args: unknown[]) => historyMock(...args),
  useDeleteSearchHistoryEntry: () => ({ mutate: deleteEntryMock }),
  useClearSearchHistory: () => ({ mutate: clearAllMock }),
}));

const capabilitiesMock = vi.fn();
const filtersMock = { semantic: false };
const setFocusedFacetFieldMock = vi.fn();
vi.mock('@/features/search/api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, useSearchCapabilities: () => capabilitiesMock() };
});
vi.mock('@/features/search/store', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    useSearchFilters: () => filtersMock,
    useSearchActions: () => ({
      setFilters: vi.fn(),
      setFocusedFacetField: setFocusedFacetFieldMock,
      setFiltersModalOpen: vi.fn(),
    }),
  };
});

import { SearchInput } from '../SearchInput';

const NOW = Date.parse('2026-08-29T12:00:00Z');
const hoursAgo = (h: number) => new Date(NOW - h * 3_600_000).toISOString();

const HISTORY = [
  { historyId: 'h1', query: 'sunset reel', executedAt: hoursAgo(1), filters: {} },
  { historyId: 'h2', query: 'sunset over water', executedAt: hoursAgo(2), filters: {} },
  { historyId: 'h3', query: 'concert crowd', executedAt: hoursAgo(3), filters: {} },
];

beforeEach(() => {
  vi.setSystemTime(NOW);
  historyMock.mockReturnValue({ data: HISTORY });
  capabilitiesMock.mockReturnValue({ data: undefined });
  deleteEntryMock.mockClear();
  clearAllMock.mockClear();
  setFocusedFacetFieldMock.mockClear();
});

const input = () => screen.getByRole('combobox');
const popup = () => screen.queryByRole('listbox');
const options = () => screen.queryAllByRole('option');

describe('the popup opens with recent searches', () => {
  it('shows nothing until the input is focused', () => {
    render(<SearchInput />);
    expect(popup()).not.toBeInTheDocument();
    expect(input()).toHaveAttribute('aria-expanded', 'false');
  });

  it('shows recent searches on focus, before any typing', async () => {
    render(<SearchInput />);
    await userEvent.click(input());
    expect(popup()).toBeInTheDocument();
    expect(input()).toHaveAttribute('aria-expanded', 'true');
    expect(options().map((o) => o.textContent)).toEqual([
      'sunset reel',
      'sunset over water',
      'concert crowd',
    ]);
  });

  it('does not fetch history until the popup can be seen', () => {
    render(<SearchInput />);
    expect(historyMock).toHaveBeenCalledWith(expect.any(Number), { enabled: false });
  });

  it('renders no popup for a user with no history', async () => {
    historyMock.mockReturnValue({ data: [] });
    render(<SearchInput />);
    await userEvent.click(input());
    expect(popup()).not.toBeInTheDocument();
  });
});

describe('typing hands off to completions', () => {
  it('narrows to prefix matches', async () => {
    render(<SearchInput />);
    await userEvent.type(input(), 'sunset o');
    expect(options().map((o) => o.textContent)).toEqual(['sunset over water']);
  });

  it('closes the popup when nothing matches, rather than showing an empty box', async () => {
    render(<SearchInput />);
    await userEvent.type(input(), 'zzzz');
    expect(popup()).not.toBeInTheDocument();
  });
});

describe('the keyboard model', () => {
  it('submits raw typed text when no row is active', async () => {
    // The property that protects the common case: nothing is selected until the user moves.
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), 'sunset{Enter}');
    expect(onSearch).toHaveBeenCalledWith({ query: 'sunset', semantic: false, origin: 'new' });
  });

  it('runs the row the arrows landed on', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.click(input());
    await userEvent.keyboard('{ArrowDown}{ArrowDown}{Enter}');
    expect(onSearch).toHaveBeenCalledWith({
      query: 'sunset over water',
      semantic: false,
      origin: 'new',
    });
  });

  it('tracks the active row through aria-activedescendant', async () => {
    render(<SearchInput />);
    await userEvent.click(input());
    expect(input()).not.toHaveAttribute('aria-activedescendant');

    await userEvent.keyboard('{ArrowDown}');
    const first = input().getAttribute('aria-activedescendant');
    expect(first).toBeTruthy();
    expect(document.getElementById(first!)).toHaveAttribute('aria-selected', 'true');

    await userEvent.keyboard('{ArrowDown}');
    expect(input().getAttribute('aria-activedescendant')).not.toBe(first);
  });

  it('marks exactly one option selected at a time', async () => {
    render(<SearchInput />);
    await userEvent.click(input());
    await userEvent.keyboard('{ArrowDown}');
    expect(options().filter((o) => o.getAttribute('aria-selected') === 'true')).toHaveLength(1);
  });

  it('closes on Escape and keeps the typed text', async () => {
    render(<SearchInput />);
    await userEvent.type(input(), 'sunset');
    expect(popup()).toBeInTheDocument();
    await userEvent.keyboard('{Escape}');
    expect(popup()).not.toBeInTheDocument();
    expect(input()).toHaveValue('sunset');
  });

  it('points aria-controls at the popup it opens', async () => {
    render(<SearchInput />);
    await userEvent.click(input());
    expect(input().getAttribute('aria-controls')).toBe(popup()!.id);
  });
});

describe('history management from the popup', () => {
  it('deletes one entry without running its search', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.click(input());
    await userEvent.click(screen.getByTestId('search-suggestion-remove-h1'));
    expect(deleteEntryMock).toHaveBeenCalledWith({ historyId: 'h1' });
    expect(onSearch).not.toHaveBeenCalled();
  });

  it('clears all history', async () => {
    render(<SearchInput />);
    await userEvent.click(input());
    await userEvent.click(screen.getByTestId('search-suggestions-clear-recent'));
    expect(clearAllMock).toHaveBeenCalledOnce();
  });
});

describe('slash commands', () => {
  const commands = [
    { commandId: 'rights', label: 'Rights', fieldIds: ['fld-rights'], description: 'By rights' },
  ];

  beforeEach(() => {
    capabilitiesMock.mockReturnValue({
      data: { inlineCommands: commands, semantic: { toggleAvailable: false, executable: false } },
    });
  });

  it('shows only commands for a leading slash — not history underneath', async () => {
    render(<SearchInput />);
    await userEvent.type(input(), '/');
    expect(options().map((o) => o.textContent)).toEqual(['RightsBy rights']);
  });

  it('is reachable by keyboard, which it was not before', async () => {
    render(<SearchInput />);
    await userEvent.type(input(), '/rig');
    await userEvent.keyboard('{ArrowDown}{Enter}');
    // A command names FIELDS, not values, so it reveals the control instead of filtering.
    expect(setFocusedFacetFieldMock).toHaveBeenCalledWith('fld-rights');
  });

  it('says so when the profile matches no such command', async () => {
    render(<SearchInput />);
    await userEvent.type(input(), '/nope');
    expect(screen.getByTestId('search-suggestions-no-command')).toBeInTheDocument();
  });

  it('treats a mid-string slash as an ordinary character', async () => {
    // `AC/DC`, `24/7` — popping a command menu over those would hijack the real query.
    historyMock.mockReturnValue({
      data: [{ historyId: 'h9', query: 'AC/DC live', executedAt: hoursAgo(1), filters: {} }],
    });
    render(<SearchInput />);
    await userEvent.type(input(), 'AC/DC');
    expect(within(popup()!).getByText('AC/DC live')).toBeInTheDocument();
  });
});

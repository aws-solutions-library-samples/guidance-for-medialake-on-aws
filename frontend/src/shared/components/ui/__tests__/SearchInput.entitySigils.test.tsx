/**
 * The `@` sigil carries entity selections too.
 *
 * `@topic` / `@topic:Politics` are compiled by the RESULTS ROUTE into `filters.entities`, so the
 * bar must leave them in the query text at submit — unlike `@format:mp4`, which it compiles into a
 * staged facet chip — and its `@` picker must offer the tenant's entity types after the facet fields, labelled as
 * filters on linked media.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';
import { render } from '@/test/utils';
import userEvent from '@testing-library/user-event';

const i18nStub = {
  t: (key: string, vars?: Record<string, unknown>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  locale: 'en',
};
vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/config/design-system', () => ({
  Dialog: ({ isOpen, children }: { isOpen: boolean; children: React.ReactNode }) =>
    isOpen ? <div>{children}</div> : null,
  Kbd: () => <span />,
  Tooltip: ({ children }: { children: React.ReactNode }) => <span>{children}</span>,
}));
vi.mock('@/features/me/api/searchStateHooks', () => ({
  useSearchHistory: () => ({ data: [] }),
  useDeleteSearchHistoryEntry: () => ({ mutate: vi.fn() }),
  useClearSearchHistory: () => ({ mutate: vi.fn() }),
}));
const postMock = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    api: { ...(actual.api as object), post: (...args: unknown[]) => postMock(...args) },
  };
});
const capabilitiesMock = vi.fn();
vi.mock('@/features/search/api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, useSearchCapabilities: () => capabilitiesMock() };
});
vi.mock('@/features/entities/api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    useEntityTypes: () => ({
      status: 'success',
      data: [
        { id: 'topic', displayName: 'Topic', pluralDisplayName: 'Topics' },
        { id: 'person', displayName: 'Person', pluralDisplayName: 'People' },
      ],
    }),
  };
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
vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: (value: unknown) => value }));

import { SearchInput } from '../SearchInput';

const FORMAT = 'fld-system-asset-format';
const CAPABILITIES = {
  status: 'success',
  data: {
    profile: { profileId: 'p1' },
    valueSuggestAvailable: true,
    suggestFieldIds: [FORMAT],
    facets: [{ fieldId: FORMAT, control: 'multiselect', label: 'Format' }],
    scope: {
      defaultScope: 'auto',
      userSelectable: true,
      available: ['auto', 'assets', 'entities', 'all'],
    },
  },
};

beforeEach(() => {
  postMock.mockReset();
  capabilitiesMock.mockReturnValue(CAPABILITIES);
  postMock.mockResolvedValue({
    data: { fields: [{ fieldId: FORMAT, label: 'Format', values: ['mp4'] }], degradations: [] },
  });
});

const input = () => screen.getByRole('combobox');

describe('@ entity tokens at submit', () => {
  it('sends @<type>:<name> in the query for the route; compiles the facet token', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@topic:Politics @format:mp4 election');
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    await userEvent.keyboard('{Enter}');

    // The entity token travels in the query (the route compiles it); the box keeps the words,
    // as it does for the facet token.
    expect(onSearch).toHaveBeenCalledWith({
      query: 'election @topic:Politics',
      semantic: false,
      origin: 'new',
      facetValues: { [FORMAT]: ['mp4'] },
    });
    expect(input()).toHaveValue('election');
  });

  it('a bare @<type> is an entity selection, not an unresolved facet value', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@topic election{Enter}');
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ query: '@topic election', facetValues: undefined })
    );
  });
});

describe('the @ picker', () => {
  it('offers the entity types beside the facet fields on a bare @', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '@');
    await waitFor(() => expect(screen.queryAllByRole('option').length).toBeGreaterThan(0));
    const labels = screen.getAllByRole('option').map((o) => o.textContent ?? '');
    expect(labels.some((l) => l.includes('Topic') && l.includes('@topic'))).toBe(true);
    expect(labels.some((l) => l.includes('Format'))).toBe(true);
  });

  it('picking an entity type writes @<type>: and stays in the box', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '@');
    await waitFor(() => expect(screen.queryAllByRole('option').length).toBeGreaterThan(0));
    const topic = screen
      .getAllByRole('option')
      .find((o) => (o.textContent ?? '').includes('@topic'));
    expect(topic).toBeTruthy();
    await userEvent.click(topic!);
    expect(input()).toHaveValue('@topic:');
  });
});

describe('the @ picker presents linked-entity filters as media filters', () => {
  it('lists facet fields first and labels entity types as media linked to them', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '@');
    await waitFor(() => expect(screen.queryAllByRole('option').length).toBeGreaterThan(0));
    const labels = screen.getAllByRole('option').map((o) => o.textContent ?? '');
    const format = labels.findIndex((l) => l.includes('Format'));
    const topic = labels.findIndex((l) => l.includes('@topic'));
    expect(format).toBeGreaterThanOrEqual(0);
    expect(topic).toBeGreaterThan(format);
    expect(labels[topic]).toContain('SUGGESTIONS.MEDIA_LINKED_TYPE_HINT');
    expect(screen.getByText('SUGGESTIONS.MEDIA_LINKED_TO_TYPE')).toBeInTheDocument();
    expect(screen.queryByText('SUGGESTIONS.ENTITY_TYPES')).not.toBeInTheDocument();
  });
});

describe('Tab completes a sigil token', () => {
  const options = () => screen.getAllByRole('option');
  const selected = () => options().findIndex((o) => o.getAttribute('aria-selected') === 'true');

  beforeEach(() => {
    // No value suggestions, so the candidates are only what the fragment names.
    postMock.mockResolvedValue({ data: { fields: [], degradations: [] } });
  });

  it('with ONE candidate left, Tab completes it', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '@top');
    await waitFor(() => expect(options()).toHaveLength(1));
    await userEvent.keyboard('{Tab}');
    expect(input()).toHaveValue('@topic:');
    expect(input()).toHaveFocus();
  });

  it('with several candidates, Tab walks down (Shift+Tab up) and Enter picks', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '@');
    await waitFor(() => expect(options().length).toBeGreaterThan(1));
    expect(selected()).toBe(-1);
    await userEvent.keyboard('{Tab}');
    expect(selected()).toBe(0);
    await userEvent.keyboard('{Tab}');
    expect(selected()).toBe(1);
    await userEvent.keyboard('{Shift>}{Tab}{/Shift}');
    expect(selected()).toBe(0);
    expect(input()).toHaveFocus();
    await userEvent.keyboard('{Tab}{Enter}');
    // Rows: Format (field), then Topic, Person (linked-entity filters). Back to 0, down to 1.
    expect(input()).toHaveValue('@topic:');
  });

  it('works on the # side too', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '#per');
    await waitFor(() => expect(options()).toHaveLength(1));
    await userEvent.keyboard('{Tab}');
    expect((input() as HTMLInputElement).value.startsWith('#person')).toBe(true);
  });

  it('outside a token, Tab is not captured', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), 'sunset');
    await userEvent.keyboard('{Tab}');
    expect(input()).toHaveValue('sunset');
  });
});

describe('Enter in a value token: facet and entity tokens behave the same', () => {
  const staged = () => screen.queryByTestId('search-staged-filter-chips');

  it.each([
    ['facet', 'sunset @format:mp4', { query: 'sunset', facetValues: { [FORMAT]: ['mp4'] } }],
    ['@ entity', 'sunset @topic:Politics', { query: 'sunset @topic:Politics' }],
    ['# entity', 'sunset #person:Kessler', { query: 'sunset #person:Kessler' }],
  ])('%s: the first Enter stages a chip, the second searches', async (_kind, text, sent) => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), text);
    await userEvent.keyboard('{Enter}');
    expect(onSearch).not.toHaveBeenCalled();
    // No trailing space left behind where the token was.
    expect(input()).toHaveValue('sunset');
    expect(staged()).not.toBeNull();

    await userEvent.keyboard('{Enter}');
    expect(onSearch).toHaveBeenCalledWith(expect.objectContaining(sent));
    expect(staged()).toBeNull();
  });

  it('a staged entity chip can be removed before searching', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), 'sunset @topic:Politics{Enter}');
    await userEvent.click(screen.getByRole('button', { name: /FILTERS\.REMOVE_CHIP_ENTITY/ }));
    expect(screen.queryByRole('button', { name: /FILTERS\.REMOVE_CHIP_ENTITY/ })).toBeNull();
    await userEvent.click(input());
    await userEvent.keyboard('{Enter}');
    expect(onSearch).toHaveBeenCalledWith(expect.objectContaining({ query: 'sunset' }));
  });
});

describe('case does not matter', () => {
  it.each([
    ['@Topic:Politics', 'sunset @topic:Politics'],
    ['@TOPIC:Politics', 'sunset @topic:Politics'],
    ['#Person:Kessler', 'sunset #person:Kessler'],
  ])('%s is the same entity token as its lower-case form', async (token, query) => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), `sunset ${token}{Enter}{Enter}`);
    expect(onSearch).toHaveBeenCalledWith(expect.objectContaining({ query }));
  });

  it('MP4 and mp4 are one filter, staged once', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@Format:MP4{Enter}');
    await userEvent.type(input(), '@format:mp4{Enter}{Enter}');
    expect(onSearch).toHaveBeenCalledTimes(1);
    expect(onSearch.mock.calls[0][0].facetValues[FORMAT]).toHaveLength(1);
  });
});

describe('after a search, entity tokens show as chips, not text', () => {
  it('keeps them out of the box and sends them again on an edit', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} committedQuery="election @topic:Politics" />);
    await waitFor(() => expect(input()).toHaveValue('election'));
    await userEvent.type(input(), ' night{Enter}');
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ query: 'election night @topic:Politics', origin: 'edit' })
    );
  });
});

describe('names with spaces and names being typed', () => {
  const PEOPLE = [
    { entityId: 'entity-kessler', name: 'R.T. Kessler', entityTypeId: 'person' },
    { entityId: 'entity-wendt', name: 'Wendt', entityTypeId: 'person' },
  ];
  const lookups = () =>
    postMock.mock.calls
      .map((c) => c[1] as { q?: string; types?: string[] })
      .filter((b) => b?.types?.includes('entity'))
      .map((b) => b.q);

  beforeEach(() => {
    postMock.mockImplementation(async (_url: string, body: { q?: string; types?: string[] }) => {
      if (body?.types?.includes('entity')) {
        const words = (body.q ?? '').toLowerCase().split(/\s+/).filter(Boolean);
        const items = PEOPLE.filter((p) =>
          words.some((w) => p.name.toLowerCase().replace(/\./g, '').includes(w))
        );
        return { data: { items } };
      }
      return { data: { fields: [], degradations: [] } };
    });
  });

  const options = () => screen.queryAllByRole('option').map((o) => o.textContent ?? '');

  it('keeps offering the name after a space, instead of closing mid-name', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '#person:RT Ke');
    await waitFor(() => expect(options().some((o) => o.includes('R.T. Kessler'))).toBe(true));
    expect(lookups()).toContain('RT Ke');
  });

  it('sends initials mid-typing as indexed (R.T → RT)', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '#person:R.T');
    await waitFor(() => expect(lookups()).toContain('RT'));
  });

  it('Enter joins the longest known name and leaves the rest as text', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '#person:RT Kessler election');
    await waitFor(() => expect(options().some((o) => o.includes('R.T. Kessler'))).toBe(true));
    await userEvent.keyboard('{Enter}');
    expect(onSearch).not.toHaveBeenCalled();
    expect(input()).toHaveValue('election');
    expect(screen.getByTestId('search-staged-filter-chips')).toHaveTextContent('R.T. Kessler');
    await userEvent.keyboard('{Enter}');
    expect(onSearch).toHaveBeenCalledWith(
      expect.objectContaining({ query: 'election #person:"R.T. Kessler"' })
    );
  });

  it('picking a shorter name from the run keeps the words after it', async () => {
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '#person:Wendt election');
    const wendt = await waitFor(() => {
      const row = screen.getAllByRole('option').find((o) => o.textContent?.includes('Wendt'));
      expect(row).toBeTruthy();
      return row!;
    });
    await userEvent.click(wendt);
    expect(input()).toHaveValue('election');
    expect(screen.getByTestId('search-staged-filter-chips')).toHaveTextContent('Wendt');
  });
});

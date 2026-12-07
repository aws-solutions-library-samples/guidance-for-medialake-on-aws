/**
 * Inline `@` value filters in the search bar.
 *
 * The picker is stubbed at the **HTTP boundary** (`@/shared/api`), not at `useValueTokens`:
 * stubbing the hook would test the mock, whereas stubbing the POST leaves the real request
 * shape, the real normalization of the two response forms, the real grouping, the real
 * resolution of a bare value to its owning field, and the real compilation into
 * `filters.values` in the assertion path. Those are exactly the parts that can be wrong.
 *
 * Ranking and compilation are also tested without rendering — `features/search/tokens.test.ts`
 * and `suggestions.test.ts`. This file is about the DOM contract and the round trip.
 */

import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render } from '@/test/utils';

const i18nStub = {
  // Honours `defaultValue` the way i18next does, because that is how `facetLabel` resolves a
  // field's heading: key first, then the server's label as the default. A stub that echoed the
  // key would make the group headings unassertable — and the heading is the only thing that
  // distinguishes the same value under two different fields.
  t: (key: string, vars?: Record<string, unknown>) => {
    if (vars && typeof vars.defaultValue === 'string') return vars.defaultValue;
    return vars ? `${key} ${Object.values(vars).join(' ')}` : key;
  },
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

// No history: it keeps the popup to value rows alone, which is the point of the
// `@`-owns-the-popup rule and makes the option list unambiguous to assert on.
vi.mock('@/features/me/api/searchStateHooks', () => ({
  useSearchHistory: () => ({ data: [] }),
  useDeleteSearchHistoryEntry: () => ({ mutate: vi.fn() }),
  useClearSearchHistory: () => ({ mutate: vi.fn() }),
}));

const postMock = vi.fn();
// Partial mock: `@/shared/api` also exports `createQueryKeys`, which the asset feature's
// key factories call at module load. Replacing the whole module breaks the import graph.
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
const storeMocks = vi.hoisted(() => ({
  setFocusedFacetField: vi.fn(),
  setFiltersModalOpen: vi.fn(),
}));

vi.mock('@/features/search/store', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return {
    ...actual,
    useSearchFilters: () => ({ semantic: false }),
    useSearchActions: () => ({
      setFilters: vi.fn(),
      setFocusedFacetField: storeMocks.setFocusedFacetField,
      setFiltersModalOpen: storeMocks.setFiltersModalOpen,
    }),
  };
});

// Debounce out of the way: this file is about what the picker does with a response, and the
// delay itself is `useDebouncedValue`'s own tested behaviour.
vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: (value: unknown) => value }));

import { SearchInput } from '../SearchInput';

const FORMAT = 'fld-system-asset-format';
const SHOT = 'fld-system-segment-shot-type';

const CAPABILITIES = {
  data: {
    profile: { profileId: 'p1' },
    valueSuggestAvailable: true,
    suggestFieldIds: [FORMAT, SHOT],
  },
};

/** The broad response shape: one group per suggestible field, profile order preserved. */
const BROAD = {
  data: {
    fields: [
      { fieldId: FORMAT, label: 'Format', values: ['mp4', 'mov'] },
      { fieldId: SHOT, label: 'Shot Type', values: ['medium'] },
    ],
    degradations: [],
  },
};

beforeEach(() => {
  postMock.mockReset();
  capabilitiesMock.mockReturnValue(CAPABILITIES);
  postMock.mockResolvedValue(BROAD);
  storeMocks.setFocusedFacetField.mockReset();
  storeMocks.setFiltersModalOpen.mockReset();
});

const input = () => screen.getByRole('combobox');
const options = () => screen.queryAllByRole('option');
/** Staged filter chips, under the bar — the form a committed filter takes before the search runs. */
const stagedChips = () =>
  [...document.querySelectorAll('[data-testid^="search-filter-chip-"]')].map((c) =>
    (c.getAttribute('data-testid') ?? '').replace('search-filter-chip-', '')
  );

describe('the picker opens on a word-boundary @', () => {
  it('groups values by field, using the field name as the heading', async () => {
    render(<SearchInput />);
    await userEvent.type(input(), '@m');

    await waitFor(() => expect(options()).toHaveLength(3));
    expect(options().map((o) => o.textContent)).toEqual(['mp4', 'mov', 'medium']);
    // Headings are what disambiguate a value that exists on two fields.
    expect(screen.getByText('Format')).toBeInTheDocument();
    expect(screen.getByText('Shot Type')).toBeInTheDocument();
  });

  it('asks for every suggestible field in ONE request, by omitting fieldId', async () => {
    // Acceptance 2. `fieldId` omitted is what makes the cost independent of field count —
    // sending it per field would put a request per field behind every debounce interval.
    // (The debounce is stubbed out in this file, so there is one call per prefix; the point
    // asserted here is that there is not one call per FIELD.)
    render(<SearchInput />);
    await userEvent.type(input(), '@m');

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const calls = postMock.mock.calls.filter(([path]) => path === 'search/suggestions');
    expect(calls.every(([, body]) => !('fieldId' in body))).toBe(true);
    // Two keystrokes (`@`, then `m`) over two suggestible fields: 2 requests, not 4.
    expect(calls).toHaveLength(2);
    expect(calls[calls.length - 1][1]).toMatchObject({ prefix: 'm', profileId: 'p1' });
  });

  it('threads an AbortSignal, so an abandoned keystroke cancels its aggregation', async () => {
    render(<SearchInput />);
    await userEvent.type(input(), '@m');
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [, , requestOptions] = postMock.mock.calls[0];
    expect(requestOptions.signal).toBeInstanceOf(AbortSignal);
  });

  it('does not open on an @ inside a word', async () => {
    // An email address is not a filter.
    render(<SearchInput />);
    await userEvent.type(input(), 'mail me@example');
    expect(postMock).not.toHaveBeenCalled();
    expect(options()).toHaveLength(0);
  });

  it('offers nothing when the profile does not advertise value suggestion', async () => {
    // Acceptance 6's sibling: the affordance comes from the contract, not from probing.
    capabilitiesMock.mockReturnValue({ data: { valueSuggestAvailable: false } });
    render(<SearchInput />);
    await userEvent.type(input(), '@m');
    expect(postMock).not.toHaveBeenCalled();
    expect(options()).toHaveLength(0);
  });
});

describe('committing a value', () => {
  it('turns the token into a staged CHIP and does NOT run the search', async () => {
    // Choosing a filter value is not choosing to search. The token is an input gesture; once the
    // value is chosen the thing the user has is a filter, so it leaves the box and takes the same
    // chip form a filter has everywhere else — carrying the FIELD, so `mp4` cannot be mistaken for
    // another field's `mp4`.
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@m');
    await waitFor(() => expect(options()).toHaveLength(3));

    await userEvent.keyboard('{ArrowDown}{Enter}');

    await waitFor(() => expect(stagedChips()).toEqual([`${FORMAT}-mp4`]));
    expect(input()).toHaveValue('');
    expect(onSearch).not.toHaveBeenCalled();
  });

  it('applies a staged chip on submit, and stops showing it as staged', async () => {
    // The chip does not move: the results header draws the SAME filter from the URL once applied,
    // so keeping it staged too would put every filter on screen twice.
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@m');
    await waitFor(() => expect(options()).toHaveLength(3));
    await userEvent.keyboard('{ArrowDown}{Enter}');
    await waitFor(() => expect(stagedChips()).toEqual([`${FORMAT}-mp4`]));

    await userEvent.keyboard('{Enter}');

    expect(onSearch).toHaveBeenCalledWith({
      query: '',
      semantic: false,
      origin: 'new',
      facetValues: { [FORMAT]: ['mp4'] },
    });
    expect(stagedChips()).toEqual([]);
  });

  it('drops a staged chip when it is removed, without searching', async () => {
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@m');
    await waitFor(() => expect(options()).toHaveLength(3));
    await userEvent.keyboard('{ArrowDown}{Enter}');
    await waitFor(() => expect(stagedChips()).toEqual([`${FORMAT}-mp4`]));

    await userEvent.click(
      screen.getByTestId(`search-filter-chip-${FORMAT}-mp4`).querySelector('button')!
    );

    expect(stagedChips()).toEqual([]);
    expect(onSearch).not.toHaveBeenCalled();
  });

  it('sends the staged filter alongside the query text', async () => {
    // Acceptance 3. The filter travels as `facetValues` and the words travel as `query`; the token
    // syntax appears in neither.
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@m');
    await waitFor(() => expect(options()).toHaveLength(3));
    await userEvent.keyboard('{ArrowDown}{Enter}');
    // The commit must have landed before typing resumes. Asserted rather than assumed: when the
    // caret was restored in a `requestAnimationFrame` this raced the keystrokes and the query
    // came out scrambled (`unsets`), intermittently.
    await waitFor(() => expect(stagedChips()).toEqual([`${FORMAT}-mp4`]));
    await userEvent.type(input(), 'sunset{Enter}');

    expect(onSearch).toHaveBeenCalledWith({
      query: 'sunset',
      semantic: false,
      origin: 'new',
      facetValues: { [FORMAT]: ['mp4'] },
    });
  });

  it('leaves only the words in the box, so the filter is on screen once', async () => {
    // Acceptance 5. The token BECOMES the chip; leaving it in the box too would mean removing the
    // chip could not clear it and the next submit would silently reapply it.
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '@m');
    await waitFor(() => expect(options()).toHaveLength(3));
    await userEvent.keyboard('{ArrowDown}{Enter}');
    await waitFor(() => expect(stagedChips()).toEqual([`${FORMAT}-mp4`]));
    await userEvent.type(input(), 'sunset{Enter}');

    expect(input()).toHaveValue('sunset');
  });

  it('keeps an UNRESOLVED token in the box, since it is still query text', async () => {
    postMock.mockResolvedValue({ data: { fields: [], degradations: [] } });
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '@nonsense sunset{Enter}');

    expect(input()).toHaveValue('@nonsense sunset');
  });
});

describe('typing a token without using the picker', () => {
  it('resolves a bare value against what the picker fetched', async () => {
    // The submit path costs no request: the evidence is the response already rendered.
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@mov');
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    await userEvent.keyboard('{Enter}');

    expect(onSearch).toHaveBeenCalledWith({
      query: '',
      semantic: false,
      origin: 'new',
      facetValues: { [FORMAT]: ['mov'] },
    });
  });

  it('leaves an unresolvable token as literal query text', async () => {
    // Acceptance 6. Not an error, and not silently dropped — it behaves exactly as it did
    // before this feature existed.
    postMock.mockResolvedValue({ data: { fields: [], degradations: [] } });
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@nonsense sunset{Enter}');

    expect(onSearch).toHaveBeenCalledWith({
      query: '@nonsense sunset',
      semantic: false,
      origin: 'new',
      facetValues: undefined,
    });
  });

  it('still submits raw text when no token is present', async () => {
    // The property that protects the common case, restated for this wiring: nothing about
    // token support may change what a plain query sends.
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), 'sunset over bay{Enter}');

    expect(onSearch).toHaveBeenCalledWith({
      query: 'sunset over bay',
      semantic: false,
      origin: 'new',
      facetValues: undefined,
    });
  });
});

describe('the field-qualified form', () => {
  it('asks for one field once the user has named it, by a label it has learned', async () => {
    // The label is typeable because it was learned from a broad response earlier in the
    // session — see the note on `fieldLabels` in `useValueTokens` for why that cache exists
    // and why values are deliberately not cached the same way.
    render(<SearchInput />);
    await userEvent.type(input(), '@m');
    await waitFor(() => expect(screen.getByText('Format')).toBeInTheDocument());

    postMock.mockResolvedValue({ data: { fieldId: FORMAT, values: ['mp4'], degradations: [] } });
    await userEvent.clear(input());
    await userEvent.type(input(), '@Format:m');

    await waitFor(() => {
      const named = postMock.mock.calls.filter(([, body]) => body.fieldId !== undefined);
      expect(named.length).toBeGreaterThan(0);
      expect(named[named.length - 1][1]).toMatchObject({ fieldId: FORMAT, prefix: 'm' });
    });
  });

  it('accepts the minted id, which is the form the picker itself writes', async () => {
    postMock.mockResolvedValue({ data: { fieldId: FORMAT, values: ['mp4'], degradations: [] } });
    render(<SearchInput />);
    await userEvent.type(input(), `@${FORMAT}:m`);

    await waitFor(() => {
      const named = postMock.mock.calls.filter(([, body]) => body.fieldId !== undefined);
      expect(named.length).toBeGreaterThan(0);
      expect(named[named.length - 1][1]).toMatchObject({ fieldId: FORMAT, prefix: 'm' });
    });
  });

  it('does not fall back to every field when the named field is unknown', async () => {
    // Answering a narrow question with every field's values would read as the bogus field
    // having matched everything. The bare-token phase (`@bogus`, before the `:`) legitimately
    // queries; what must never happen is a broad query for `@bogus:…`.
    render(<SearchInput />);
    await userEvent.type(input(), '@bogus:m');

    const afterColon = postMock.mock.calls.filter(([, body]) =>
      String(body.prefix).startsWith('m')
    );
    expect(afterColon).toHaveLength(0);
    expect(options()).toHaveLength(0);
  });
});

describe('a bare @ lists the profile facet fields (field-first)', () => {
  // The profile exposes many facets; only a couple are value-suggestible. A bare `@` must
  // surface the FIELDS by friendly name — the "connect @ to the whole profile" fix — rather
  // than the two fields the server value-suggests.
  const FIELD_CAPS = {
    data: {
      profile: { profileId: 'p1' },
      valueSuggestAvailable: true,
      suggestFieldIds: [FORMAT, SHOT],
      facets: [
        { fieldId: 'asset.status', control: 'multiselect' },
        { fieldId: 'asset.format', control: 'multiselect' },
        { fieldId: 'fld-system-asset-video-duration', control: 'range' },
      ],
    },
  };

  it('shows a field row per profile facet, by friendly name', async () => {
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    render(<SearchInput />);
    await userEvent.type(input(), '@');

    // Three FIELD rows (one per facet), not the two value-suggestible fields' values — the
    // popup is now field-first discovery across the whole profile.
    await waitFor(() => expect(options()).toHaveLength(3));
  });

  it('names the field INLINE and neither opens the modal nor searches', async () => {
    // Picking a field is a step toward a filter, not a filter and not a search. It rewrites the
    // token as `@<fieldId>:` and leaves the caret inside it, so the popup fills with that field's
    // values and the next choice happens in the same list.
    //
    // This used to strip the token, open the filters modal and submit — the only way to reach a
    // value list while the server refused to enumerate 12 of this profile's 14 multiselect
    // facets. It answered a keystroke with a modal and searched a half-stated intent.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@');
    await waitFor(() => expect(options().length).toBeGreaterThan(0));

    await userEvent.click(options()[0]);

    // The FRIENDLY name, not the id: the user picked "Asset.status" from the menu and has to look
    // at this while choosing a value. Only the characters the grammar rejects are replaced.
    expect(input()).toHaveValue('@Asset-status:');
    expect(storeMocks.setFiltersModalOpen).not.toHaveBeenCalled();
    expect(onSearch).not.toHaveBeenCalled();
  });

  it('still sends a RANGE field to the modal, which is where two bounds can be typed', async () => {
    // Not an exception grudgingly kept: a range value is a pair of bounds, so there is no term
    // list to inline and the server refuses to aggregate one. Two number inputs is what that
    // control is, and the modal is where it lives.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    render(<SearchInput />);
    await userEvent.type(input(), '@');
    await waitFor(() => expect(options()).toHaveLength(3));

    await userEvent.click(options()[2]);

    expect(storeMocks.setFocusedFacetField).toHaveBeenCalledWith('fld-system-asset-video-duration');
    expect(storeMocks.setFiltersModalOpen).toHaveBeenCalledWith(true);
  });

  it('a value typed in another case is staged as the corpus spells it', async () => {
    // `MP4` typed by hand, `mp4` in the corpus: the chip and the filter carry `mp4`, so the chip
    // reads like the facet's own value. (The server also matches regardless of case.)
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    postMock.mockResolvedValue({
      data: { fieldId: 'asset.format', values: ['mp4', 'mov'], degradations: [] },
    });
    render(<SearchInput />);
    await userEvent.type(input(), '@asset.format:MP4');
    await waitFor(() => expect(options().map((o) => o.textContent)).toContain('mp4'));
    await userEvent.keyboard('{Enter}');
    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4']));
  });

  it('takes SEVERAL values for one field, then searches on Enter', async () => {
    // Multi-select end to end, and the reason the field stays on offer after a value is chosen.
    // The second token is appended rather than replacing the first, and `compileValueTokens`
    // collects both into one field's list.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    postMock.mockResolvedValue({
      data: { fieldId: 'asset.format', values: ['mp4', 'mov'], degradations: [] },
    });
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@');
    await waitFor(() => expect(options()).toHaveLength(3));
    await userEvent.click(options()[1]);
    await waitFor(() => expect(input()).toHaveValue('@Asset-format:'));

    // The named field's values, fetched because naming a facet is now enough.
    await waitFor(() => expect(options()).toHaveLength(2));
    await userEvent.click(options()[0]);
    // The chip replaces the token: the field prefix is gone from the box too, because the field
    // has been answered.
    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4']));
    expect(input()).toHaveValue('');

    // Still the same field's values, with no `@` retyped — this is the sticky list. `mp4` is gone
    // from it: a chosen value is not offered again, which is what makes the list converge.
    await waitFor(() => expect(options().map((o) => o.textContent)).toEqual(['mov']));
    await userEvent.click(options()[0]);
    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4', 'asset.format-mov']));
    expect(onSearch).not.toHaveBeenCalled();

    await userEvent.keyboard('{Enter}');
    expect(onSearch).toHaveBeenCalledWith({
      query: '',
      semantic: false,
      origin: 'new',
      facetValues: { 'asset.format': ['mp4', 'mov'] },
    });
  });

  it('stops offering a value once it is chosen, so it cannot be added twice', async () => {
    // Reproduced in the browser, not in review: highlight the row with ArrowDown and press Enter
    // twice and the same value was appended again —
    // `sunset @asset.status:active @asset.status:active`. The compiled FILTER was still right,
    // because `compileValueTokens` de-duplicates, but the input read as broken.
    //
    // Dropping chosen values from the list is also what makes multi-select converge: the list
    // shrinks as values are taken.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    postMock.mockResolvedValue({
      data: { fieldId: 'asset.format', values: ['mp4', 'mov'], degradations: [] },
    });
    render(<SearchInput />);
    await userEvent.type(input(), 'sunset @asset.format:');
    await waitFor(() => expect(options()).toHaveLength(2));

    await userEvent.keyboard('{ArrowDown}{Enter}');
    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4']));
    // The words survive; only the token is consumed, and no space is left where it was.
    expect(input()).toHaveValue('sunset');

    // `mp4` is spent; only `mov` is still on offer.
    await waitFor(() => expect(options().map((o) => o.textContent)).toEqual(['mov']));

    // So a second highlight-and-commit takes the OTHER value rather than repeating the first.
    await userEvent.keyboard('{ArrowDown}{Enter}');
    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4', 'asset.format-mov']));
  });

  it('searches on the Enter after a list commit, once the values are spent', async () => {
    // The two-Enter rule has to survive the KEYBOARD path too, not just typing: commit a value
    // from the list with ArrowDown+Enter, and the next Enter must run the search rather than
    // being swallowed by the popup that is still open.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    postMock.mockResolvedValue({
      data: { fieldId: 'asset.format', values: ['mp4'], degradations: [] },
    });
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), 'sunset @asset.format:mp4');
    await waitFor(() => expect(options()).toHaveLength(1));

    // Highlight the row, so the listbox owns Enter.
    await userEvent.keyboard('{ArrowDown}');
    await userEvent.keyboard('{Enter}');
    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4']));

    await userEvent.keyboard('{Enter}');
    expect(input()).toHaveValue('sunset');
    expect(onSearch).toHaveBeenCalledWith({
      query: 'sunset',
      semantic: false,
      origin: 'new',
      facetValues: { 'asset.format': ['mp4'] },
    });
  });

  it('resolves the FRIENDLY field name the picker writes back to its field', async () => {
    // The load-bearing half of showing a friendly name in the box: if `@Asset-format:mp4` does not
    // resolve, the picker writes a token that compiles to nothing and the filter silently does not
    // apply. Resolution has to know the label the MENU showed, which no suggestion response
    // carries for a facet the server never value-suggested.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@Asset-format:mp4');

    await userEvent.keyboard('{Enter}');

    // Staged under the FIELD ID, which is what the server filters on.
    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4']));
    expect(input()).toHaveValue('');
  });

  it('still accepts the raw field id, so an existing token keeps working', async () => {
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    render(<SearchInput onSearch={vi.fn()} />);
    await userEvent.type(input(), '@asset.format:mp4');

    await userEvent.keyboard('{Enter}');

    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4']));
  });

  it('Enter turns a TYPED value into a chip rather than searching, and searches next', async () => {
    // The free-form path: type the value, Enter turns it into a chip, Enter again runs the search.
    // One Enter used to do both, so a filter reached the server the instant its value was finished
    // being typed.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    const onSearch = vi.fn();
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), '@asset.format:mp4');

    await userEvent.keyboard('{Enter}');
    await waitFor(() => expect(stagedChips()).toEqual(['asset.format-mp4']));
    expect(input()).toHaveValue('');
    expect(onSearch).not.toHaveBeenCalled();

    await userEvent.keyboard('{Enter}');
    expect(onSearch).toHaveBeenCalledWith({
      query: '',
      semantic: false,
      origin: 'new',
      facetValues: { 'asset.format': ['mp4'] },
    });
  });

  it('matches FIELD NAMES on a typed fragment, so a field below the cap is reachable', async () => {
    // The bare `@` menu is capped, so most of a 24-facet profile can only be reached by typing —
    // and typing searched VALUES only, so `@dur` hunted for a value called `dur` and found nothing
    // while "Duration" sat unreachable. Both readings of a fragment are legitimate, so both are
    // offered.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    // No value matches `dur`, which isolates the field match.
    postMock.mockResolvedValue({ data: { fields: [], degradations: [] } });
    render(<SearchInput />);
    await userEvent.type(input(), '@dur');

    // The label is the humanized id here: `facetLabel` resolves a translation key first, and this
    // suite's i18n stub has none, so it falls back — which is also why the fragment is matched
    // against the field ID as well as the label.
    await waitFor(() =>
      expect(options().map((o) => o.textContent)).toEqual(['Fld system asset video duration'])
    );
  });

  it('offers values BEFORE fields, since completing a value is the commoner gesture', async () => {
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    postMock.mockResolvedValue({
      data: { fields: [{ fieldId: 'asset.format', label: 'Format', values: ['mp4'] }] },
    });
    render(<SearchInput />);
    await userEvent.type(input(), '@format');

    // The value row first, then the field row that also matched the fragment.
    await waitFor(() =>
      expect(options().map((o) => o.textContent)).toEqual(['mp4', 'Asset.format'])
    );
  });

  it('still value-completes once a fragment is typed (@m), leaving the field list', async () => {
    // Field-first is only the EMPTY `@`. Typing keeps the existing value path, so `@mp4` style
    // filtering is untouched.
    capabilitiesMock.mockReturnValue(FIELD_CAPS);
    render(<SearchInput />);
    await userEvent.type(input(), '@m');

    await waitFor(() =>
      expect(postMock.mock.calls.some(([path]) => path === 'search/suggestions')).toBe(true)
    );
  });
});

describe('the value section belongs to the @ token alone', () => {
  // Needs facets so a bare `@` is the field-first popup, which is the state that seeds the
  // leaking cache entry: the row list comes from capabilities, but the suggestions query is
  // still active with an empty fragment, so it fetches and caches under `prefix: ''`.
  const LEAK_CAPS = {
    data: {
      profile: { profileId: 'p1' },
      valueSuggestAvailable: true,
      suggestFieldIds: [FORMAT, SHOT],
      facets: [
        { fieldId: 'asset.status', control: 'multiselect' },
        { fieldId: 'asset.format', control: 'multiselect' },
      ],
    },
  };

  it('does not keep showing values once the @ is gone', async () => {
    // Regression. The suggestions query is disabled when no token is active, but react-query
    // still returns whatever is cached under the CURRENT key — and a bare `@` caches under the
    // same key an inactive input computes (`prefix: ''`, `field: null`). So after clearing the
    // `@` and typing an ordinary word, the popup went on rendering that response's values,
    // showing Asset Type where recents and completions belong.
    capabilitiesMock.mockReturnValue(LEAK_CAPS);
    render(<SearchInput />);

    await userEvent.type(input(), '@');
    await waitFor(() => expect(options().length).toBeGreaterThan(0));
    // Let the empty-fragment fetch land, so the poisoned cache entry exists.
    await waitFor(() =>
      expect(postMock.mock.calls.some(([path]) => path === 'search/suggestions')).toBe(true)
    );

    await userEvent.clear(input());
    await userEvent.type(input(), 'news');

    // History is stubbed empty in this file, so the correct outcome is no options at all.
    await waitFor(() => expect(options()).toHaveLength(0));
    expect(screen.queryByText('mp4')).not.toBeInTheDocument();
    expect(screen.queryByText('medium')).not.toBeInTheDocument();
  });

  it('brings the field list back when a new @ is typed', async () => {
    // The guard must gate on the token, not disable the feature.
    capabilitiesMock.mockReturnValue(LEAK_CAPS);
    render(<SearchInput />);

    await userEvent.type(input(), '@');
    await waitFor(() => expect(options()).toHaveLength(2));

    await userEvent.clear(input());
    await waitFor(() => expect(options()).toHaveLength(0));

    await userEvent.type(input(), '@');
    await waitFor(() => expect(options()).toHaveLength(2));
  });
});

describe('the filters button has to reach the route that renders the modal', () => {
  const onSearch = vi.fn();

  beforeEach(() => onSearch.mockReset());

  it('submits as well as setting the flag, so activation off the results route lands somewhere', async () => {
    // Regression. This bar is in the global top bar on every page, but SearchFilterModal is
    // rendered BY the results route. Setting the store flag alone did nothing visible
    // elsewhere, and the flag persisted — so the modal sprang open unprompted the next time
    // the user navigated to /search. Submitting is what carries the request to the route
    // that can honour it.
    render(<SearchInput onSearch={onSearch} />);

    await userEvent.click(screen.getByRole('button', { name: /filter/i }));

    expect(storeMocks.setFiltersModalOpen).toHaveBeenCalledWith(true);
    expect(onSearch).toHaveBeenCalledTimes(1);
  });

  it('submits the CURRENT query, so opening filters never changes what was searched', async () => {
    render(<SearchInput onSearch={onSearch} />);
    await userEvent.type(input(), 'news');

    await userEvent.click(screen.getByRole('button', { name: /filter/i }));

    expect(onSearch).toHaveBeenCalledTimes(1);
    expect(onSearch.mock.calls[0][0]).toMatchObject({ query: 'news' });
  });
});

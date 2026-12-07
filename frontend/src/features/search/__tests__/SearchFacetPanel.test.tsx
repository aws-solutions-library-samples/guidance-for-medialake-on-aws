/**
 * SearchFacetPanel — dynamic facet rendering tests.
 *
 * Renders whatever facets the backend returns: multiselect → checkbox list;
 * range → min/max inputs. No hardcoded facet list. Selections call the store
 * actions.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

import { SearchFacetPanel } from '../components/SearchFacetPanel';
import type { SearchFacets } from '../types';

const facets: SearchFacets = {
  type: {
    control: 'multiselect',
    fieldType: 'enum',
    values: [
      { value: 'video', count: 12 },
      { value: 'image', count: 5 },
    ],
  },
  created_at: {
    control: 'range',
    fieldType: 'date',
    range: { min: 1000, max: 2000 },
  },
};

afterEach(cleanup);

describe('SearchFacetPanel', () => {
  it('renders nothing when there are no facets (honest degradation)', () => {
    const { container } = render(
      <SearchFacetPanel
        facets={undefined}
        facetValues={{}}
        facetRanges={{}}
        onToggleValue={vi.fn()}
        onSetRange={vi.fn()}
      />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('renders a multiselect facet as a checkbox list with counts', () => {
    render(
      <SearchFacetPanel
        facets={facets}
        facetValues={{}}
        facetRanges={{}}
        onToggleValue={vi.fn()}
        onSetRange={vi.fn()}
      />
    );
    expect(screen.getByTestId('facet-type')).toBeInTheDocument();
    expect(screen.getByText('video')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
    expect(screen.getByText('image')).toBeInTheDocument();
  });

  it('toggles a multiselect value through the store action', async () => {
    const onToggleValue = vi.fn();
    render(
      <SearchFacetPanel
        facets={facets}
        facetValues={{}}
        facetRanges={{}}
        onToggleValue={onToggleValue}
        onSetRange={vi.fn()}
      />
    );
    // The bucket value labels the checkbox; click the labelled control.
    const checkboxes = screen.getAllByRole('checkbox');
    await userEvent.click(checkboxes[0]);
    expect(onToggleValue).toHaveBeenCalledWith('type', 'video');
  });

  it('renders a range facet as min/max inputs and reports changes', async () => {
    const onSetRange = vi.fn();
    render(
      <SearchFacetPanel
        facets={facets}
        facetValues={{}}
        facetRanges={{}}
        onToggleValue={vi.fn()}
        onSetRange={onSetRange}
      />
    );
    const min = screen.getByLabelText(/RANGE_MIN/);
    await userEvent.type(min, '5');
    expect(onSetRange).toHaveBeenCalledWith('created_at', expect.objectContaining({ min: '5' }));
  });

  it('asks for a translation keyed on the FIELD ID, not the backend label', () => {
    // The backend's `label` is the binding's logical name — one string per tenant, in
    // whatever language its author typed — so rendering it directly is unlocalizable.
    // The heading must go through the field-id key, with the label demoted to the
    // fallback. `t` here echoes its key, so the key itself is what renders.
    render(
      <SearchFacetPanel
        facets={{
          'content.documentKind': {
            control: 'multiselect',
            fieldType: 'enum',
            label: 'Result Type',
            values: [{ value: 'asset', count: 3 }],
          },
        }}
        facetValues={{}}
        facetRanges={{}}
        onToggleValue={vi.fn()}
        onSetRange={vi.fn()}
      />
    );
    // Dots flattened into one segment: i18next's `keySeparator` is '.', so the
    // unflattened form asked for a nested path no locale file has.
    //
    // The mocked `t` echoes `key + defaultValue`, so one assertion pins both halves of
    // the contract: the lookup is keyed on the FIELD ID, and the backend label is
    // demoted to the fallback rather than being what renders.
    expect(
      screen.getByRole('heading', { name: 'search:FACETS.CONTENT_DOCUMENT_KIND Result Type' })
    ).toBeInTheDocument();
  });
});

/** Local helper for the collapse tests below; the older cases render inline. */
function renderPanel(over: Partial<React.ComponentProps<typeof SearchFacetPanel>> = {}) {
  render(
    <SearchFacetPanel
      facets={facets}
      facetValues={{}}
      facetRanges={{}}
      onToggleValue={vi.fn()}
      onSetRange={vi.fn()}
      {...over}
    />
  );
}

describe('a long facet is collapsed, and a selected value is never hidden', () => {
  /**
   * The server returns up to 50 buckets and the panel rendered all of them, so one
   * high-cardinality facet — tags, speaker, codec — became a scroll that buried every facet
   * below it. Buckets arrive ordered by document count, so the visible slice is the most-used
   * values rather than an arbitrary prefix.
   */
  const many: SearchFacets = {
    tags: {
      control: 'multiselect',
      label: 'Tags',
      values: Array.from({ length: 20 }, (_, i) => ({ value: `t${i}`, count: 20 - i })),
    },
  };

  it('shows only the top values and offers the rest', () => {
    renderPanel({ facets: many });
    expect(screen.getByText('t0')).toBeInTheDocument();
    expect(screen.queryByText('t15')).not.toBeInTheDocument();
    expect(screen.getByTestId('search-facet-toggle-tags')).toBeInTheDocument();
  });

  it('reveals everything on expand and collapses again', async () => {
    renderPanel({ facets: many });
    await userEvent.click(screen.getByTestId('search-facet-toggle-tags'));
    expect(screen.getByText('t15')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('search-facet-toggle-tags'));
    expect(screen.queryByText('t15')).not.toBeInTheDocument();
  });

  it('keeps a SELECTED value visible past the cut', () => {
    // Hiding an applied filter leaves the results narrowed with no on-screen cause — the
    // failure the active-filter chips exist to prevent, reintroduced in the panel.
    renderPanel({ facets: many, facetValues: { tags: ['t17'] } });
    expect(screen.getByText('t17')).toBeInTheDocument();
  });

  it('offers no toggle when the facet is short enough to render whole', () => {
    renderPanel({
      facets: {
        tags: { control: 'multiselect', label: 'Tags', values: [{ value: 'a', count: 1 }] },
      },
    });
    expect(screen.queryByTestId('search-facet-toggle-tags')).not.toBeInTheDocument();
  });
});

describe('the presence control', () => {
  /**
   * "Untagged assets" (plan item 12).
   *
   * The reason this cannot be a checkbox in the value list: a `terms` aggregation only returns
   * buckets for documents that HAVE the field, so "no value" is not a bucket. It is the
   * complement of the whole facet.
   */
  const props = {
    facets,
    facetValues: {},
    facetRanges: {},
    onToggleValue: vi.fn(),
    onSetRange: vi.fn(),
  };

  it('is not rendered at all when the caller cannot handle it', () => {
    // A control that appears to work and changes nothing is worse than no control — the
    // failure the removed Asset/Clip pill had.
    render(<SearchFacetPanel {...props} />);
    expect(screen.queryByTestId('facet-presence-type-missing')).not.toBeInTheDocument();
  });

  it('offers both modes on every facet, including a range one', () => {
    // "Has no capture date" is as real a question as "has no tags", so this is not
    // multiselect-only.
    render(<SearchFacetPanel {...props} onSetPresence={vi.fn()} />);
    expect(screen.getByTestId('facet-presence-type-exists')).toBeInTheDocument();
    expect(screen.getByTestId('facet-presence-type-missing')).toBeInTheDocument();
    expect(screen.getByTestId('facet-presence-created_at-missing')).toBeInTheDocument();
  });

  it('reports the mode that was clicked', async () => {
    const onSetPresence = vi.fn();
    render(<SearchFacetPanel {...props} onSetPresence={onSetPresence} />);
    await userEvent.click(screen.getByTestId('facet-presence-type-missing'));
    expect(onSetPresence).toHaveBeenCalledWith('type', 'missing');
  });

  it('reports null when the active mode is clicked again, so it is undoable in place', async () => {
    const onSetPresence = vi.fn();
    render(
      <SearchFacetPanel
        {...props}
        facetPresence={{ type: 'missing' }}
        onSetPresence={onSetPresence}
      />
    );
    await userEvent.click(screen.getByTestId('facet-presence-type-missing'));
    expect(onSetPresence).toHaveBeenCalledWith('type', null);
  });

  it('marks the active mode pressed, and only that one', async () => {
    render(
      <SearchFacetPanel {...props} facetPresence={{ type: 'missing' }} onSetPresence={vi.fn()} />
    );
    expect(screen.getByTestId('facet-presence-type-missing')).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    // `aria-pressed` rather than `aria-checked`: a radio group promises exactly one option is
    // always chosen, and here neither being chosen is the normal state.
    expect(screen.getByTestId('facet-presence-type-exists')).toHaveAttribute(
      'aria-pressed',
      'false'
    );
  });
});

describe('SearchFacetPanel entity facets', () => {
  it('shows a known entity by name and keeps the id as the value it filters on', async () => {
    const { rememberEntityNames } = await import('../entityNames');
    const { QueryClient, QueryClientProvider } = await import('@tanstack/react-query');
    rememberEntityNames([{ id: 'entity-aaa', name: 'Harbor Lights Festival' }]);
    const onToggleValue = vi.fn();
    render(
      <QueryClientProvider client={new QueryClient()}>
        <SearchFacetPanel
          facets={{
            'asset.entities': {
              control: 'multiselect',
              values: [{ value: 'entity-aaa', count: 4 }],
            },
          }}
          facetValues={{}}
          facetRanges={{}}
          onToggleValue={onToggleValue}
          onSetRange={vi.fn()}
        />
      </QueryClientProvider>
    );
    await userEvent.click(screen.getByText('Harbor Lights Festival'));
    expect(onToggleValue).toHaveBeenCalledWith('asset.entities', 'entity-aaa');
  });

  it('leaves other facets showing their raw values', () => {
    render(
      <SearchFacetPanel
        facets={{ codec: { control: 'multiselect', values: [{ value: 'entity-like', count: 1 }] } }}
        facetValues={{}}
        facetRanges={{}}
        onToggleValue={vi.fn()}
        onSetRange={vi.fn()}
      />
    );
    expect(screen.getByText('entity-like')).toBeTruthy();
  });
});

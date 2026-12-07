/**
 * Entity selections are their own kind of chip: `Entity: …` / `Type: …`,
 * never a facet's field label, because the PROFILE decides what the selection does to media.
 * Removing one edits that token out of the query; under `assetCombination: none` the row says
 * the selection is not narrowing media.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));
vi.mock('../entityNames', () => ({
  useEntityNames: () => ({ 'entity-1': 'Dana Rivers' }),
}));

import { SearchFilterChips } from '../components/SearchFilterChips';

afterEach(cleanup);

const noop = () => {};
const tokens = [
  { raw: '#person:"Dana Rivers"', entityId: 'entity-1', label: 'Dana Rivers' },
  { raw: '#topic', typeId: 'topic', label: 'topic' },
];

function renderChips(extra: Partial<React.ComponentProps<typeof SearchFilterChips>> = {}) {
  const onRemoveEntity = vi.fn();
  render(
    <SearchFilterChips
      facetValues={{}}
      facetRanges={{}}
      onRemoveValue={noop}
      onRemoveRange={noop}
      onClearAll={noop}
      entities={tokens}
      onRemoveEntity={onRemoveEntity}
      entityTypeLabels={{ topic: 'Topic' }}
      {...extra}
    />
  );
  return { onRemoveEntity };
}

describe('entity chips', () => {
  it('render a named entity as Entity: and a type as Type:, not as a facet', () => {
    renderChips();
    expect(screen.getByTestId('search-filter-chip-entity-entity-1').textContent).toContain(
      'FILTERS.CHIP_ENTITY Dana Rivers'
    );
    expect(screen.getByTestId('search-filter-chip-entity-topic').textContent).toContain(
      'FILTERS.CHIP_ENTITY_TYPE Topic'
    );
    expect(screen.queryByText(/FILTERS\.CHIP asset\.entities/)).toBeNull();
  });

  it('removing one hands back the exact token text so the query can drop it', async () => {
    const { onRemoveEntity } = renderChips();
    await userEvent.click(
      screen.getByRole('button', { name: /FILTERS\.REMOVE_CHIP_ENTITY .*Dana Rivers/ })
    );
    expect(onRemoveEntity).toHaveBeenCalledWith('#person:"Dana Rivers"');
  });

  it('say so when the profile does not narrow media with them', () => {
    renderChips({ entityAssetCombination: 'none' });
    expect(screen.getByTestId('search-filter-entities-not-narrowing').textContent).toBe(
      'FILTERS.ENTITIES_NOT_NARROWING'
    );
  });

  it('say nothing extra when the profile narrows media (the default)', () => {
    renderChips({ entityAssetCombination: 'and' });
    expect(screen.queryByTestId('search-filter-entities-not-narrowing')).toBeNull();
  });

  it('are not rendered without a way to remove them', () => {
    render(
      <SearchFilterChips
        facetValues={{}}
        facetRanges={{}}
        onRemoveValue={noop}
        onRemoveRange={noop}
        onClearAll={noop}
        entities={tokens}
      />
    );
    expect(screen.queryByTestId('search-filter-chips')).toBeNull();
  });
});

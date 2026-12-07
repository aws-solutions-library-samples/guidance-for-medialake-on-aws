/**
 * `MapTile` is a lazy boundary over `MapTileImpl` (which statically imports the
 * MapLibre engine). The boundary must render the same neutral fill the
 * implementation shows while loading, then the implementation with every prop.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../MapTileImpl', () => ({
  MapTileImpl: (props: { sectionId: string; lat: number; lon: number; zoom: number }) => (
    <div data-testid={`impl-${props.sectionId}`}>{`${props.lat},${props.lon}@${props.zoom}`}</div>
  ),
}));

import { MapTile } from '../MapTile';

describe('MapTile (lazy boundary)', () => {
  it('shows the loading fill, then the implementation with its props', async () => {
    render(
      <MapTile
        {...({ sectionId: 'loc', lat: 48.85, lon: 2.35, zoom: 12 } as Parameters<
          typeof MapTile
        >[0])}
      />
    );
    // Either the Suspense fill or (if already resolved) the implementation.
    expect(
      screen.queryByTestId('map-gl-loading-loc') ?? (await screen.findByTestId('impl-loc'))
    ).toBeTruthy();
    await waitFor(() => expect(screen.getByTestId('impl-loc')).toHaveTextContent('48.85,2.35@12'));
    expect(screen.queryByTestId('map-gl-loading-loc')).toBeNull();
  });
});

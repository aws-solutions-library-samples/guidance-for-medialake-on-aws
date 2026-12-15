/**
 * `MapTile` is a lazy boundary over `MapTileImpl` (which statically imports the
 * MapLibre engine). The boundary must render the same neutral fill the
 * implementation shows while loading, then the implementation with every prop.
 */
import { render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { MapTileProps } from '../MapTile';

vi.mock('../MapTileImpl', () => ({
  MapTileImpl: (props: MapTileProps) => (
    <div data-testid={`impl-${props.sectionId}`}>
      {props.markers.map((marker) => `${marker.id}:${marker.lat},${marker.lon}`).join(' ')}
      {`@${props.zoom}`}
    </div>
  ),
}));

import { MapTile } from '../MapTile';

describe('MapTile (lazy boundary)', () => {
  it('shows the loading fill, then the implementation with its props', async () => {
    render(
      <MapTile
        sectionId="loc"
        markers={[
          { id: 'anchor', lat: 48.85, lon: 2.35, label: 'Paris', anchor: true },
          { id: 'stage', lat: 48.86, lon: 2.36, label: 'Stage', index: 1 },
        ]}
        styleUrl="/v1/entities/maps/style"
        zoom={12}
        onZoomChange={() => {}}
      />
    );
    // Either the Suspense fill or (if already resolved) the implementation.
    expect(
      screen.queryByTestId('map-gl-loading-loc') ?? (await screen.findByTestId('impl-loc'))
    ).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByTestId('impl-loc')).toHaveTextContent(
        'anchor:48.85,2.35 stage:48.86,2.36@12'
      )
    );
    expect(screen.queryByTestId('map-gl-loading-loc')).toBeNull();
  });
});

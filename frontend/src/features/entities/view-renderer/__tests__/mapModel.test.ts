/**
 * The map's marker model, size preset and multi-point geometry:
 * one numbered pin per LOCATED counterpart, the size preset's literal classes, the fit, the
 * clustering and the split — all pure, so all table-testable without WebGL.
 */

import { describe, expect, it } from 'vitest';
import type { RelationshipSectionRow } from '../../api';
import {
  CLUSTER_RADIUS_PX,
  boundsOfPoints,
  clusterPoints,
  fitPoints,
  splitZoomFor,
} from '../support/geoExtent';
import {
  ANCHOR_MARKER_ID,
  anchorMarkerOf,
  relatedPageSizeOf,
  relatedPointsOf,
} from '../support/mapModel';
import {
  DEFAULT_MAP_SIZE,
  MAP_SIZE_PRESETS,
  MAP_TILE_SIZE_CLASS,
  mapSizeOf,
} from '../support/mapSize';
import { MAP_ZOOM } from '../support/supportSectionModel';
import type { ViewSectionDefinition } from '../types';

function row(
  relationshipId: string,
  counterpartId: string,
  geo: { lat: number; lon: number } | null,
  metadata: Record<string, unknown> = {},
  extra: Partial<RelationshipSectionRow['counterpart']> = {}
): RelationshipSectionRow {
  return {
    relationshipId,
    relationshipType: 'depicts',
    direction: 'incoming',
    counterpart: {
      entityId: counterpartId,
      title: `Place ${counterpartId}`,
      entityTypeId: 'location',
      tombstone: false,
      geo,
      ...extra,
    },
    metadata,
  };
}

// Mockup B's three shooting locations: two near each other, one far away.
const STREET = { lat: 34.05, lon: -118.25 };
const STAGE_12 = { lat: 34.14, lon: -118.35 };
const BACKLOT = { lat: 33.75, lon: -84.39 };

describe('relatedPointsOf — markers from rows with geo', () => {
  it('draws one numbered pin per located counterpart, in row order', () => {
    const { markers, unlocated } = relatedPointsOf(
      [
        row('r1', 'street', STREET, { depictionScope: 'exterior' }),
        row('r2', 'stage-12', STAGE_12, { depictionScope: 'interior' }),
        row('r3', 'backlot', BACKLOT, { depictionScope: 'full' }),
      ],
      'depictionScope',
      'Untitled'
    );
    expect(unlocated).toBe(0);
    expect(markers.map(({ id, index, category, slot }) => ({ id, index, category, slot }))).toEqual(
      [
        { id: 'street', index: 1, category: 'exterior', slot: 1 },
        { id: 'stage-12', index: 2, category: 'interior', slot: 2 },
        { id: 'backlot', index: 3, category: 'full', slot: 5 },
      ]
    );
    expect(markers[0]).toMatchObject({ ...STREET, label: 'Place street' });
  });

  it('folds several edges to ONE counterpart into one pin that keeps every period', () => {
    const { markers } = relatedPointsOf(
      [
        row('r1', 'stage-12', STAGE_12, { startDate: '2009-01-01', endDate: '2011-01-01' }),
        row('r2', 'stage-12', STAGE_12, { startDate: '2021-01-01', endDate: '2021-06-01' }),
      ],
      null,
      'Untitled'
    );
    expect(markers).toHaveLength(1);
    expect(markers[0].periods).toHaveLength(2);
  });

  it('numbers without gaps where an unlocated counterpart sat, and counts it', () => {
    const { markers, unlocated } = relatedPointsOf(
      [row('r1', 'street', STREET), row('r2', 'nowhere', null), row('r3', 'backlot', BACKLOT)],
      null,
      'Untitled'
    );
    expect(markers.map((marker) => [marker.id, marker.index])).toEqual([
      ['street', 1],
      ['backlot', 2],
    ]);
    expect(unlocated).toBe(1);
  });

  it('skips a tombstoned counterpart and a point that is not WGS-84', () => {
    const { markers } = relatedPointsOf(
      [
        row('r1', 'gone', STREET, {}, { tombstone: true }),
        row('r2', 'bad', { lat: 120, lon: 0 }),
        row('r3', 'backlot', BACKLOT),
      ],
      null,
      'Untitled'
    );
    expect(markers.map((marker) => marker.id)).toEqual(['backlot']);
  });
});

describe('the anchor marker', () => {
  it('is the page entity’s own point, and never collides with a counterpart id', () => {
    expect(anchorMarkerOf(STREET, '')).toEqual({
      id: ANCHOR_MARKER_ID,
      ...STREET,
      label: '',
      anchor: true,
    });
    expect(anchorMarkerOf(null, '')).toBeNull();
  });
});

describe('relatedPageSizeOf — one page, default 25, max 100', () => {
  it.each([
    [undefined, 25],
    [10, 10],
    [100, 100],
    [500, 100],
    [0, 1],
  ])('pageSize %s → %s', (pageSize, expected) => {
    expect(
      relatedPageSizeOf(
        pageSize === undefined
          ? { relationshipType: 'depicts' }
          : { relationshipType: 'depicts', pageSize }
      )
    ).toBe(expected);
  });
});

describe('the size preset — `section.style?.size`', () => {
  const map = (size?: string): ViewSectionDefinition =>
    ({ id: 'm', component: 'map', ...(size ? { style: { size } } : {}) }) as ViewSectionDefinition;

  it('maps each preset to LITERAL height classes, defaulting to standard', () => {
    expect(MAP_SIZE_PRESETS).toEqual(['compact', 'standard', 'hero']);
    expect(DEFAULT_MAP_SIZE).toBe('standard');
    expect(mapSizeOf(map())).toBe('standard');
    expect(mapSizeOf(map('compact'))).toBe('compact');
    expect(mapSizeOf(map('hero'))).toBe('hero');
    // An unknown value is not a size — the closed enum is the enforcement.
    expect(mapSizeOf(map('huge'))).toBe('standard');
    expect(MAP_TILE_SIZE_CLASS.compact.collapsed).toBe('h-[200px]');
    expect(MAP_TILE_SIZE_CLASS.standard.collapsed).toBe('h-[320px]');
    expect(MAP_TILE_SIZE_CLASS.hero.collapsed).toBe('h-[520px]');
    // The expand is always taller than the collapsed box.
    for (const size of MAP_SIZE_PRESETS) {
      const px = (value: string) => Number(/h-\[(\d+)px\]/.exec(value)?.[1]);
      expect(px(MAP_TILE_SIZE_CLASS[size].expanded)).toBeGreaterThan(
        px(MAP_TILE_SIZE_CLASS[size].collapsed)
      );
    }
  });
});

describe('fitPoints — the view that shows every marker', () => {
  const viewport = { width: 560, height: 320 };

  it('one marker is the single-pin card: that point at the default zoom', () => {
    expect(fitPoints([STREET], viewport)).toEqual({ ...STREET, zoom: MAP_ZOOM.default });
  });

  it('several markers centre on their extent, zoomed out far enough to hold them all', () => {
    const view = fitPoints([STREET, STAGE_12, BACKLOT], viewport);
    expect(view).not.toBeNull();
    // The near pair ↔ the far pin is ~34°: continental scale, well below street scale.
    expect(view!.zoom).toBeLessThan(6);
    expect(view!.lon).toBeGreaterThan(BACKLOT.lon - 40);
    expect(view!.lon).toBeLessThan(BACKLOT.lon);
    // The two near pins alone fit far closer than the three together.
    expect(fitPoints([STREET, STAGE_12], viewport)!.zoom).toBeGreaterThan(view!.zoom);
  });

  it('several markers on ONE coordinate are a point, not a degenerate box', () => {
    expect(boundsOfPoints([BACKLOT, BACKLOT])).toBeNull();
    expect(fitPoints([BACKLOT, BACKLOT], viewport)).toEqual({ ...BACKLOT, zoom: MAP_ZOOM.default });
  });

  it('opens a box along one parallel instead of refusing it', () => {
    const bounds = boundsOfPoints([
      { lat: 10, lon: 0 },
      { lat: 10, lon: 5 },
    ]);
    expect(bounds).not.toBeNull();
    expect(bounds![1]).toBeLessThan(bounds![3]);
  });

  it('is null with nothing to show', () => {
    expect(fitPoints([], viewport)).toBeNull();
  });
});

describe('clusterPoints / splitZoomFor — colliding pins group and split', () => {
  const pins = [
    { id: 'street', ...STREET },
    { id: 'stage-12', ...STAGE_12 },
    { id: 'backlot', ...BACKLOT },
  ];

  it('groups the two near pins at a continental zoom and keeps the far one apart', () => {
    const clusters = clusterPoints(pins, 4);
    expect(clusters.map((cluster) => cluster.members.map((member) => member.id))).toEqual([
      ['street', 'stage-12'],
      ['backlot'],
    ]);
    // Stable identity from the member ids, drawn at the members' mean position.
    expect(clusters[0].id).toBe('street+stage-12');
    expect(clusters[0].lat).toBeCloseTo((STREET.lat + STAGE_12.lat) / 2, 6);
  });

  it('splits as the zoom rises — every world distance doubles per level', () => {
    expect(clusterPoints(pins, 14)).toHaveLength(3);
    const split = splitZoomFor(pins.slice(0, 2), 4);
    expect(split).not.toBeNull();
    expect(clusterPoints(pins.slice(0, 2), split!)).toHaveLength(2);
    expect(clusterPoints(pins.slice(0, 2), split! - 1)).toHaveLength(1);
  });

  it('cannot split pins on one coordinate — null, not a loop', () => {
    expect(
      splitZoomFor(
        [
          { id: 'a', ...BACKLOT },
          { id: 'b', ...BACKLOT },
        ],
        4
      )
    ).toBeNull();
  });

  it('uses a radius of about one pin', () => {
    expect(CLUSTER_RADIUS_PX).toBeGreaterThanOrEqual(24);
    expect(CLUSTER_RADIUS_PX).toBeLessThanOrEqual(40);
  });
});

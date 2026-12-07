/**
 * `geoExtent` — turning a provider extent into a map view.
 *
 * The load-bearing case is a COUNTRY: Amazon Location answers "United States" with
 * `Position` = Washington DC and `MapView` = the whole continental box, so a map built
 * from the point alone shows a city and calls it the country. These are the real
 * values the live service returned for those queries.
 */

import { describe, expect, it } from 'vitest';
import { MAP_ZOOM } from '../support/supportSectionModel';
import {
  boundsCenter,
  toBounds,
  viewForPlace,
  zoomForBounds,
  type Bounds,
} from '../support/geoExtent';

// Live ALS values (geo-places Geocode).
const US: Bounds = [-124.749, 24.5018, -66.9406, 49.3845];
const FRANCE: Bounds = [-5.1406, 41.33374, 9.5602, 51.08906];
const PARIS_CITY: Bounds = [2.22383, 48.81571, 2.4698, 48.90248];
const US_POINT = { lat: 38.89036, lon: -77.03196 }; // Washington DC — what ALS returns
const TILE = { width: 380, height: 380 }; // the header map panel

describe('toBounds', () => {
  it('accepts a valid WGS-84 box', () => {
    expect(toBounds([...US])).toEqual(US);
  });

  it.each([
    ['too few members', [1, 2, 3]],
    ['zero width', [10, 0, 10, 20]],
    ['south at or above north', [0, 30, 10, 20]],
    ['longitude out of range', [-200, 0, 10, 20]],
    ['latitude out of range', [0, -100, 10, 20]],
    ['non-numeric', ['a', 0, 1, 2]],
    ['not an array', { west: 1 }],
    ['absent', null],
  ])('rejects %s', (_label, value) => {
    expect(toBounds(value)).toBeNull();
  });
});

describe('boundsCenter', () => {
  it('is the middle of the box, NOT the provider point', () => {
    const c = boundsCenter(US);
    expect(c.lon).toBeCloseTo(-95.845, 2);
    expect(c.lat).toBeCloseTo(36.943, 2);
    // ~1500km from the representative point, which is the whole bug in one assertion.
    expect(Math.abs(c.lon - US_POINT.lon)).toBeGreaterThan(15);
  });
});

describe('zoomForBounds', () => {
  it('gives a country a country-scale zoom and a city a city-scale one', () => {
    const us = zoomForBounds(US, TILE.width, TILE.height);
    const fr = zoomForBounds(FRANCE, TILE.width, TILE.height);
    const paris = zoomForBounds(PARIS_CITY, TILE.width, TILE.height);
    expect(us).toBeLessThanOrEqual(3);
    expect(fr).toBeGreaterThanOrEqual(us);
    expect(fr).toBeLessThanOrEqual(6);
    // A city box is a much closer view than a country box — the ordering is the point.
    expect(paris).toBeGreaterThan(fr);
    expect(paris).toBeGreaterThan(us);
  });

  it('stays inside the map’s own zoom range', () => {
    const world = zoomForBounds([-180, -85, 180, 85], TILE.width, TILE.height);
    const pinpoint = zoomForBounds([2.2944, 48.8583, 2.2945, 48.8584], TILE.width, TILE.height);
    expect(world).toBeGreaterThanOrEqual(MAP_ZOOM.min);
    expect(pinpoint).toBeLessThanOrEqual(MAP_ZOOM.max);
  });

  it('zooms out for a bigger viewport-relative box, in for a smaller one', () => {
    const small = zoomForBounds(FRANCE, 200, 200);
    const large = zoomForBounds(FRANCE, 800, 800);
    expect(large).toBeGreaterThan(small);
  });
});

describe('viewForPlace', () => {
  it('prefers the extent — a country centres on the country, not on its capital', () => {
    const view = viewForPlace(US_POINT, [...US], TILE);
    expect(view).not.toBeNull();
    expect(view!.lat).toBeCloseTo(36.943, 2);
    expect(view!.lon).toBeCloseTo(-95.845, 2);
    expect(view!.zoom).toBeLessThanOrEqual(3);
    // Explicitly NOT the DC point the provider handed back.
    expect(view!.lon).not.toBeCloseTo(US_POINT.lon, 1);
  });

  it('falls back to the point at the default zoom when there is no extent', () => {
    const view = viewForPlace(US_POINT, null, TILE);
    expect(view).toEqual({ ...US_POINT, zoom: MAP_ZOOM.default });
  });

  it('falls back to the point when the extent is malformed', () => {
    const view = viewForPlace(US_POINT, [0, 30, 10, 20], TILE);
    expect(view).toEqual({ ...US_POINT, zoom: MAP_ZOOM.default });
  });

  it('is null when there is neither a point nor an extent', () => {
    expect(viewForPlace(null, null, TILE)).toBeNull();
  });

  it('uses the extent even with no point at all', () => {
    const view = viewForPlace(null, [...PARIS_CITY], TILE);
    expect(view).not.toBeNull();
    expect(view!.lat).toBeCloseTo(48.859, 2);
  });
});

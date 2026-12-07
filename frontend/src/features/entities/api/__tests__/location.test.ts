/**
 * Pure helpers of the location API module.
 *
 * `collectGpsEntries` is what makes "use the primary asset's GPS" work without
 * the client learning every extractor's spelling; the code helpers are how the
 * editor tells "lookup is not deployed here" from a transient failure.
 */

import { describe, expect, it } from 'vitest';
import { ApiError } from '@/shared/api';
import {
  collectGpsEntries,
  coordinateErrorMessage,
  isLookupUnavailable,
  LOCATION_FIELDS,
} from '../location';

function apiError(code: string, message = 'boom', status = 400): ApiError {
  return new ApiError({ status, error: { code, message } } as never);
}

describe('collectGpsEntries', () => {
  it('gathers libvips-prefixed GPS keys from any depth under any namespace', () => {
    const asset = {
      id: 'a-1',
      metadata: {
        'sch-system-asset-image': {
          descriptive: {
            exif: {
              'exif-ifd0-Make': 'Canon',
              'exif-ifd3-GPSLatitude': '48/1 51/1 3013/100 (…)',
              'exif-ifd3-GPSLatitudeRef': 'N (…)',
              'exif-ifd3-GPSLongitude': '2/1 17/1 4013/100 (…)',
              'exif-ifd3-GPSLongitudeRef': 'E (…)',
            },
          },
        },
      },
    };
    expect(collectGpsEntries(asset)).toEqual({
      'exif-ifd3-GPSLatitude': '48/1 51/1 3013/100 (…)',
      'exif-ifd3-GPSLatitudeRef': 'N (…)',
      'exif-ifd3-GPSLongitude': '2/1 17/1 4013/100 (…)',
      'exif-ifd3-GPSLongitudeRef': 'E (…)',
    });
  });

  it('keeps a Pillow GPSInfo block whole', () => {
    const info = { 1: 'N', 2: [48, 51, 30.13], 3: 'E', 4: [2, 17, 40.13] };
    expect(collectGpsEntries({ exif: { GPSInfo: info } })).toEqual({ GPSInfo: info });
  });

  it('is null when nothing GPS-like exists, so the affordance can hide', () => {
    expect(collectGpsEntries({ metadata: { width: 100, exif: { Make: 'X' } } })).toBeNull();
    expect(collectGpsEntries(undefined)).toBeNull();
    expect(collectGpsEntries('string')).toBeNull();
  });

  it('does not recurse forever on deep structures', () => {
    let deep: Record<string, unknown> = { GPSLatitude: 1 };
    for (let i = 0; i < 20; i += 1) deep = { nested: deep };
    // Deeper than the walk's ceiling: nothing found, but no stack overflow.
    expect(collectGpsEntries(deep)).toBeNull();
  });
});

describe('error classification', () => {
  it('treats GEO-001 and GEO-002 as lookup-unavailable, nothing else', () => {
    expect(isLookupUnavailable(apiError('GEO-001', 'x', 404))).toBe(true);
    expect(isLookupUnavailable(apiError('GEO-002', 'x', 503))).toBe(true);
    expect(isLookupUnavailable(apiError('GEO-003'))).toBe(false);
    expect(isLookupUnavailable(new Error('network'))).toBe(false);
  });

  it('surfaces the GEO-003 message inline and nothing else', () => {
    expect(coordinateErrorMessage(apiError('GEO-003', 'lat must be in [-90, 90]'))).toBe(
      'lat must be in [-90, 90]'
    );
    expect(coordinateErrorMessage(apiError('GEO-001'))).toBeNull();
    expect(coordinateErrorMessage(new Error('x'))).toBeNull();
  });
});

describe('LOCATION_FIELDS', () => {
  it('matches the backend LocationValue field set', () => {
    expect([...LOCATION_FIELDS].sort()).toEqual(
      [
        'address',
        'coordinates',
        'country',
        'countryCode',
        'region',
        'locality',
        'postalCode',
        'timezone',
        'placeId',
        'placeProvider',
        'placeType',
        'mapView',
      ].sort()
    );
  });
});

/**
 * `shared/types/ref` — the platform reference and its canonical key.
 *
 * Asserts the SAME golden file the Python suites assert
 * (`contracts/events/fixtures/ref-key.golden.json`), so a divergence between the two
 * languages fails CI on whichever side drifted. Also pins the arithmetic rules on values
 * where floating point and exact rationals disagree.
 */

import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import process from 'node:process';
import { describe, expect, it } from 'vitest';

import {
  type Ref,
  RefError,
  exactRational,
  extentSeekSeconds,
  owningAssetId,
  parseExtentParam,
  parseRef,
  parseSubjectInput,
  rationalToMicroseconds,
  refKey,
  roundHalfEven,
  serializeExtentParam,
} from '../ref';

interface GoldenVector {
  name: string;
  ref: unknown;
  key: string;
  aliasOf?: string;
}
interface InvalidVector {
  name: string;
  ref: unknown;
  schemaAccepts?: boolean;
}
interface Golden {
  valid: GoldenVector[];
  invalid: InvalidVector[];
}

function loadGolden(): Golden {
  // Walk up from cwd to the repo root (vitest runs from frontend/).
  let dir = process.cwd();
  for (let i = 0; i < 6; i += 1) {
    const candidate = join(dir, 'contracts/events/fixtures/ref-key.golden.json');
    if (existsSync(candidate)) return JSON.parse(readFileSync(candidate, 'utf8')) as Golden;
    dir = dirname(dir);
  }
  throw new Error('ref-key.golden.json not found');
}

const golden = loadGolden();

describe('golden parity with shared_utilities.refs', () => {
  it.each(golden.valid.map((v) => [v.name, v] as const))('%s', (_name, vector) => {
    expect(refKey(parseRef(vector.ref))).toBe(vector.key);
  });

  it.each(golden.invalid.map((v) => [v.name, v] as const))('refuses %s', (_name, vector) => {
    expect(() => parseRef(vector.ref)).toThrow(RefError);
  });

  it('survives a JSON round trip (the wire form is what consumers see)', () => {
    for (const vector of golden.valid) {
      const again: unknown = JSON.parse(JSON.stringify(vector.ref));
      expect(refKey(parseRef(again))).toBe(vector.key);
    }
  });
});

describe('exact arithmetic', () => {
  it('reads a JSON float as its shortest decimal, not its binary expansion', () => {
    expect(exactRational(29.97)).toEqual({ num: 2997n, den: 100n });
    expect(exactRational(0.1)).toEqual({ num: 1n, den: 10n });
    expect(exactRational(1e-7)).toEqual({ num: 1n, den: 10_000_000n });
    expect(exactRational(1.5e21)).toEqual({ num: 1_500_000_000_000_000_000_000n, den: 1n });
    expect(exactRational(-2.5)).toEqual({ num: -5n, den: 2n });
  });

  it('rounds half to even on the exact rational', () => {
    expect(roundHalfEven({ num: 5n, den: 2n })).toBe(2n); // 2.5 -> 2
    expect(roundHalfEven({ num: 7n, den: 2n })).toBe(4n); // 3.5 -> 4
    expect(roundHalfEven({ num: -5n, den: 2n })).toBe(-2n); // -2.5 -> -2
    expect(rationalToMicroseconds({ value: 25, rate: 10_000_000 })).toBe(2n);
    expect(rationalToMicroseconds({ value: 35, rate: 10_000_000 })).toBe(4n);
  });

  it('sums start and duration before rounding the end', () => {
    const key = refKey(
      parseRef({
        kind: 'asset_segment',
        assetId: 'a',
        extent: {
          kind: 'time_range',
          timeRange: {
            start_time: { value: 3, rate: 10_000_000 }, // 0.3 us -> 0
            duration: { value: 3, rate: 10_000_000 }, // 0.3 us -> 0, but 0.6 us -> 1
          },
        },
      })
    );
    expect(key).toBe('ASEG#a#T#0000000000000000#0000000000000001');
  });

  it('gives one key to one instant written at two rates', () => {
    const ms = parseRef({
      kind: 'asset_segment',
      assetId: 'a',
      extent: { kind: 'time_point', time: { value: 1200, rate: 1000 } },
    });
    const s = parseRef({
      kind: 'asset_segment',
      assetId: 'a',
      extent: { kind: 'time_point', time: { value: 1.2, rate: 1 } },
    });
    expect(refKey(ms)).toBe(refKey(s));
  });

  it('keys sort in time order', () => {
    const at = (seconds: number) =>
      refKey(
        parseRef({
          kind: 'asset_segment',
          assetId: 'a',
          extent: { kind: 'time_point', time: { value: seconds, rate: 1 } },
        })
      );
    expect([at(100), at(9), at(36_000), at(10)].sort()).toEqual([
      at(9),
      at(10),
      at(100),
      at(36_000),
    ]);
  });
});

describe('identity is not provenance', () => {
  it('refuses a namespace, row or version on a ref with a pointed message', () => {
    expect(() =>
      parseRef({
        kind: 'asset_segment',
        assetId: 'a',
        namespace: 'audio.transcript',
        extent: { kind: 'time_point', time: { value: 0, rate: 1 } },
      })
    ).toThrow(/provenance is not identity/);
  });

  it('carries provenance and a metadata selection beside the ref', () => {
    const subject = parseSubjectInput({
      ref: {
        kind: 'asset_segment',
        assetId: 'ast_1',
        extent: { kind: 'time_point', time: { value: 8, rate: 1 } },
      },
      provenance: [{ namespace: 'editorial.stories', version: 7, rowId: 'seg_3' }],
      metadata: { include: ['audio.transcript'], versions: { 'editorial.stories': 7 } },
    });
    expect(subject.provenance?.[0].rowId).toBe('seg_3');
    expect(subject.metadata?.versions).toEqual({ 'editorial.stories': 7 });
  });

  it('refuses a location on a subject', () => {
    expect(() =>
      parseSubjectInput({ ref: { kind: 'asset', assetId: 'a' }, uri: 's3://b/k' })
    ).toThrow(RefError);
  });

  it('refuses duplicate namespaces in the selection', () => {
    expect(() =>
      parseSubjectInput({
        ref: { kind: 'asset', assetId: 'a' },
        metadata: { include: ['x.y', 'x.y'] },
      })
    ).toThrow(RefError);
  });

  it('owningAssetId', () => {
    expect(owningAssetId(parseRef({ kind: 'asset', assetId: 'a' }))).toBe('a');
    expect(owningAssetId(parseRef({ kind: 'entity', entityId: 'e' }))).toBeUndefined();
  });

  it.each([null, 'ASSET#a', 42, []])('refuses non-object %p', (bad) => {
    expect(() => parseRef(bad)).toThrow(RefError);
  });

  it('refuses non-finite times', () => {
    for (const value of [Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(() =>
        parseRef({
          kind: 'asset_segment',
          assetId: 'a',
          extent: { kind: 'time_point', time: { value, rate: 1 } },
        })
      ).toThrow(RefError);
    }
  });
});

describe('the ?seg= URL form', () => {
  const seg = (extent: unknown) =>
    parseRef({ kind: 'asset_segment', assetId: 'a', extent }) as Extract<
      Ref,
      { kind: 'asset_segment' }
    >;

  it('round-trips every golden extent to the same canonical key', () => {
    for (const vector of golden.valid) {
      const ref = parseRef(vector.ref);
      if (ref.kind !== 'asset_segment') continue;
      let text: string;
      try {
        text = serializeExtentParam(ref.extent);
      } catch (error) {
        // The one legitimate refusal: a region thinner than a millionth, whose canonical
        // key already records size 0. Pinned below; everything else must serialise.
        expect(error).toBeInstanceOf(RefError);
        expect(vector.name).toMatch(/binary-float/);
        continue;
      }
      const back = parseExtentParam(text);
      expect(back, vector.name).not.toBeNull();
      const again = parseRef({ kind: 'asset_segment', assetId: ref.assetId, extent: back });
      expect(refKey(again), `${vector.name} via ${text}`).toBe(vector.key);
    }
  });

  it('writes seconds, trimmed, never floats', () => {
    expect(
      serializeExtentParam(
        seg({
          kind: 'time_range',
          timeRange: {
            start_time: { value: 12500, rate: 1000 },
            duration: { value: 5750, rate: 1000 },
          },
        }).extent
      )
    ).toBe('t:12.5-18.25');
    expect(
      serializeExtentParam(seg({ kind: 'time_point', time: { value: 8, rate: 1 } }).extent)
    ).toBe('p:8');
    expect(serializeExtentParam(seg({ kind: 'page_range', pageStart: 3, pageEnd: 4 }).extent)).toBe(
      'g:3-4'
    );
    expect(
      serializeExtentParam(
        seg({
          kind: 'region',
          box: { x: 0.1, y: 0.2, width: 0.3, height: 0.25 },
          frameTime: { value: 8, rate: 1 },
        }).extent
      )
    ).toBe('r:0.1,0.2,0.3,0.25@8');
  });

  it('refuses a URL for a region thinner than a millionth of the frame', () => {
    expect(() =>
      serializeExtentParam(
        seg({ kind: 'region', box: { x: 0, y: 0, width: 0.5, height: 0.0000004 } }).extent
      )
    ).toThrow(RefError);
  });

  it('reads a hand-written param exactly', () => {
    const extent = parseExtentParam('t:10-20');
    expect(extent?.kind).toBe('time_range');
    expect(refKey(parseRef({ kind: 'asset_segment', assetId: 'a', extent }))).toBe(
      'ASEG#a#T#0000000010000000#0000000020000000'
    );
  });

  it.each([
    't:20-10',
    't:10',
    'p:-1',
    'g:0-1',
    'g:4-3',
    'r:1,1,1,1',
    'r:0,0,0.5',
    'x:1',
    '',
    't:1e3-2e3',
  ])('rejects %j as absent rather than throwing', (text) => {
    expect(parseExtentParam(text)).toBeNull();
  });
});

describe('extentSeekSeconds', () => {
  it('seeks a time range to its in point and spans to its out point', () => {
    expect(extentSeekSeconds(parseExtentParam('t:7.34-10.449')!)).toEqual({
      startSeconds: 7.34,
      endSeconds: 10.449,
    });
  });

  it('seeks a point or a region on a frame to that time, with no span', () => {
    expect(extentSeekSeconds(parseExtentParam('p:8')!)).toEqual({ startSeconds: 8 });
    expect(extentSeekSeconds(parseExtentParam('r:0.1,0.2,0.3,0.4@12.5')!)).toEqual({
      startSeconds: 12.5,
    });
  });

  it('has nothing to seek for pages or a region on a still', () => {
    expect(extentSeekSeconds(parseExtentParam('g:3-4')!)).toBeNull();
    expect(extentSeekSeconds(parseExtentParam('r:0.1,0.2,0.3,0.4')!)).toBeNull();
  });
});

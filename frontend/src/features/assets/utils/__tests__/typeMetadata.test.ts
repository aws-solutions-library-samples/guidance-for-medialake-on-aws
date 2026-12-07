/**
 * `typeMetadata` derivation from representation technical maps.
 *
 * WHY THIS FILE EXISTS
 * `typeMetadata` is what the player and the frame-stepping controls read to get a
 * frame rate, and nothing populated it: `GET /assets/{id}` returns no such
 * object, so both consumers fell through to `?? 25` and rendered 25 fps frame
 * numbers on 29.97 fps media. The facts were always present on each
 * representation's `technical` map.
 *
 * The fixtures below are the SHAPES THE DEPLOYED BACKEND ACTUALLY RETURNS,
 * copied from `GET /assets/01a039da15ba_41c207b56b10` (Markets082324.mp4) —
 * including the detail that every numeric is a STRING, which is what a naive
 * `typeof === 'number'` read would silently drop.
 */

import { describe, expect, it } from 'vitest';
import {
  transformApiAsset,
  transformAssetToCardData,
  type BackendAssetResponse,
  type BackendRepresentationResponse,
} from '@/features/assets/utils/transformAsset';
import { resolveAssetFrameRate, frameRateAgreesWithCount } from '@/shared/utils/assetFrameRate';
import { formatMediaPosition } from '@/shared/utils/timecode';

/** The source/original representation of the corpus asset, verbatim shape. */
const SOURCE_REPRESENTATION: BackendRepresentationResponse = {
  representationId: 'rep-14900d0c',
  purposes: ['source/original'],
  structure: 'single_file',
  technical: {
    general: {
      format: 'MPEG-4',
      codecId: 'mp42',
      fileSizeBytes: '4596074206',
      durationSeconds: '1432.564',
      frameCount: '42934',
      frameRate: '29.97',
      videoTrackCount: '1',
      audioTrackCount: '1',
    },
    video: [
      {
        format: 'AVC',
        codecId: 'avc1',
        frameRate: '29.97',
        frameCount: '42934',
        durationSeconds: '1432.564',
        width: '1920',
        height: '1080',
        scanType: 'Progressive',
        frameRateMode: 'CFR',
      },
    ],
    audio: [],
    text: [],
  },
};

/**
 * The viewing proxy. Its rate is deliberately DIFFERENT (30 vs 29.97) to pin the
 * source-wins rule: a transcode can be conformed, and a timecode has to describe
 * the master an edit or a QC note refers to.
 */
const PROXY_REPRESENTATION: BackendRepresentationResponse = {
  representationId: 'rep-f1214753',
  purposes: ['proxy/viewing'],
  structure: 'single_file',
  technical: {
    general: { durationSeconds: '1432.597' },
    video: [{ frameRate: '30', width: '1920', height: '1080', codecId: 'H264' }],
  },
};

function makeAsset(overrides: Partial<BackendAssetResponse> = {}): BackendAssetResponse {
  return {
    assetId: '01a039da15ba_41c207b56b10',
    tenantId: 'default',
    inventoryId: 'inv-1',
    title: 'Markets082324.mp4',
    assetType: 'video',
    status: 'active',
    version: 1,
    fileSize: null,
    createdAt: '2026-08-25T15:57:30.375987Z',
    updatedAt: '2026-08-25T15:57:30.375987Z',
    createdBy: 'system',
    ...overrides,
  };
}

describe('typeMetadata derivation', () => {
  it('reads video as one object (source-media-info 2.0.0)', () => {
    const objectForm: BackendRepresentationResponse = {
      representationId: 'rep-0b1ec7aa',
      purposes: ['source/original'],
      structure: 'single_file',
      technical: {
        general: { durationSeconds: '600' },
        video: { frameRate: '25', width: '3840', height: '2160', format: 'HEVC' },
        audio: [{ channels: '6', format: 'E-AC-3' }],
      },
    };
    const asset = transformApiAsset(makeAsset({ representations: [objectForm] }));
    expect(asset.typeMetadata).toMatchObject({
      frameRate: 25,
      width: 3840,
      height: 2160,
      codec: 'HEVC',
      duration: 600,
    });
  });

  it('extracts the frame rate from the string the probe reports', () => {
    const asset = transformApiAsset(
      makeAsset({ representations: [SOURCE_REPRESENTATION, PROXY_REPRESENTATION] })
    );
    expect(asset.typeMetadata).toMatchObject({
      frameRate: 29.97,
      frameCount: 42934,
      width: 1920,
      height: 1080,
      duration: 1432.564,
      scanType: 'Progressive',
    });
  });

  it('prefers the source/original rate over a conformed proxy', () => {
    // Proxy listed FIRST, so this fails if the reader takes the first match
    // rather than the most authoritative one.
    const asset = transformApiAsset(
      makeAsset({ representations: [PROXY_REPRESENTATION, SOURCE_REPRESENTATION] })
    );
    expect((asset.typeMetadata as { frameRate?: number }).frameRate).toBe(29.97);
  });

  it('resolves to the rational rate, not the decimal label', () => {
    const asset = transformApiAsset(makeAsset({ representations: [SOURCE_REPRESENTATION] }));
    const rate = resolveAssetFrameRate(asset)!;
    expect(rate.numerator).toBe(30000);
    expect(rate.denominator).toBe(1001);
    expect(rate.nominal).toBe(30);
  });

  it('renders the corpus moment at the frame the source counts', () => {
    // The end-to-end assertion this whole change exists for: 16636 ms on this
    // asset is frame 498, which is 00:00:16;18 — not the 00:00:16:15 that the
    // 25 fps fallback produced.
    //
    // Drop-frame (the `;`) because that is how the deployed player renders 29.97,
    // and the card has to agree with the player about what instant this is. Before
    // the first minute boundary the drop-frame correction is zero, so the frame
    // NUMBER here is the same either way — only the separator differs.
    const asset = transformApiAsset(makeAsset({ representations: [SOURCE_REPRESENTATION] }));
    expect(formatMediaPosition(16_636, resolveAssetFrameRate(asset))).toBe('00:00:16;18');
  });

  it('cross-checks the rate against the probe frame count', () => {
    const asset = transformApiAsset(makeAsset({ representations: [SOURCE_REPRESENTATION] }));
    expect(frameRateAgreesWithCount(asset)).toBe(true);
  });

  it('reports disagreement when a rate contradicts its own frame count', () => {
    const lying: BackendRepresentationResponse = {
      ...SOURCE_REPRESENTATION,
      technical: {
        general: { durationSeconds: '1432.564', frameCount: '42934', frameRate: '25' },
        video: [{ frameRate: '25', frameCount: '42934', durationSeconds: '1432.564' }],
      },
    };
    const asset = transformApiAsset(makeAsset({ representations: [lying] }));
    expect(frameRateAgreesWithCount(asset)).toBe(false);
  });

  it('leaves typeMetadata absent when there are no representations', () => {
    // The LIST read carries none, and inventing an empty object there would make
    // "no technical data" indistinguishable from "probed and found nothing".
    expect(transformApiAsset(makeAsset()).typeMetadata).toBeUndefined();
  });

  it('extracts audio facts for an audio asset', () => {
    const audioRep: BackendRepresentationResponse = {
      representationId: 'rep-f55aa7e5',
      purposes: ['source/original'],
      technical: {
        general: { format: 'mp3', durationSeconds: '1432.56' },
        audio: [{ codecId: 'mp3', sampleRate: '48000', channels: '2', bitRate: '128' }],
      },
    };
    const asset = transformApiAsset(makeAsset({ assetType: 'audio', representations: [audioRep] }));
    expect(asset.typeMetadata).toMatchObject({ sampleRate: 48000, channels: 2 });
  });

  it('gives audio media time, never invented frames', () => {
    // An audio asset has no frame rate. Even when a rate is present — a stem of a
    // video master carries one — labelling frames on it would be fiction.
    const stem: BackendRepresentationResponse = {
      representationId: 'rep-stem',
      purposes: ['source/original'],
      technical: { general: { frameRate: '29.97', durationSeconds: '10' }, audio: [{}] },
    };
    const asset = transformApiAsset(makeAsset({ assetType: 'audio', representations: [stem] }));
    expect(resolveAssetFrameRate(asset)).toBeUndefined();
    expect(formatMediaPosition(16_636, resolveAssetFrameRate(asset))).toBe('00:00:16.636');
  });

  it('falls back to media time for video whose rate was never probed', () => {
    const rateless: BackendRepresentationResponse = {
      representationId: 'rep-rateless',
      purposes: ['source/original'],
      technical: { general: { durationSeconds: '10' }, video: [{ width: '640' }] },
    };
    const asset = transformApiAsset(makeAsset({ representations: [rateless] }));
    expect(resolveAssetFrameRate(asset)).toBeUndefined();
    expect(formatMediaPosition(16_636, resolveAssetFrameRate(asset))).toBe('00:00:16.636');
  });
});

/*
  The rate has to reach the CARD, not just the asset.

  A card's inline player is the one consumer that cannot recover from a missing rate.
  Omakase's progressive load requires one, and with no hint it asks its bundled prober
  for `firstVideoTrackFrameRate` — an empty answer fails the load with "Could not infer
  frame rate and none was provided" and the card drops silently to its poster. So the
  same `typeMetadata` the detail player reads must also be projected onto the card data,
  and these pin that projection rather than the derivation above.
*/
describe('transformAssetToCardData carries the timebase to the card', () => {
  it('projects the SOURCE rate, matching what the detail player reads', () => {
    const asset = transformApiAsset(
      makeAsset({ representations: [SOURCE_REPRESENTATION, PROXY_REPRESENTATION] })
    );
    const card = transformAssetToCardData(asset);
    // Same helper, same answer — a card preview and the detail player must not
    // disagree about the timebase. The rational's decimal, not the 29.97 label.
    expect(card.frameRate).toBe(resolveAssetFrameRate(asset)?.value);
    expect(card.frameRate).toBeCloseTo(29.97, 2);
    // Specifically the SOURCE's rate, not the proxy's conformed 30 — the proxy is the
    // representation the card actually STREAMS, so taking its rate would be the easy
    // wrong answer here.
    expect(card.frameRate).not.toBe(30);
  });

  it('omits the rate for audio, so no card can label frames on a waveform', () => {
    const stem: BackendRepresentationResponse = {
      representationId: 'rep-stem',
      purposes: ['source/original'],
      technical: { general: { frameRate: '29.97', durationSeconds: '10' }, audio: [{}] },
    };
    const asset = transformApiAsset(makeAsset({ assetType: 'audio', representations: [stem] }));
    // The rate is PRESENT in the technical map and must still be refused — see
    // `resolveAssetFrameRate` on why a video master's stem carries one.
    expect(transformAssetToCardData(asset).frameRate).toBeUndefined();
  });

  it('omits the rate for video that was never probed, rather than guessing one', () => {
    const rateless: BackendRepresentationResponse = {
      representationId: 'rep-rateless',
      purposes: ['source/original'],
      technical: { general: { durationSeconds: '10' }, video: [{ width: '640' }] },
    };
    const asset = transformApiAsset(makeAsset({ representations: [rateless] }));
    // Absent is the honest answer: the player falls back to its own inference, which
    // is exactly the behaviour every card had before this field existed. A default
    // here would be the silent lie `resolveAssetFrameRate` was written to end.
    expect(transformAssetToCardData(asset).frameRate).toBeUndefined();
  });
});

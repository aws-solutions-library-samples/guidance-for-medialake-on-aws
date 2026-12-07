/**
 * Preset apply semantics + provenance.
 *
 * - partial: false → replaces the configuration wholesale
 * - partial: true → overlays only the fields the preset sets
 * - provenance records version (system/platform) vs revision (tenant)
 */

import { describe, it, expect } from 'vitest';
import {
  applyPresetConfiguration,
  provenanceFromPreset,
  sunsetState,
  DEFAULT_PRESET_ID,
  type NodePreset,
} from '../api/presetTypes';

function makePreset(overrides: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.0.0',
    name: 'Web Proxy',
    description: '',
    icon: '',
    origin: 'system',
    tags: [],
    partial: false,
    configuration: { codec: 'H264', quality: 7 },
    revision: 0,
    latestVersion: '1.2.0',
    deprecated: false,
    createdBy: '',
    createdAt: '',
    updatedAt: '',
    ...overrides,
  };
}

describe('applyPresetConfiguration', () => {
  const current = { codec: 'H265', quality: 3, custom_field: 'keep-me' };

  it('replaces wholesale when partial is false', () => {
    const result = applyPresetConfiguration(makePreset({ partial: false }), current);
    expect(result).toEqual({ codec: 'H264', quality: 7 });
    expect(result).not.toHaveProperty('custom_field');
  });

  it('overlays only set fields when partial is true', () => {
    const result = applyPresetConfiguration(
      makePreset({ partial: true, configuration: { quality: 9 } }),
      current
    );
    expect(result).toEqual({ codec: 'H265', quality: 9, custom_field: 'keep-me' });
  });

  it('does not mutate the current values', () => {
    const snapshot = { ...current };
    applyPresetConfiguration(makePreset({ partial: true, configuration: { quality: 9 } }), current);
    expect(current).toEqual(snapshot);
  });

  it('returns a fresh object (no aliasing of the preset config)', () => {
    const preset = makePreset({ partial: false });
    const result = applyPresetConfiguration(preset, current);
    result.codec = 'MUTATED';
    expect(preset.configuration.codec).toBe('H264');
  });

  describe('nested overlay (partial: true)', () => {
    // The shallow spread this replaces honoured "overlay only the fields the preset
    // sets" for FLAT configs only: a preset touching one key inside a nested object
    // replaced the whole object and dropped every sibling. Node config is routinely
    // nested — MediaConvert alone has `input` and `outputs`.
    const nested = {
      input: { source_mode: 'upstream', asset_rendition: 'original' },
      acceleration_mode: 'PREFERRED',
      outputs: [{ kind: 'proxy_video', codec: 'H264' }],
    };

    it('merges into a nested object instead of replacing it', () => {
      const result = applyPresetConfiguration(
        makePreset({ partial: true, configuration: { input: { source_mode: 'asset_service' } } }),
        nested
      );
      expect(result.input).toEqual({
        source_mode: 'asset_service',
        // The sibling the preset never mentioned must survive. Under the shallow
        // spread this key vanished.
        asset_rendition: 'original',
      });
      expect(result.acceleration_mode).toBe('PREFERRED');
    });

    it('merges recursively, not just one level down', () => {
      const deep = { a: { b: { c: 1, d: 2 } } };
      const result = applyPresetConfiguration(
        makePreset({ partial: true, configuration: { a: { b: { c: 99 } } } }),
        deep
      );
      expect(result).toEqual({ a: { b: { c: 99, d: 2 } } });
    });

    it('REPLACES arrays rather than merging them index-wise', () => {
      // An array here is a complete list, not a set of slots: `outputs` is the whole
      // output ladder, so index-wise merging a 1-output overlay onto a 3-output base
      // would silently keep two outputs the preset never asked for.
      const base = { outputs: [{ name: 'a' }, { name: 'b' }, { name: 'c' }] };
      const result = applyPresetConfiguration(
        makePreset({ partial: true, configuration: { outputs: [{ name: 'only' }] } }),
        base
      );
      expect(result.outputs).toEqual([{ name: 'only' }]);
    });

    it('treats null as a real value but undefined as "not set"', () => {
      const result = applyPresetConfiguration(
        makePreset({
          partial: true,
          configuration: { codec: null, quality: undefined },
        }),
        { codec: 'H265', quality: 3 }
      );
      expect(result.codec).toBeNull();
      expect(result.quality).toBe(3);
    });

    it('does not mutate a nested object in the current values', () => {
      const base = { input: { source_mode: 'upstream', asset_rendition: 'original' } };
      const snapshot = JSON.stringify(base);
      applyPresetConfiguration(
        makePreset({ partial: true, configuration: { input: { source_mode: 'asset_service' } } }),
        base
      );
      expect(JSON.stringify(base)).toBe(snapshot);
    });

    it('does not alias nested objects out of the preset, on either path', () => {
      // Both branches must copy. The overlay branch used to assign the preset's
      // object by reference when the base had no such key, handing the caller a live
      // handle into React Query's cached preset.
      for (const partial of [true, false]) {
        const preset = makePreset({
          partial,
          configuration: { input: { source_mode: 'asset_service' }, outputs: [{ name: 'a' }] },
        });
        const result = applyPresetConfiguration(preset, {});

        (result.input as Record<string, unknown>).source_mode = 'MUTATED';
        ((result.outputs as Record<string, unknown>[])[0] as Record<string, unknown>).name =
          'MUTATED';

        expect((preset.configuration.input as Record<string, unknown>).source_mode).toBe(
          'asset_service'
        );
        expect((preset.configuration.outputs as Record<string, unknown>[])[0].name).toBe('a');
      }
    });
  });
});

describe('provenanceFromPreset', () => {
  it('records version for system/platform origins', () => {
    const provenance = provenanceFromPreset(makePreset({ origin: 'system' }));
    expect(provenance).toEqual({
      sourcePresetId: 'web-proxy',
      sourcePresetVersion: '1.2.0',
      sourcePresetRevision: null,
      sourcePresetOrigin: 'system',
    });
  });

  it('records revision for tenant origin', () => {
    const provenance = provenanceFromPreset(
      makePreset({ origin: 'tenant', revision: 4, latestVersion: null })
    );
    expect(provenance).toEqual({
      sourcePresetId: 'web-proxy',
      sourcePresetVersion: null,
      sourcePresetRevision: 4,
      sourcePresetOrigin: 'tenant',
    });
  });

  it('falls back to targetNodeVersion when latestVersion is missing', () => {
    const provenance = provenanceFromPreset(makePreset({ latestVersion: null }));
    expect(provenance.sourcePresetVersion).toBe('2.0.0');
  });
});

describe('DEFAULT_PRESET_ID', () => {
  it('matches the backend reserved id', () => {
    expect(DEFAULT_PRESET_ID).toBe('__default__');
  });
});

describe('sunsetState', () => {
  // A fixed "now" so the boundary cases are exact rather than nearly-exact.
  const now = new Date('2026-06-15T12:00:00.000Z');

  it('reports none with no announcement', () => {
    expect(sunsetState(makePreset(), now)).toBe('none');
    expect(sunsetState(makePreset({ sunsetAt: null }), now)).toBe('none');
    // `''` is what the API's cancel writes on the way through; it must not read as a
    // date, or cancelling an announcement would leave the badge showing.
    expect(sunsetState(makePreset({ sunsetAt: '' }), now)).toBe('none');
  });

  it('reports upcoming for a future date', () => {
    expect(sunsetState(makePreset({ sunsetAt: '2026-12-01' }), now)).toBe('upcoming');
    expect(sunsetState(makePreset({ sunsetAt: '2026-12-01T00:00:00.000Z' }), now)).toBe('upcoming');
  });

  it('reports elapsed once the date has passed', () => {
    expect(sunsetState(makePreset({ sunsetAt: '2026-01-01' }), now)).toBe('elapsed');
    expect(sunsetState(makePreset({ sunsetAt: '2026-06-15T11:59:00.000Z' }), now)).toBe('elapsed');
  });

  it('treats a date-only value as covering the whole of that day', () => {
    // The regression this guards: comparing `2026-06-15` against a full timestamp
    // makes the announcement read as elapsed from midnight, so a preset supported
    // "until the 15th" reads as expired for the entire 15th.
    expect(sunsetState(makePreset({ sunsetAt: '2026-06-15' }), now)).toBe('upcoming');
  });

  it('is stable across the reader timezone by comparing absolute instants', () => {
    // The UI writes `…Z`, so the boundary is the same instant for everyone. A local
    // wall-clock string stored verbatim would flip this up to fourteen hours out.
    const justBefore = '2026-06-15T11:59:59.999Z';
    const justAfter = '2026-06-15T12:00:01.000Z';
    expect(sunsetState(makePreset({ sunsetAt: justBefore }), now)).toBe('elapsed');
    expect(sunsetState(makePreset({ sunsetAt: justAfter }), now)).toBe('upcoming');
  });
});

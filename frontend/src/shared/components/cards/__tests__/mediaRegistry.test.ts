/**
 * Media registry — dispatch totality + capability flags.
 */

import { describe, it, expect } from 'vitest';
import { CARD_MEDIA_REGISTRY, resolveMediaEntry, FALLBACK_MEDIA_ENTRY } from '../media/registry';

describe('CARD_MEDIA_REGISTRY', () => {
  it('unknown / unregistered / missing types resolve to the fallback entry', () => {
    expect(resolveMediaEntry('unknown')).toBe(FALLBACK_MEDIA_ENTRY);
    expect(resolveMediaEntry('hologram')).toBe(FALLBACK_MEDIA_ENTRY);
    expect(resolveMediaEntry(undefined)).toBe(FALLBACK_MEDIA_ENTRY);
    expect(resolveMediaEntry('')).toBe(FALLBACK_MEDIA_ENTRY);
  });

  it('video and audio support inline play via player-owned controls (no hover preview)', () => {
    for (const type of ['video', 'audio'] as const) {
      expect(CARD_MEDIA_REGISTRY[type].supportsInlinePlay).toBe(true);
      // Both mount Omakase players (stamp / compact-audio chroming) whose own
      // controls drive playback — no hover preview.
      expect(CARD_MEDIA_REGISTRY[type].supportsHoverPreview).toBe(false);
    }
  });

  it('3d is ALWAYS static in grids (no WebGL per card)', () => {
    expect(CARD_MEDIA_REGISTRY['3d'].supportsInlinePlay).toBe(false);
    expect(CARD_MEDIA_REGISTRY['3d'].supportsHoverPreview).toBe(false);
  });

  it('every registry entry has a component', () => {
    for (const [type, entry] of Object.entries(CARD_MEDIA_REGISTRY)) {
      expect(entry.component, `entry for ${type}`).toBeTypeOf('function');
    }
  });
});

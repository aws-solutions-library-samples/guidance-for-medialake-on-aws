/**
 * The status-tier foundation.
 *
 * The assertions that earn their keep are the closure ones: that the tier set
 * stays at five, that every state maps, and that no colour literal creeps into
 * the module. Those are the failures a visual review would miss, because a
 * sixth tier or a hardcoded hex looks fine in the one theme it was drawn
 * against and wrong in the other thirteen.
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import {
  JOB_STATE_TIERS,
  MOVING_TIER,
  RESOURCE_CREATE_STATUS_TIERS,
  RESOURCE_ROLLBACK_STATUS_TIERS,
  RESOURCE_UPDATE_STATUS_TIERS,
  STATUS_TIERS,
  type StatusTier,
  tierForJobState,
  tierForResourceStatus,
  tierGlyphColor,
  tierStyle,
} from '../statusTiers';

const TIER_SET = new Set<string>(STATUS_TIERS);

describe('the tier set is closed at five', () => {
  it('has exactly the five named tiers', () => {
    expect([...STATUS_TIERS]).toEqual(['success', 'moving', 'neutral', 'warning', 'danger']);
  });

  it('introduces no sixth colour', () => {
    expect(STATUS_TIERS).toHaveLength(5);
  });
});

describe('every state maps to exactly one tier', () => {
  it('covers all eleven job states', () => {
    expect(Object.keys(JOB_STATE_TIERS)).toHaveLength(11);
    for (const [state, tier] of Object.entries(JOB_STATE_TIERS)) {
      expect(TIER_SET.has(tier), `${state} -> ${tier}`).toBe(true);
    }
  });

  it('covers all three resource axes', () => {
    for (const table of [
      RESOURCE_CREATE_STATUS_TIERS,
      RESOURCE_ROLLBACK_STATUS_TIERS,
      RESOURCE_UPDATE_STATUS_TIERS,
    ]) {
      for (const [status, tier] of Object.entries(table)) {
        expect(TIER_SET.has(tier), `${status} -> ${tier}`).toBe(true);
      }
    }
  });

  it('does not re-tint a partial outcome as success or as total failure', () => {
    // A partial result must read as neither "all good" nor "all lost".
    expect(JOB_STATE_TIERS.partial_failed).toBe('warning');
    expect(JOB_STATE_TIERS.partial_rolled_back).toBe('warning');
  });

  it('treats a deliberate stop as neutral rather than a fault', () => {
    expect(JOB_STATE_TIERS.cancelled).toBe('neutral');
  });

  it('does not report an inactive resource as success', () => {
    expect(RESOURCE_CREATE_STATUS_TIERS.created_inactive).toBe('warning');
  });

  it('flags a resource retained because the tenant modified it', () => {
    expect(RESOURCE_ROLLBACK_STATUS_TIERS.retained_modified_since_import).toBe('warning');
  });
});

describe('resolution helpers', () => {
  it('resolves a known job state', () => {
    expect(tierForJobState('completed')).toBe('success');
    expect(tierForJobState('failed')).toBe('danger');
  });

  it('falls back to neutral for an unknown state rather than throwing', () => {
    expect(tierForJobState('invented_state')).toBe('neutral');
  });

  it('lets a rollback outcome win over the creation outcome', () => {
    // Once rolled back, the creation outcome describes a state that no longer holds.
    expect(tierForResourceStatus('created', 'deleted')).toBe('success');
    expect(tierForResourceStatus('created', 'refused')).toBe('danger');
    expect(tierForResourceStatus('failed', 'not_deleted_never_created')).toBe('neutral');
  });

  it('uses the creation outcome when no rollback has happened', () => {
    expect(tierForResourceStatus('created')).toBe('success');
    expect(tierForResourceStatus('created', 'none')).toBe('success');
    expect(tierForResourceStatus('failed')).toBe('danger');
  });
});

describe('the label uses derived ink, not the raw hue', () => {
  it.each(STATUS_TIERS)('%s label resolves to the ink token', (tier) => {
    expect(tierStyle(tier).color).toBe(`var(--tier-${tier}-ink)`);
  });

  it.each(STATUS_TIERS)('%s border and glyph keep the raw hue', (tier) => {
    // Redundant with the text label, so the vivid hue is safe here.
    expect(tierGlyphColor(tier)).toBe(`var(--tier-${tier}-raw)`);
    expect(tierStyle(tier).borderColor).toContain(`var(--tier-${tier}-raw)`);
  });

  it('never uses the raw hue for label text', () => {
    // The specific bug this prevents: raw success/warning/danger measure 4.38,
    // 4.17 and 4.05 on their own tinted fills and all fail the 4.5:1 target.
    for (const tier of STATUS_TIERS) {
      expect(tierStyle(tier).color).not.toContain('-raw');
    }
  });
});

describe('the tint recipe is applied from shared tokens', () => {
  it('pills use the pill alphas', () => {
    const style = tierStyle('success', 'pill');
    expect(style.backgroundColor).toContain('var(--tier-fill-alpha)');
    expect(style.borderColor).toContain('var(--tier-border-alpha)');
  });

  it('banners use the lower fill and stronger border', () => {
    const style = tierStyle('warning', 'banner');
    expect(style.backgroundColor).toContain('var(--tier-banner-fill-alpha)');
    expect(style.borderColor).toContain('var(--tier-banner-border-alpha)');
  });

  it('defaults to the pill weight', () => {
    expect(tierStyle('danger')).toEqual(tierStyle('danger', 'pill'));
  });

  it('applies no blur — legibility must not depend on the backdrop', () => {
    for (const tier of STATUS_TIERS) {
      const style = tierStyle(tier);
      expect(JSON.stringify(style)).not.toMatch(/blur|backdrop/i);
    }
  });
});

describe('no colour literal is authored in the feature', () => {
  // ESM: no __dirname. Read the module's own source to prove no colour literal
  // was authored — a check that only works against the real file on disk.
  const here = dirname(fileURLToPath(import.meta.url));
  const source = readFileSync(join(here, '..', 'statusTiers.ts'), 'utf8');

  it('contains no hex colours', () => {
    // Hex from the design document must resolve through a token, or the value is
    // correct in exactly one theme.
    const hexes = source.match(/#[0-9a-fA-F]{3,8}\b/g) ?? [];
    expect(hexes).toEqual([]);
  });

  it('contains no rgb/hsl literals', () => {
    expect(source).not.toMatch(/\b(rgba?|hsla?)\s*\(/);
  });

  it('resolves every colour through a --tier-* token', () => {
    for (const tier of STATUS_TIERS) {
      const style = tierStyle(tier as StatusTier);
      for (const value of Object.values(style)) {
        expect(value).toContain(`var(--tier-${tier}-`);
      }
    }
  });
});

describe('motion is confined to one tier', () => {
  it('only the moving tier animates', () => {
    expect(MOVING_TIER).toBe('moving');
    expect(TIER_SET.has(MOVING_TIER)).toBe(true);
  });
});

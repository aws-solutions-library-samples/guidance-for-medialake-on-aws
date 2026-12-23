/**
 * The settings tour's "Your profile" step. The console (the `spaces` flag off) keeps main's
 * placement: the card to the right of the profile at the bottom left. In the Spaces bar the
 * profile is at the top right end, and the coach mark's flip puts the same card to its left.
 */
import { describe, expect, it } from 'vitest';
import { settingsTour } from '../tours/settings';

describe('the settings tour, profile step', () => {
  it('points at the profile menu with the console placement, right (as on main)', () => {
    const step = settingsTour.steps.find((s) => s.id === 'profile');
    expect(step).toBeDefined();
    expect(step!.target).toBe('user-menu');
    expect(step!.placement).toBe('right');
  });
});

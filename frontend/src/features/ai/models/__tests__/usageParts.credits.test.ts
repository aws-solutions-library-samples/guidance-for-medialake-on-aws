/**
 * usageParts — provider credits.
 *
 * AudioShake bills in its own credits per minute of source audio. A job reports
 * the audio it processed and the credits it spent; both must render, as their
 * own units, rather than the credits vanishing because no renderer knew the key.
 */

import { describe, it, expect } from 'vitest';
import { usageParts } from '../utils/usage';

describe('usageParts — credits', () => {
  it('renders credits as their own unit beside the audio processed', () => {
    expect(usageParts({ audioSeconds: 180, credits: 3 })).toEqual([
      { key: 'AUDIO_SECONDS', value: 180 },
      { key: 'CREDITS', value: 3 },
    ]);
  });

  it('keeps a measured zero, which is not the same as unmeasured', () => {
    // A task that failed before processing is not charged: 0 credits is a fact.
    expect(usageParts({ credits: 0 })).toEqual([{ key: 'CREDITS', value: 0 }]);
  });

  it('omits credits when the provider did not report any', () => {
    expect(usageParts({ audioSeconds: 60 }).map((p) => p.key)).toEqual(['AUDIO_SECONDS']);
  });
});

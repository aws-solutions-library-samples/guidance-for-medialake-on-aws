/** The silence states of a running answer. */
import { describe, it, expect } from 'vitest';
import { STALLED_MS, STILL_WORKING_MS, silenceState } from '../silence';

describe('silenceState', () => {
  it('is quiet when nothing runs', () => {
    expect(silenceState(false, STALLED_MS * 2)).toBe('none');
  });
  it('says still working after 15 s', () => {
    expect(silenceState(true, STILL_WORKING_MS - 1)).toBe('none');
    expect(silenceState(true, STILL_WORKING_MS)).toBe('still-working');
  });
  it('says stalled at 60 s', () => {
    expect(silenceState(true, STALLED_MS)).toBe('stalled');
  });
});

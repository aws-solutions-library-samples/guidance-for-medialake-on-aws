/**
 * StepList's useAuiState selector returned a new array on every
 * call (`parts.slice(...)`), so useSyncExternalStore never settled and React
 * stopped with "Maximum update depth exceeded" (#185) on /chat/$sessionId.
 * The selector now returns a primitive that is equal for the same state.
 */
import { describe, it, expect } from 'vitest';
import { parseStepSummary, stepSummaryKey } from '../steps';

const state = {
  message: {
    parts: [
      { type: 'text' },
      { type: 'tool-call', status: { type: 'complete' } },
      { type: 'tool-call', status: { type: 'running' } },
      { type: 'tool-call', isError: true, status: { type: 'complete' } },
    ],
  },
};

describe('stepSummaryKey', () => {
  it('is the same value for the same state', () => {
    const select = (s: typeof state) => stepSummaryKey(s.message.parts, 1, 3);
    expect(select(state)).toBe(select(state));
    expect(parseStepSummary(select(state))).toEqual({ count: 3, running: true, failed: 1 });
  });
});

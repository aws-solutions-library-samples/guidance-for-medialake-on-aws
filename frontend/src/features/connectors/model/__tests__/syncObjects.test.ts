import { describe, it, expect } from 'vitest';
import { syncObjectCounts } from '../syncObjects';

describe('syncObjectCounts', () => {
  it('is processed out of the job total, with errors apart', () => {
    // A failed object counts as processed, so processed + errors double-counts it.
    expect(syncObjectCounts({ objectsProcessed: 300, objectsTotal: 300, errors: 300 })).toEqual({
      processed: 300,
      total: 300,
      errors: 300,
    });
  });

  it('shows the recovered state after a retry', () => {
    expect(syncObjectCounts({ objectsProcessed: 300, objectsTotal: 300, errors: 0 })).toEqual({
      processed: 300,
      total: 300,
      errors: 0,
    });
  });

  it('falls back to processed when an older row has no total', () => {
    expect(syncObjectCounts({ objectsProcessed: 50, errors: 2 })).toEqual({
      processed: 50,
      total: 50,
      errors: 2,
    });
  });
});

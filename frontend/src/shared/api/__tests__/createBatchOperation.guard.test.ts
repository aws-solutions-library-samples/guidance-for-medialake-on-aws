import { describe, expect, it } from 'vitest';
import { assertBatchSize } from '../createBatchOperation';

describe('batch size guard', () => {
  it('throws over 100 items', () => {
    expect(() => assertBatchSize(Array.from({ length: 101 }, (_, i) => i))).toThrow();
    expect(() => assertBatchSize(Array.from({ length: 100 }, (_, i) => i))).not.toThrow();
  });
});

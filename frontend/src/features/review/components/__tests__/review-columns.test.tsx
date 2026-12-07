import { describe, expect, it } from 'vitest';
import { buildReviewColumns } from '../review-columns';

describe('buildReviewColumns', () => {
  it('produces the expected columns in order, including an actions column', () => {
    const cols = buildReviewColumns((k) => k);
    expect(cols.map((c) => c.id)).toEqual([
      'content',
      'status',
      'priority',
      'assignees',
      'dueDate',
      '__actions',
    ]);
  });

  it('disables client-side sorting on all columns (API owns order)', () => {
    const cols = buildReviewColumns((k) => k);
    expect(cols.every((c) => c.enableSorting === false)).toBe(true);
  });
});

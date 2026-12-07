import { describe, expect, it } from 'vitest';
import { JOIN_POLICIES, withJoinPolicy, withOnFailure } from '../joinPolicy';

describe('withJoinPolicy', () => {
  it('never writes the default', () => {
    expect(withJoinPolicy({ a: 1 }, 'all_success')).toEqual({ a: 1 });
    expect(withJoinPolicy({ a: 1, join_policy: 'one_success' }, 'all_success')).toEqual({ a: 1 });
  });

  it('writes any other policy', () => {
    expect(withJoinPolicy({ a: 1 }, 'all_done')).toEqual({ a: 1, join_policy: 'all_done' });
    expect(withJoinPolicy({ join_policy: 'all_done' }, 'one_success')).toEqual({
      join_policy: 'one_success',
    });
  });

  it('offers exactly the backend policies', () => {
    expect(JOIN_POLICIES.map((p) => p.id).sort()).toEqual(
      ['all_done', 'all_success', 'none_failed_min_one_success', 'one_success'].sort()
    );
  });
});

describe('withOnFailure', () => {
  it('never writes the default and writes continue', () => {
    expect(withOnFailure({ a: 1, on_failure: 'continue' }, 'fail')).toEqual({ a: 1 });
    expect(withOnFailure({ a: 1 }, 'continue')).toEqual({ a: 1, on_failure: 'continue' });
  });
});

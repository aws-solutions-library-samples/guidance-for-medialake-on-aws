/**
 * Unit tests for the Select call-site adapters.
 *
 * `ignoreCleared` is the explicit, greppable way a call site declares "this
 * control has no clear affordance". Before the Select contract admitted null,
 * the primitive dropped it internally, so no call site had to make that
 * decision and none of them recorded it.
 */

import { describe, it, expect, vi } from 'vitest';
import { ignoreCleared } from '../select-utils';

describe('ignoreCleared', () => {
  it('forwards a selected key unchanged', () => {
    const handler = vi.fn();
    ignoreCleared(handler)('banana');
    expect(handler).toHaveBeenCalledExactlyOnceWith('banana');
  });

  it('swallows a cleared selection instead of forwarding null', () => {
    const handler = vi.fn();
    ignoreCleared(handler)(null);
    expect(handler).not.toHaveBeenCalled();
  });

  it('forwards the empty string, which is a real key and not a cleared state', () => {
    const handler = vi.fn();
    ignoreCleared(handler)('');
    expect(handler).toHaveBeenCalledExactlyOnceWith('');
  });

  it('returns a reusable adapter that keeps forwarding after a cleared value', () => {
    const handler = vi.fn();
    const onSelectionChange = ignoreCleared(handler);
    onSelectionChange('apple');
    onSelectionChange(null);
    onSelectionChange('cherry');
    expect(handler.mock.calls).toEqual([['apple'], ['cherry']]);
  });
});

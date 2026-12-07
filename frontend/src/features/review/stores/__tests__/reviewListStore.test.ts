/**
 * reviewListStore — queue view state outlives the queue page.
 *
 * "Back to reviews" remounts the page; the reviewer's search and filters must still be there.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import {
  MY_REVIEWS_FILTER_ID,
  useQueueAssignedFilter,
  useReviewListActions,
  useReviewListSelection,
  useReviewSearchText,
  useReviewStatusFilter,
} from '../reviewListStore';

beforeEach(() => {
  const { result } = renderHook(() => useReviewListActions());
  act(() => result.current.reset());
});

describe('reviewListStore', () => {
  it('starts on the My Reviews filter with no search', () => {
    expect(renderHook(() => useReviewListSelection()).result.current).toEqual({
      kind: 'filter',
      id: MY_REVIEWS_FILTER_ID,
    });
    expect(renderHook(() => useReviewSearchText()).result.current).toBe('');
  });

  it('keeps the selected queue and its view across a remount', () => {
    const first = renderHook(() => useReviewListActions());
    act(() => {
      first.result.current.select({ kind: 'queue', id: 'identity' });
      first.result.current.setQueueAssigned('waiting');
    });
    first.unmount();
    expect(renderHook(() => useReviewListSelection()).result.current).toEqual({
      kind: 'queue',
      id: 'identity',
    });
    expect(renderHook(() => useQueueAssignedFilter()).result.current).toBe('waiting');
  });

  it('keeps search and filters across an unmount and remount', () => {
    const first = renderHook(() => useReviewListActions());
    act(() => {
      first.result.current.setSearchText('long title');
      first.result.current.setStatusFilter('pending');
    });
    first.unmount();

    expect(renderHook(() => useReviewSearchText()).result.current).toBe('long title');
    expect(renderHook(() => useReviewStatusFilter()).result.current).toBe('pending');
  });
});

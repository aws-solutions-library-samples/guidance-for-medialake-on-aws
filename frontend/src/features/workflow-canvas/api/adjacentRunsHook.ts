/**
 * The run list behind the run bar's older / newer buttons.
 *
 * One page of the pipeline's runs, newest first, read lazily: further pages are
 * fetched only while the run on screen has not been found in what is loaded (a
 * deep link to a run from last month), and only up to a small cap — past it the
 * buttons are simply not offered, which is better than paging a whole history
 * to find a neighbour.
 */

import { useEffect } from 'react';
import { useExecutionsInfinite } from '@/features/pipelines/api/executions';
import type { Execution } from '@/features/pipelines/types';
import { adjacentRuns, type AdjacentRuns } from '../utils/adjacentRuns';

const PAGE_SIZE = 50;
/** Pages read while looking for the current run. 4 × 50 = the 200 newest. */
const MAX_PAGES = 4;

export function useAdjacentRuns(
  pipelineId: string | undefined,
  executionId: string
): AdjacentRuns<Execution> & { isLoading: boolean } {
  const query = useExecutionsInfinite(
    {
      pipeline_id: pipelineId ?? '',
      // The same scope the run drawer opens on, so a run reached from either
      // lands among the same neighbours. Test runs are what an author just ran.
      include_test: true,
      sort_by: 'start_time',
      sort_order: 'desc',
      secondary_sort_by: 'execution_id',
      secondary_sort_order: 'desc',
    },
    { pageSize: PAGE_SIZE, enabled: !!pipelineId }
  );

  const runs = (query.data?.pages ?? []).flatMap((page) => page.data.items as Execution[]);
  const pageCount = query.data?.pages.length ?? 0;
  const hasMore = !!query.hasNextPage;
  const result = adjacentRuns(runs, executionId, hasMore);

  const { fetchNextPage, isFetchingNextPage } = query;
  useEffect(() => {
    // Looking for the current run — or for an older neighbour at the page edge.
    const searching = !result.located || result.olderUnknown;
    if (searching && hasMore && !isFetchingNextPage && pageCount < MAX_PAGES) {
      void fetchNextPage();
    }
  }, [result.located, result.olderUnknown, hasMore, isFetchingNextPage, pageCount, fetchNextPage]);

  return { ...result, isLoading: query.isLoading };
}

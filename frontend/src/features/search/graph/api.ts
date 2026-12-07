import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { GraphSearchPlan, GraphSearchResult } from './types';

interface Envelope<T> {
  data: T;
}

export const graphSearchKeys = {
  all: ['search', 'graph'] as const,
  plan: (plan: GraphSearchPlan) => [...graphSearchKeys.all, plan] as const,
};

export async function postGraphSearch(
  plan: GraphSearchPlan,
  signal?: AbortSignal
): Promise<GraphSearchResult> {
  const response = await api.post<Envelope<GraphSearchResult>>('search/graph', plan, { signal });
  return response.data;
}

/** Run a graph search plan; disabled while `plan` is null. */
export function useGraphSearch(plan: GraphSearchPlan | null) {
  return useQuery({
    queryKey: plan ? graphSearchKeys.plan(plan) : graphSearchKeys.all,
    queryFn: ({ signal }) => postGraphSearch(plan as GraphSearchPlan, signal),
    enabled: plan !== null,
    staleTime: 60 * 1000,
    retry: false,
  });
}

/**
 * The plan behind "where do these entities appear together": each id its own set, the
 * assets and the moments holding all of them, grouped by location.
 */
export function togetherPlan(entityIds: readonly string[]): GraphSearchPlan | null {
  const ids = [...new Set(entityIds)].slice(0, 6);
  if (ids.length < 2) return null;
  const sets = ids.map((_, i) => `e${i}`);
  return {
    entities: ids.map((id, i) => ({ as: sets[i], ids: [id] })),
    assets: { withAll: sets },
    segments: { withAll: sets, limit: 50 },
    groupBy: { type: 'location' },
    limit: 20,
  };
}

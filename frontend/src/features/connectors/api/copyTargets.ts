/**
 * The connectors a copying connector type may write into.
 *
 * Kept apart from `./index`, like `./sources`: it imports nothing from there. Reads the
 * tenant's connector list only while a type that declares `copy_target` is being set up.
 */
import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, createQueryKeys, type ApiItemsResponse } from '@/shared/api';
import { copyTargetCandidates } from '../model/copyTarget';
import type { Connector, CopyTargetDeclaration } from '../types';

const connectorRootKeys = createQueryKeys('connectors');

export function useCopyTargetCandidates(
  declaration: CopyTargetDeclaration | null | undefined,
  enabled: boolean
) {
  const query = useQuery({
    queryKey: [...connectorRootKeys.lists(), 'copy-targets'] as const,
    queryFn: async ({ signal }) => {
      const response = await api.get<ApiItemsResponse<Connector>>('connectors', { signal });
      return response.data.items;
    },
    enabled: enabled && !!declaration,
    staleTime: 30 * 1000,
  });
  // A stable list: the wizard's form is rebuilt when the options it was given change.
  const candidates = useMemo(
    () => copyTargetCandidates(query.data, declaration),
    [query.data, declaration]
  );
  return { candidates, isReady: !declaration || query.isSuccess };
}

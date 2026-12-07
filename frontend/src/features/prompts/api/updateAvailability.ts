/**
 * Prompt standalone-version update availability — the bulk read for a page of
 * prompts.
 *
 * Orthogonal to the template-lineage answer (`useTemplateUpdateAvailability`): a
 * prompt with no template still publishes integer versions a consumer can lag.
 * One call per page, keyed `{promptId}@{version}`; mirrors the node hook.
 */
import { useQuery } from '@tanstack/react-query';

import { api } from '@/shared/api';
import type { UpdateAvailability } from '@/shared/api/updateAvailability';

export interface PromptVersionRef {
  promptId: string;
  version: number;
}

interface Row extends UpdateAvailability {
  promptId: string;
  ref: string;
}

export function promptUpdateKeyOf(ref: PromptVersionRef): string {
  return `${ref.promptId}@${ref.version}`;
}

export function usePromptUpdateAvailability(refs: PromptVersionRef[]) {
  return useQuery({
    queryKey: ['prompts', 'update-availability', [...refs.map(promptUpdateKeyOf)].sort().join(',')],
    enabled: refs.length > 0,
    staleTime: 60_000,
    queryFn: async (): Promise<Record<string, UpdateAvailability>> => {
      const response = await api.post<{ data?: { items?: Row[] } }>('prompts/update-availability', {
        refs: refs.map((r) => ({ promptId: r.promptId, version: r.version })),
      });
      const items = response.data?.items ?? [];
      return Object.fromEntries(items.map((item) => [item.ref, item]));
    },
  });
}

/**
 * Agent skill update availability — the bulk read for a page of skill
 * assignments.
 *
 * A PINNED skill assignment can lag the skill's current published version;
 * TRACK_LATEST never does. One call per page, keyed `{skillId}@{version}`.
 */
import { useQuery } from '@tanstack/react-query';

import { api } from '@/shared/api';
import type { UpdateAvailability } from '@/shared/api/updateAvailability';

export interface SkillVersionRef {
  skillId: string;
  selector: string;
  version: string | null;
}

interface Row extends UpdateAvailability {
  skillId: string;
  ref: string;
}

export function skillUpdateKeyOf(ref: SkillVersionRef): string {
  return `${ref.skillId}@${ref.version}`;
}

export function useSkillUpdateAvailability(refs: SkillVersionRef[]) {
  return useQuery({
    queryKey: [
      'agents',
      'skill-update-availability',
      [...refs.map(skillUpdateKeyOf)].sort().join(','),
    ],
    enabled: refs.length > 0,
    staleTime: 60_000,
    queryFn: async (): Promise<Record<string, UpdateAvailability>> => {
      const response = await api.post<{ data?: { items?: Row[] } }>(
        'agents/skills/update-availability',
        {
          refs: refs.map((r) => ({ skillId: r.skillId, selector: r.selector, version: r.version })),
        }
      );
      const items = response.data?.items ?? [];
      return Object.fromEntries(items.map((item) => [item.ref, item]));
    },
  });
}

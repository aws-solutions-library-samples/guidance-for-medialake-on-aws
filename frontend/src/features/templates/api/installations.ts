/**
 * Installation API hooks — what the tenant has installed, and uninstalling it.
 *
 * An installation is one tenant's standing installation of one catalog entry, addressed
 * by `plane` + `entryId`. Its resources are **shared**: a resource another installation
 * also uses is reported with every consumer, and uninstalling only removes a resource no
 * other installation uses and the tenant has not modified. That rule is the server's;
 * nothing here predicts which resources an uninstall will remove.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import { api } from '@/shared/api';

import type { ImportJob, Installation } from '../types';

import { jobKeys, recordJobVersion } from './jobs';

const INSTALLATIONS_PATH = 'templates/installations';

export const installationKeys = {
  all: ['templates', 'installations'] as const,
  list: () => [...installationKeys.all, 'list'] as const,
  detail: (plane: string, entryId: string) =>
    [...installationKeys.all, 'detail', plane, entryId] as const,
};

export function installationPath(plane: string, entryId: string): string {
  return `${INSTALLATIONS_PATH}/${encodeURIComponent(plane)}/${encodeURIComponent(entryId)}`;
}

/** Every entry this tenant has installed. */
export function useInstallations() {
  return useQuery({
    queryKey: installationKeys.list(),
    queryFn: async (): Promise<Installation[]> => {
      const response = await api.get<{ data?: { items?: Installation[] } }>(INSTALLATIONS_PATH);
      return response.data?.items ?? [];
    },
  });
}

/** One installation, with the shared record of each resource it uses. */
export function useInstallation(plane: string, entryId: string, enabled = true) {
  return useQuery({
    queryKey: installationKeys.detail(plane, entryId),
    enabled: enabled && Boolean(plane && entryId),
    queryFn: async (): Promise<Installation> => {
      const response = await api.get<{ data?: Installation }>(installationPath(plane, entryId));
      if (!response.data) throw new Error('Installation response carried no data');
      return response.data;
    },
  });
}

/** Start an uninstall. Returns the uninstall job, which the job page then tracks. */
export function useUninstall() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: { plane: string; entryId: string }): Promise<ImportJob> => {
      const response = await api.delete<{ data?: ImportJob }>(
        installationPath(input.plane, input.entryId)
      );
      if (!response.data?.jobId) throw new Error('Uninstall response carried no job');
      return response.data;
    },
    onSuccess: (job) => {
      if (job.jobId) {
        recordJobVersion(job.jobId, job.version);
        queryClient.setQueryData(jobKeys.detail(job.jobId), job);
      }
      void queryClient.invalidateQueries({ queryKey: installationKeys.all });
      void queryClient.invalidateQueries({ queryKey: jobKeys.all });
    },
  });
}

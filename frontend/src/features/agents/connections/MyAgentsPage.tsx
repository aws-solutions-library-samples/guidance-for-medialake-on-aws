/**
 * MyAgentsPage.
 *
 * Connected accounts (the shared ConnectionList) and saved default models.
 * Each section loads and fails on its own. The user's own MCP servers and
 * skills sections arrive with the management screens.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { Button, Skeleton } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { listAgentNames, listModelProfiles } from '@/features/agents/api/agentsApi';
import { ConnectionList } from './ConnectionList';
import { McpServerGrid } from '../servers/McpServerGrid';
import { usePolicy } from '../policy/AgentPolicyForm';
import { PendingActionsList } from '../management/ManagementPages';
import { Surface } from '@/shared/components/ui/primitives';

interface ModelDefault {
  agentId: string;
  modelProfileId: string;
  updatedAt?: string;
}

const defaultsKey = ['agents', 'model-defaults'] as const;

/** "My MCP servers": the user's own servers, under a notice when the tenant allows none. */
function MyServersSection() {
  const { t } = useI18n(['agents']);
  const policy = usePolicy();
  const allowed = policy.data?.userServersAllowed ?? false;
  return (
    <>
      {policy.data && !allowed && (
        <Surface role="note" className="p-3 text-sm">
          {t('agents:MY_AGENTS.SERVERS_OFF', {
            defaultValue: "Your tenant doesn't allow personal MCP servers.",
          })}
        </Surface>
      )}
      <McpServerGrid
        ownerScope="user"
        canManage
        canAdd={allowed}
        emptyText={t('agents:MY_AGENTS.NO_SERVERS', {
          defaultValue: "You haven't added any MCP servers",
        })}
      />
    </>
  );
}

function DefaultModelsSection() {
  const { t } = useI18n(['agents']);
  const queryClient = useQueryClient();
  const [announce, setAnnounce] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const defaults = useQuery({
    queryKey: defaultsKey,
    queryFn: async () =>
      (await api.get<{ data: { items: ModelDefault[] } }>('agents/model-defaults')).data.items,
  });
  const names = useQuery({
    queryKey: ['agents', 'names'],
    queryFn: listAgentNames,
    staleTime: 300_000,
  });
  const models = useQuery({
    queryKey: ['agents', 'models', 'all'],
    queryFn: listModelProfiles,
    staleTime: 300_000,
  });
  const clear = useMutation({
    mutationFn: (agentId: string) =>
      api.delete(`agents/model-defaults/${encodeURIComponent(agentId)}`),
    onMutate: async (agentId) => {
      setFailed(null);
      const before = queryClient.getQueryData<ModelDefault[]>(defaultsKey);
      queryClient.setQueryData<ModelDefault[]>(defaultsKey, (rows) =>
        (rows ?? []).filter((r) => r.agentId !== agentId)
      );
      return { before };
    },
    onError: (_e, agentId, ctx) => {
      queryClient.setQueryData(defaultsKey, ctx?.before);
      setFailed(agentId);
    },
    onSuccess: (_d, agentId) => {
      setAnnounce(
        t('agents:MY_AGENTS.DEFAULT_CLEARED', {
          defaultValue: 'Your next chat with {{agent}} uses its default model.',
          agent: names.data?.get(agentId) ?? agentId,
        })
      );
      void queryClient.invalidateQueries({ queryKey: ['agents', 'sessions'] });
    },
  });

  if (defaults.isLoading) return <Skeleton variant="rectangular" />;
  if (defaults.isError) {
    return (
      <div className="flex items-center gap-2">
        <p role="alert">
          {t('agents:MY_AGENTS.DEFAULTS_FAILED', {
            defaultValue: "Saved models couldn't be loaded",
          })}
        </p>
        <Button size="sm" onPress={() => void defaults.refetch()}>
          {t('agents:CONNECTIONS.RETRY', { defaultValue: 'Retry' })}
        </Button>
      </div>
    );
  }
  const modelName = (id: string) => models.data?.find((m) => m.id === id)?.displayName ?? id;
  return (
    <>
      {!defaults.data?.length ? (
        <p className="text-sm">
          {t('agents:MY_AGENTS.NO_DEFAULTS', {
            defaultValue: "You haven't saved a default model for any assistant.",
          })}
        </p>
      ) : (
        <ul className="flex flex-col gap-2">
          {defaults.data.map((row) => (
            <li
              key={row.agentId}
              className="flex items-center justify-between gap-2 rounded border border-[var(--surface-border)] p-3"
            >
              <span>
                {names.data?.get(row.agentId) ?? row.agentId}
                <span className="ml-2 text-xs opacity-70">{modelName(row.modelProfileId)}</span>
              </span>
              <Button size="sm" variant="ghost" onPress={() => clear.mutate(row.agentId)}>
                {t('agents:MY_AGENTS.CLEAR', { defaultValue: 'Clear' })}
              </Button>
              {failed === row.agentId && (
                <span role="alert" className="text-xs">
                  {t('agents:MY_AGENTS.CLEAR_FAILED', {
                    defaultValue: "It wasn't cleared. Try again.",
                  })}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {announce && (
        <p role="status" className="sr-only">
          {announce}
        </p>
      )}
    </>
  );
}

export function MyAgentsPage() {
  const { t } = useI18n(['agents']);
  return (
    <main className="mx-auto flex max-w-3xl flex-col gap-8 p-6">
      <h1 className="text-xl font-semibold">
        {t('agents:MY_AGENTS.TITLE', { defaultValue: 'My agents and connections' })}
      </h1>
      <section aria-labelledby="my-servers" className="flex flex-col gap-3">
        <h2 id="my-servers" className="text-lg font-medium">
          {t('agents:MY_AGENTS.SERVERS', { defaultValue: 'My MCP servers' })}
        </h2>
        <FeatureErrorBoundary feature="MyServers">
          <MyServersSection />
        </FeatureErrorBoundary>
      </section>
      <section aria-labelledby="my-connections" className="flex flex-col gap-3">
        <h2 id="my-connections" className="text-lg font-medium">
          {t('agents:MY_AGENTS.CONNECTIONS', { defaultValue: 'Connected accounts' })}
        </h2>
        <ConnectionList />
      </section>
      <PendingActionsList hideWhenEmpty />
      <section aria-labelledby="my-default-models" className="flex flex-col gap-3">
        <h2 id="my-default-models" className="text-lg font-medium">
          {t('agents:MY_AGENTS.DEFAULT_MODELS', { defaultValue: 'Default models' })}
        </h2>
        <DefaultModelsSection />
      </section>
    </main>
  );
}

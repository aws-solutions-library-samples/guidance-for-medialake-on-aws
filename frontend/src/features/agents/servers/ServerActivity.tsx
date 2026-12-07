/**
 * ServerActivity — the Activity tab.
 *
 * The server's registry changes and recent tool calls, newest first, from
 * `GET /agents/mcp-servers/{serverId}/activity`, with "Load more" for the next
 * page. A tool call shows the tool, the outcome and when; the API never says who
 * made it. Only whoever may manage the server reads it; anyone else gets a 404,
 * shown here as a note rather than an error.
 */
import { useInfiniteQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';

export interface ServerActivityEntry {
  kind: 'registry_changed' | 'tool_called' | string;
  occurredAt: string;
  performedBy?: string | null;
  change?: { event?: string } | null;
  toolId?: string | null;
  outcome?: string | null;
}

interface ActivityPage {
  items: ServerActivityEntry[];
  pagination?: { nextCursor?: string | null };
}

function activityUrl(serverId: string, cursor?: string | null): string {
  const base = `agents/mcp-servers/${encodeURIComponent(serverId)}/activity`;
  return cursor ? `${base}?cursor=${encodeURIComponent(cursor)}` : base;
}

export function useServerActivity(serverId: string) {
  return useInfiniteQuery({
    queryKey: ['agents', 'mcp-servers', 'activity', serverId],
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) =>
      (await api.get<{ data: ActivityPage }>(activityUrl(serverId, pageParam))).data,
    getNextPageParam: (last) => last.pagination?.nextCursor ?? null,
    staleTime: 15_000,
  });
}

export function ServerActivity({ serverId }: { serverId: string }) {
  const { t } = useI18n(['agents']);
  const activity = useServerActivity(serverId);

  if (activity.isLoading) {
    return <p aria-busy="true">{t('agents:ACTIVITY.LOADING', { defaultValue: 'Loading…' })}</p>;
  }
  const status = (activity.error as { status?: number } | null)?.status;
  if (status === 404 || status === 403) {
    return (
      <p>
        {t('agents:ACTIVITY.NOT_ALLOWED', {
          defaultValue: 'Only whoever manages this server can see its activity.',
        })}
      </p>
    );
  }
  if (activity.isError) {
    return (
      <Button onPress={() => void activity.refetch()}>
        {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
      </Button>
    );
  }
  const entries = (activity.data?.pages ?? []).flatMap((p) => p.items);
  if (entries.length === 0) {
    return (
      <p>
        {t('agents:ACTIVITY.EMPTY', {
          defaultValue: 'No activity in the last 30 days.',
        })}
      </p>
    );
  }
  return (
    <div className="flex flex-col gap-2">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left">
            <th scope="col">{t('agents:ACTIVITY.WHEN', { defaultValue: 'When' })}</th>
            <th scope="col">{t('agents:ACTIVITY.WHAT', { defaultValue: 'What' })}</th>
            <th scope="col">{t('agents:ACTIVITY.DETAIL', { defaultValue: 'Detail' })}</th>
            <th scope="col">{t('agents:ACTIVITY.BY', { defaultValue: 'By' })}</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry, index) => (
            <tr key={`${entry.occurredAt}-${index}`}>
              <td>
                <time dateTime={entry.occurredAt}>
                  {new Date(entry.occurredAt).toLocaleString()}
                </time>
              </td>
              <td>
                {entry.kind === 'tool_called'
                  ? t('agents:ACTIVITY.TOOL_CALL', { defaultValue: 'Tool call' })
                  : t('agents:ACTIVITY.CHANGE', { defaultValue: 'Registry change' })}
              </td>
              <td>
                {entry.kind === 'tool_called' ? (
                  <>
                    <span className="font-mono text-xs">{entry.toolId}</span>
                    {entry.outcome ? (
                      <span className="ml-2 opacity-70">{entry.outcome}</span>
                    ) : null}
                  </>
                ) : (
                  <span>{entry.change?.event ?? ''}</span>
                )}
              </td>
              <td>{entry.kind === 'tool_called' ? '' : (entry.performedBy ?? '')}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {activity.hasNextPage ? (
        <Button
          onPress={() => void activity.fetchNextPage()}
          isDisabled={activity.isFetchingNextPage}
        >
          {t('agents:ACTIVITY.MORE', { defaultValue: 'Load more' })}
        </Button>
      ) : null}
    </div>
  );
}

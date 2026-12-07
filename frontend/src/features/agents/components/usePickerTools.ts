/**
 * What a ToolPicker needs: every tool row (retired ones too, to name what an
 * existing version still requests) and the servers, to group and label them.
 */
import { useQuery } from '@tanstack/react-query';
import { agentKeys, listAllTools } from '../api/agentsApi';
import { useMcpServers } from '../servers/serversApi';
import type { PickerServer } from './toolGroups';
import type { ToolDefinition } from '../types';

export function usePickerTools(): {
  tools: ToolDefinition[];
  servers: PickerServer[];
  isLoading: boolean;
} {
  const tools = useQuery({
    queryKey: [...agentKeys.all, 'tools', 'all'],
    queryFn: listAllTools,
    staleTime: 60_000,
  });
  const servers = useMcpServers({});
  return {
    tools: tools.data ?? [],
    servers: (servers.data ?? []) as PickerServer[],
    isLoading: tools.isLoading,
  };
}

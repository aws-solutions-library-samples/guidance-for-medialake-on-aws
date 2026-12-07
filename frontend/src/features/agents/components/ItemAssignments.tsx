/**
 * ItemAssignments: which agents an MCP server
 * or a skill is assigned to, with assign and unassign.
 *
 * A platform or tenant item reaches an agent's runs once it is assigned to that
 * agent. Team and personal items need no record: they reach the agents whose
 * version accepts user-supplied tools. Assigning needs agents:manage (platform
 * rows platform.agents:manage); the API decides.
 */
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { Button, Select, SelectItem, Skeleton } from '@/shared/components/ui/primitives';
import { listAllAgents } from '../api/agentsApi';
import { assignmentsKey, useItemAssignments, type AssignableItemType } from './useItemAssignments';
import type { OwnerScope } from '../types';

export interface ItemAssignmentTexts {
  /** Shown for a team or personal item, which needs no assignment. */
  personal: string;
  /** What an assignment does for this kind of item. */
  help: string;
  /** Shown when the API refuses with 403. */
  forbidden: string;
}

export function ItemAssignments({
  itemType,
  itemId,
  ownerScope,
  canManage,
  texts,
}: {
  itemType: AssignableItemType;
  itemId: string;
  ownerScope: OwnerScope | string;
  canManage: boolean;
  texts: ItemAssignmentTexts;
}) {
  const { t } = useI18n(['agents']);
  const queryClient = useQueryClient();
  const [agentId, setAgentId] = useState<string>('');
  const [error, setError] = useState<string | null>(null);
  const personal = ownerScope === 'team' || ownerScope === 'user';
  const agents = useQuery({
    queryKey: ['agents', 'all'],
    queryFn: listAllAgents,
    staleTime: 60_000,
    enabled: !personal,
  });
  const usable = (agents.data ?? []).filter((a) => a.status === 'active' && !!a.defaultVersion);
  const assignments = useItemAssignments(itemType, itemId, !personal);
  const scope = ownerScope === 'platform' ? 'platform' : 'tenant';
  const refresh = () =>
    queryClient.invalidateQueries({ queryKey: assignmentsKey(itemType, itemId) });
  const failed = (e: unknown) =>
    setError(
      (e as { status?: number } | null)?.status === 403
        ? texts.forbidden
        : t('agents:ASSIGN.FAILED', { defaultValue: "That didn't work. Try again." })
    );
  const assign = useMutation({
    mutationFn: (id: string) =>
      api.post(
        'agents/assignments',
        { agentId: id, itemType, itemId, scope },
        { headers: { 'Idempotency-Key': crypto.randomUUID() } }
      ),
    onSuccess: () => {
      setAgentId('');
      void refresh();
    },
    onError: failed,
  });
  const unassign = useMutation({
    mutationFn: (id: string) => api.delete(`agents/assignments/${encodeURIComponent(id)}`),
    onSuccess: () => void refresh(),
    onError: failed,
  });

  if (personal) return <p className="text-sm opacity-70">{texts.personal}</p>;
  if (agents.isLoading || assignments.isLoading) return <Skeleton variant="rectangular" />;
  if (agents.isError || assignments.isError) {
    return (
      <Button size="sm" onPress={() => void Promise.all([agents.refetch(), assignments.refetch()])}>
        {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
      </Button>
    );
  }
  const name = (id: string) => (agents.data ?? []).find((a) => a.id === id)?.displayName ?? id;
  const assignedIds = new Set((assignments.data ?? []).map((a) => a.agentId));
  const choices = usable
    .filter((a) => !assignedIds.has(a.id))
    .map((a) => ({ id: a.id, label: a.displayName }));

  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm opacity-70">{texts.help}</p>
      {assignments.data && assignments.data.length > 0 ? (
        <ul className="flex flex-col gap-2">
          {assignments.data.map((a) => (
            <li
              key={a.id}
              className="flex items-center justify-between rounded border border-[var(--surface-border)] p-2"
            >
              <span>{name(a.agentId)}</span>
              {canManage && (
                <Button
                  size="sm"
                  variant="ghost"
                  isDisabled={unassign.isPending}
                  onPress={() => unassign.mutate(a.id)}
                >
                  {t('agents:ASSIGN.REMOVE', { defaultValue: 'Unassign' })}
                </Button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm">
          {t('agents:ASSIGN.NONE', { defaultValue: 'Not assigned to any assistant yet.' })}
        </p>
      )}
      {canManage && choices.length > 0 && (
        <div className="flex items-end gap-2">
          <Select
            label={t('agents:ASSIGN.AGENT', { defaultValue: 'Assistant' })}
            items={choices}
            selectedKey={agentId || null}
            onSelectionChange={(key) => setAgentId(key ? String(key) : '')}
          >
            {(item: { id: string; label: string }) => (
              <SelectItem id={item.id}>{item.label}</SelectItem>
            )}
          </Select>
          <Button
            size="sm"
            variant="primary"
            isDisabled={!agentId || assign.isPending}
            onPress={() => assign.mutate(agentId)}
          >
            {t('agents:ASSIGN.ADD', { defaultValue: 'Assign' })}
          </Button>
        </div>
      )}
      {error && (
        <p role="alert" className="text-xs">
          {error}
        </p>
      )}
    </div>
  );
}

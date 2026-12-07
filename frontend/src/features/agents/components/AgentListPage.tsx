/**
 * Agent list (`GET /agents`, `POST /agents`).
 *
 * An agent is a body (name, owner, status, default version); its behaviour is
 * published as versions on the detail page. Search and the status filter apply
 * to the loaded list. The Usage tab is separate.
 */

import { useCallback, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Button, Dialog, Input, Select, SelectItem } from '@/config/design-system';
import { Tab, TabList, TabPanel, Tabs } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import { agentKeys, createAgent, listAllAgents } from '../api/agentsApi';
import { AgentsUsagePanel } from './AgentsUsagePanel';
import type { Agent } from '../types';
import { AgentStatusBadge } from './AgentStatusBadge';

function AgentCard({ agent, onSelect }: { agent: Agent; onSelect: (id: string) => void }) {
  const { t } = useI18n('agents');
  return (
    <button
      type="button"
      onClick={() => onSelect(agent.id)}
      className="w-full text-left p-4 surface-backdrop rounded-lg border border-border hover:border-primary transition-colors"
    >
      <div className="flex items-center justify-between mb-2">
        <h3 className="text-text font-medium truncate">{agent.displayName}</h3>
        <AgentStatusBadge status={agent.status} t={t} />
      </div>
      <div className="flex items-center gap-3 text-xs text-text-tertiary">
        <span>
          {agent.defaultVersion
            ? t('LIST.VERSION', { version: agent.defaultVersion })
            : t('LIST.NO_VERSION')}
        </span>
        {agent.capabilities.length > 0 && (
          <span className="truncate">{agent.capabilities.join(', ')}</span>
        )}
        <span className="ml-auto">
          {agent.systemManaged
            ? t('LIST.TYPE_SYSTEM')
            : t(`LIST.OWNER_${agent.ownerScope.toUpperCase()}`)}
        </span>
      </div>
    </button>
  );
}

function AgentListContent() {
  const { t } = useI18n('agents');
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState<string>('');
  const [showCreate, setShowCreate] = useState(false);
  const [createForm, setCreateForm] = useState({ displayName: '', capabilities: '' });
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const statusOptions = [
    { id: '', label: t('LIST.STATUS_ALL') },
    { id: 'draft', label: t('LIST.STATUS_DRAFT') },
    { id: 'active', label: t('LIST.STATUS_ACTIVE') },
    { id: 'disabled', label: t('LIST.STATUS_DISABLED') },
    { id: 'retired', label: t('LIST.STATUS_RETIRED') },
  ];

  const { data, isLoading, error } = useQuery({
    queryKey: agentKeys.lists(),
    queryFn: listAllAgents,
    staleTime: 5000,
  });

  const agents = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (data ?? []).filter(
      (a) =>
        (!statusFilter || a.status === statusFilter) &&
        (!needle || a.displayName.toLowerCase().includes(needle) || a.id.includes(needle))
    );
  }, [data, search, statusFilter]);

  const createMutation = useMutation({
    mutationFn: () =>
      createAgent({
        ownerScope: 'tenant',
        displayName: createForm.displayName.trim(),
        capabilities: createForm.capabilities
          .split(',')
          .map((c) => c.trim())
          .filter(Boolean),
      }),
    onSuccess: (agent) => {
      void queryClient.invalidateQueries({ queryKey: agentKeys.lists() });
      setShowCreate(false);
      setCreateForm({ displayName: '', capabilities: '' });
      if (agent?.id) navigate({ to: '/workflows/agents/$agentId', params: { agentId: agent.id } });
    },
  });

  const handleSelect = useCallback(
    (agentId: string) => navigate({ to: '/workflows/agents/$agentId', params: { agentId } }),
    [navigate]
  );

  return (
    <div className="flex flex-col h-full p-6 gap-4">
      <div className="flex items-center justify-between" data-onboarding="agents-header">
        <h1 className="text-xl font-semibold text-text">{t('LIST.TITLE')}</h1>
        <Button variant="primary" onPress={() => setShowCreate(true)}>
          {t('LIST.CREATE')}
        </Button>
      </div>

      <Dialog
        isOpen={showCreate}
        onClose={() => setShowCreate(false)}
        size="lg"
        aria-label={t('CREATE_MODAL.TITLE')}
      >
        <div className="space-y-4">
          <h2 className="text-lg font-semibold text-text">{t('CREATE_MODAL.TITLE')}</h2>
          <Input
            label={t('CREATE_MODAL.NAME')}
            value={createForm.displayName}
            onChange={(value) => setCreateForm((f) => ({ ...f, displayName: value }))}
            placeholder={t('CREATE_MODAL.NAME_PLACEHOLDER')}
            autoFocus
          />
          <Input
            label={t('CREATE_MODAL.CAPABILITIES')}
            value={createForm.capabilities}
            onChange={(value) => setCreateForm((f) => ({ ...f, capabilities: value }))}
            placeholder={t('CREATE_MODAL.CAPABILITIES_PLACEHOLDER')}
          />
          <p className="text-xs text-text-tertiary">{t('CREATE_MODAL.VERSION_HINT')}</p>
        </div>
        <div className="flex gap-2 justify-end mt-6">
          <Button onPress={() => setShowCreate(false)} variant="secondary">
            {t('CREATE_MODAL.CANCEL')}
          </Button>
          <Button
            onPress={() => createMutation.mutate()}
            variant="primary"
            isDisabled={!createForm.displayName.trim() || createMutation.isPending}
          >
            {createMutation.isPending ? t('CREATE_MODAL.CREATING') : t('CREATE_MODAL.CREATE')}
          </Button>
        </div>
        {createMutation.isError && (
          <p className="text-sm text-danger mt-3" role="alert">
            {createMutation.error instanceof Error
              ? createMutation.error.message
              : t('CREATE_MODAL.FAILED')}
          </p>
        )}
      </Dialog>

      <Tabs aria-label={t('LIST.TABS_LABEL')}>
        <TabList>
          <Tab id="agents">{t('LIST.TABS.AGENTS')}</Tab>
          <Tab id="usage">{t('LIST.TABS.USAGE')}</Tab>
        </TabList>

        <TabPanel id="agents">
          <div className="flex flex-col gap-4" data-onboarding="agents-list">
            <div className="flex gap-3 items-end">
              <div className="flex-1">
                <Input
                  label={t('LIST.SEARCH')}
                  value={search}
                  onChange={setSearch}
                  placeholder={t('LIST.SEARCH_PLACEHOLDER')}
                />
              </div>
              <Select<{ id: string; label: string }>
                label={t('LIST.STATUS')}
                items={statusOptions}
                selectedKey={statusFilter}
                onSelectionChange={(key) => setStatusFilter(key as string)}
                className="min-w-[150px]"
              >
                {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
              </Select>
            </div>

            {isLoading ? (
              <div className="flex items-center justify-center py-12">
                <div className="animate-spin h-6 w-6 border-2 border-primary border-t-transparent rounded-full" />
              </div>
            ) : error ? (
              <div
                className="flex flex-col items-center justify-center py-12 text-danger"
                role="alert"
              >
                <p>{t('LIST.LOAD_FAILED')}</p>
                <p className="text-sm text-text-secondary mt-1">
                  {error instanceof Error ? error.message : t('LIST.UNKNOWN_ERROR')}
                </p>
              </div>
            ) : agents.length === 0 ? (
              <div className="flex flex-col items-center justify-center py-12 text-text-secondary">
                <p>{t('LIST.EMPTY')}</p>
                <p className="text-sm mt-1">{t('LIST.EMPTY_HINT')}</p>
              </div>
            ) : (
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                {agents.map((agent) => (
                  <AgentCard key={agent.id} agent={agent} onSelect={handleSelect} />
                ))}
              </div>
            )}
          </div>
        </TabPanel>

        <TabPanel id="usage">
          <AgentsUsagePanel />
        </TabPanel>
      </Tabs>
    </div>
  );
}

export function AgentListPage() {
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="agents-list" onReset={reset}>
          <AgentListContent />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

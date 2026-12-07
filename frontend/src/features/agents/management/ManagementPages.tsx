/**
 * The management pages and their shared approvals lists.
 *
 * AgentCataloguePage (operators): platform servers, every tool, and the
 * platform servers waiting for approval.
 * AgentsAndToolsPage (tenant admins): platform items to enable for the
 * tenant, the tenant's own servers, the policy and the approvals.
 * TeamAgentToolsSection: a team's servers, under a notice when the tenant
 * does not allow team servers.
 */
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { usePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  Skeleton,
  Surface,
  Switch,
  Tab,
  TabList,
  TabPanel,
  Tabs,
  toast,
} from '@/shared/components/ui/primitives';
import { AgentPolicyForm, policyKey, savePolicy, usePolicy } from '../policy/AgentPolicyForm';
import { McpServerGrid, ServerBadges, ServerRowActions } from '../servers/McpServerGrid';
import { useMcpServers, usePendingActions, useTools } from '../servers/serversApi';
import { InAppLink } from '@/shared/components/navigation';

export function ServerApprovals({ ownerScope }: { ownerScope?: 'platform' | 'tenant' }) {
  const { t } = useI18n(['agents']);
  const { can } = usePermission();
  const servers = useMcpServers({
    approvalStatus: 'pending',
    ...(ownerScope ? { ownerScope } : {}),
  });
  if (servers.isLoading) return <Skeleton variant="rectangular" />;
  if (servers.isError) {
    return (
      <Button size="sm" onPress={() => void servers.refetch()}>
        {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
      </Button>
    );
  }
  // A retired server waits for nothing.
  const rows = (servers.data ?? []).filter(
    (s) => s.status !== 'retired' && (ownerScope === 'platform' || s.ownerScope !== 'platform')
  );
  if (!rows.length) {
    return (
      <p className="text-sm">
        {t('agents:APPROVALS.NO_SERVERS', { defaultValue: 'No servers are waiting for approval.' })}
      </p>
    );
  }
  return (
    <ul className="flex flex-col gap-2">
      {rows.map((s) => (
        <li
          key={s.id}
          className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--surface-border)] p-3"
        >
          <span>
            {s.displayName} <span className="text-xs opacity-70">({s.ownerScope})</span>
          </span>
          <ServerBadges server={s} />
          <ServerRowActions
            server={s}
            canManage={can('manage', 'Agent') || can('manage', 'PlatformAgent')}
          />
        </li>
      ))}
    </ul>
  );
}

export function PendingActionsList({ hideWhenEmpty = false }: { hideWhenEmpty?: boolean }) {
  const { t } = useI18n(['agents']);
  const actions = usePendingActions();
  if (actions.isLoading) return hideWhenEmpty ? null : <Skeleton variant="rectangular" />;
  if (actions.isError) {
    return hideWhenEmpty ? null : (
      <Button size="sm" onPress={() => void actions.refetch()}>
        {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
      </Button>
    );
  }
  if (!actions.data?.length) {
    return hideWhenEmpty ? null : (
      <p className="text-sm">
        {t('agents:APPROVALS.NO_ACTIONS', {
          defaultValue: 'No agent actions are waiting for approval.',
        })}
      </p>
    );
  }
  return (
    <ul className="flex flex-col gap-2">
      {actions.data.map((a) => (
        <li
          key={a.id}
          className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--surface-border)] p-3"
        >
          <span>{a.summary || a.toolRef}</span>
          <Badge variant="warning">{a.effectClass}</Badge>
          <InAppLink className="underline" href={`/interrupts/${encodeURIComponent(a.id)}`}>
            {t('agents:APPROVALS.REVIEW', { defaultValue: 'Review' })}
          </InAppLink>
        </li>
      ))}
    </ul>
  );
}

function ToolsCatalogue() {
  const { t } = useI18n(['agents']);
  const tools = useTools();
  if (tools.isLoading) return <Skeleton variant="rectangular" />;
  if (tools.isError) {
    return (
      <Button size="sm" onPress={() => void tools.refetch()}>
        {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
      </Button>
    );
  }
  if (!tools.data?.length)
    return (
      <p className="text-sm">{t('agents:CATALOGUE.NO_TOOLS', { defaultValue: 'No tools yet.' })}</p>
    );
  return (
    <table className="w-full text-sm">
      <thead>
        <tr className="text-left">
          <th scope="col">{t('agents:DETAIL_SERVER.TOOL', { defaultValue: 'Tool' })}</th>
          <th scope="col">{t('agents:CATALOGUE.SERVER', { defaultValue: 'Server' })}</th>
          <th scope="col">{t('agents:DETAIL_SERVER.EFFECT', { defaultValue: 'Effect' })}</th>
          <th scope="col">{t('agents:DETAIL_SERVER.TOOL_STATUS', { defaultValue: 'Status' })}</th>
        </tr>
      </thead>
      <tbody>
        {tools.data.map((tool) => (
          <tr key={tool.id} className="border-t border-[var(--surface-border)]">
            <td className="py-2">{tool.name}</td>
            <td>{tool.serverId}</td>
            <td>{tool.effectClass}</td>
            <td>{tool.status}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function AgentCataloguePage() {
  const { t } = useI18n(['agents']);
  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-4 p-6">
      <h1 className="text-xl font-semibold">
        {t('agents:CATALOGUE.TITLE', { defaultValue: 'Agent catalogue' })}
      </h1>
      <Tabs aria-label={t('agents:CATALOGUE.TITLE', { defaultValue: 'Agent catalogue' })}>
        <TabList>
          <Tab id="servers">
            {t('agents:CATALOGUE.TAB_SERVERS', { defaultValue: 'MCP servers' })}
          </Tab>
          <Tab id="tools">{t('agents:CATALOGUE.TAB_TOOLS', { defaultValue: 'Tools' })}</Tab>
          <Tab id="approvals">
            {t('agents:CATALOGUE.TAB_APPROVALS', { defaultValue: 'Approvals' })}
          </Tab>
        </TabList>
        <TabPanel id="servers">
          <McpServerGrid ownerScope="platform" canManage canAdd />
        </TabPanel>
        <TabPanel id="tools">
          <ToolsCatalogue />
        </TabPanel>
        <TabPanel id="approvals">
          <ServerApprovals ownerScope="platform" />
        </TabPanel>
      </Tabs>
    </main>
  );
}

/** Catalogue tab: platform servers a tenant admin enables for the tenant. */
function CatalogueEnablements() {
  const { t } = useI18n(['agents']);
  const queryClient = useQueryClient();
  const policy = usePolicy();
  const servers = useMcpServers({ ownerScope: 'platform' });
  const [pending, setPending] = useState<string | null>(null);
  if (policy.isLoading || servers.isLoading) return <Skeleton variant="rectangular" />;
  if (policy.isError || servers.isError || !policy.data) {
    return (
      <Button size="sm" onPress={() => void Promise.all([policy.refetch(), servers.refetch()])}>
        {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
      </Button>
    );
  }
  const rows = (servers.data ?? []).filter(
    (s) => s.approvalStatus === 'approved' && s.status !== 'retired'
  );
  if (!rows.length) {
    return (
      <p className="text-sm">
        {t('agents:SETTINGS.NO_PLATFORM', { defaultValue: 'No platform items to enable' })}
      </p>
    );
  }
  const enabled = new Set(policy.data.catalogueEnablements ?? []);
  const flip = async (id: string, on: boolean) => {
    setPending(id);
    const next = on ? [...enabled, id] : [...enabled].filter((x) => x !== id);
    try {
      const saved = await savePolicy({ catalogueEnablements: next }, policy.data!.policyVersion);
      queryClient.setQueryData(policyKey, saved);
    } catch (error) {
      if ((error as { code?: string } | null)?.code === 'POLICY_CONFLICT') {
        toast.error(
          t('agents:SETTINGS.CONFLICT', {
            defaultValue: 'The policy changed elsewhere. Showing the latest.',
          })
        );
      } else {
        toast.error(t('agents:POLICY.SAVE_FAILED', { defaultValue: "The policy wasn't saved." }));
      }
      void policy.refetch();
    } finally {
      setPending(null);
    }
  };
  return (
    <ul className="flex flex-col gap-2">
      {rows.map((s) => (
        <li
          key={s.id}
          className="flex items-center justify-between gap-2 rounded border border-[var(--surface-border)] p-3"
        >
          <Switch
            isSelected={enabled.has(s.id)}
            isDisabled={pending !== null}
            onChange={(on) => void flip(s.id, on)}
          >
            {s.displayName}
          </Switch>
          {pending === s.id && (
            <span className="text-xs opacity-70">
              {t('agents:POLICY.SAVING', { defaultValue: 'Saving…' })}
            </span>
          )}
        </li>
      ))}
    </ul>
  );
}

export function AgentsAndToolsPage() {
  const { t } = useI18n(['agents']);
  const initial = new URLSearchParams(window.location.search).get('tab') ?? 'catalogue';
  return (
    <main className="mx-auto flex max-w-6xl flex-col gap-4 p-6">
      <h1 className="text-xl font-semibold">
        {t('agents:SETTINGS.TITLE', { defaultValue: 'Agents and tools' })}
      </h1>
      <Tabs
        aria-label={t('agents:SETTINGS.TITLE', { defaultValue: 'Agents and tools' })}
        defaultSelectedKey={initial}
      >
        <TabList>
          <Tab id="catalogue">
            {t('agents:SETTINGS.TAB_CATALOGUE', { defaultValue: 'Catalogue' })}
          </Tab>
          <Tab id="servers">
            {t('agents:SETTINGS.TAB_SERVERS', { defaultValue: 'Our MCP servers' })}
          </Tab>
          <Tab id="policy">{t('agents:SETTINGS.TAB_POLICY', { defaultValue: 'Policy' })}</Tab>
          <Tab id="approvals">
            {t('agents:SETTINGS.TAB_APPROVALS', { defaultValue: 'Approvals' })}
          </Tab>
        </TabList>
        <TabPanel id="catalogue">
          <CatalogueEnablements />
        </TabPanel>
        <TabPanel id="servers">
          <McpServerGrid
            ownerScope="tenant"
            canManage
            canAdd
            emptyText={t('agents:SETTINGS.NO_SERVERS', {
              defaultValue: 'No tenant MCP servers yet',
            })}
          />
        </TabPanel>
        <TabPanel id="policy">
          <AgentPolicyForm />
        </TabPanel>
        <TabPanel id="approvals">
          <div className="flex flex-col gap-6">
            <section
              aria-label={t('agents:APPROVALS.SERVERS', {
                defaultValue: 'Servers waiting for approval',
              })}
            >
              <h2 className="mb-2 font-medium">
                {t('agents:APPROVALS.SERVERS', { defaultValue: 'Servers waiting for approval' })}
              </h2>
              <ServerApprovals ownerScope="tenant" />
            </section>
            <section
              aria-label={t('agents:APPROVALS.ACTIONS', {
                defaultValue: 'Agent actions waiting for approval',
              })}
            >
              <h2 className="mb-2 font-medium">
                {t('agents:APPROVALS.ACTIONS', {
                  defaultValue: 'Agent actions waiting for approval',
                })}
              </h2>
              <PendingActionsList />
            </section>
          </div>
        </TabPanel>
      </Tabs>
    </main>
  );
}

/** A team's agent tools, in the team page. */
export function TeamAgentToolsSection({
  teamId,
  isTeamAdmin,
}: {
  teamId: string;
  isTeamAdmin: boolean;
}) {
  const { t } = useI18n(['agents']);
  const { can } = usePermission();
  const policy = usePolicy();
  const canManage = isTeamAdmin || can('manage', 'Agent');
  const allowed = policy.data?.teamServersAllowed ?? false;
  return (
    <section aria-labelledby={`team-agent-tools-${teamId}`} className="flex flex-col gap-3">
      <h2 id={`team-agent-tools-${teamId}`} className="text-lg font-medium">
        {t('agents:TEAM.TITLE', { defaultValue: 'Agent tools' })}
      </h2>
      {policy.data && !allowed && (
        <Surface role="note" className="p-3 text-sm">
          {t('agents:TEAM.NOT_ALLOWED', {
            defaultValue: "Your tenant doesn't allow team MCP servers yet.",
          })}
        </Surface>
      )}
      <McpServerGrid
        ownerScope="team"
        teamId={teamId}
        canManage={canManage}
        canAdd={canManage && allowed}
        emptyText={t('agents:TEAM.EMPTY', { defaultValue: 'This team has no agent tools yet.' })}
      />
    </section>
  );
}

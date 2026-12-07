/**
 * McpServerDetailPage.
 *
 * The header shows the status, trust and risk with the row actions; a banner
 * says what a validating, failed or suspended server means; the Tools tab
 * lists the tools with their effect and approval need, and releases a
 * quarantined tool; credentials show only when a secret was set.
 */
import { Link } from '@tanstack/react-router';
import { usePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  Skeleton,
  Surface,
  Tab,
  TabList,
  TabPanel,
  Tabs,
} from '@/shared/components/ui/primitives';
import { ConnectionList } from '../connections/ConnectionList';
import { ServerBadges, ServerRowActions } from './McpServerGrid';
import { ReplaceSecretButton } from './ReplaceSecretDialog';
import { ServerAssignments } from './ServerAssignments';
import { needsFirstSignIn, ServerFirstSignIn } from './ServerFirstSignIn';
import { useMcpServer, useReleaseTool, useTools, type McpServer } from './serversApi';
import { ServerActivity } from './ServerActivity';

function Banner({ server }: { server: McpServer }) {
  const { t } = useI18n(['agents']);
  if (server.status === 'validating') {
    return (
      <Surface role="status" className="p-3">
        {t('agents:DETAIL_SERVER.CHECKING', { defaultValue: 'Checking this server…' })}
      </Surface>
    );
  }
  if (server.status === 'failed-validation') {
    const reasons = (server.validationReport?.reasons as string[] | undefined) ?? [];
    return (
      <Surface role="alert" className="p-3">
        {t('agents:DETAIL_SERVER.FAILED', {
          defaultValue: 'The checks failed: {{reasons}}',
          reasons: reasons.join(', ') || '—',
        })}
      </Surface>
    );
  }
  if (server.status === 'suspended') {
    return (
      <Surface role="status" className="p-3">
        {t('agents:DETAIL_SERVER.SUSPENDED', {
          defaultValue: 'Suspended. Tools are refused until it is reactivated.',
        })}
      </Surface>
    );
  }
  return null;
}

function Credentials({ server }: { server: McpServer }) {
  const { t } = useI18n(['agents']);
  const c = server.credentialProfile;
  if (!c || c.kind === 'none') return null;
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
      {c.kind === 'api-key' && (
        <>
          <dt>{t('agents:DETAIL_SERVER.API_KEY', { defaultValue: 'API key' })}</dt>
          <dd>
            {c.apiKeySetAt
              ? t('agents:DETAIL_SERVER.SET_AT', {
                  defaultValue: 'Set {{date}}',
                  date: new Date(c.apiKeySetAt).toLocaleString(),
                })
              : '—'}
          </dd>
        </>
      )}
      {(c.kind === 'user-delegated' || c.kind === 'm2m') && (
        <>
          <dt>{t('agents:DETAIL_SERVER.CLIENT_ID', { defaultValue: 'Client id' })}</dt>
          <dd>{c.clientId ?? '—'}</dd>
          <dt>{t('agents:DETAIL_SERVER.DISCOVERY', { defaultValue: 'Discovery URL' })}</dt>
          <dd className="break-all">{c.discoveryUrl ?? c.issuer ?? '—'}</dd>
          <dt>{t('agents:DETAIL_SERVER.CLIENT_SECRET', { defaultValue: 'Client secret' })}</dt>
          <dd>
            {c.clientSecretSetAt
              ? t('agents:DETAIL_SERVER.SET_AT', {
                  defaultValue: 'Set {{date}}',
                  date: new Date(c.clientSecretSetAt).toLocaleString(),
                })
              : '—'}
          </dd>
        </>
      )}
      {c.kind === 'user-delegated' && c.callbackUrl && (
        <>
          <dt>{t('agents:DETAIL_SERVER.CALLBACK', { defaultValue: 'Redirect URL' })}</dt>
          <dd className="break-all">{c.callbackUrl}</dd>
        </>
      )}
    </dl>
  );
}

function ToolsTab({ serverId, canManage }: { serverId: string; canManage: boolean }) {
  const { t } = useI18n(['agents']);
  const tools = useTools(serverId);
  const release = useReleaseTool();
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
      <p className="text-sm">
        {t('agents:DETAIL_SERVER.NO_TOOLS', { defaultValue: 'This server has no tools.' })}
      </p>
    );
  return (
    <table className="w-full text-sm">
      <thead>
        <tr className="text-left">
          <th scope="col">{t('agents:DETAIL_SERVER.TOOL', { defaultValue: 'Tool' })}</th>
          <th scope="col">{t('agents:DETAIL_SERVER.EFFECT', { defaultValue: 'Effect' })}</th>
          <th scope="col">
            {t('agents:DETAIL_SERVER.APPROVAL_NEED', { defaultValue: 'Approval' })}
          </th>
          <th scope="col">{t('agents:DETAIL_SERVER.TOOL_STATUS', { defaultValue: 'Status' })}</th>
        </tr>
      </thead>
      <tbody>
        {tools.data.map((tool) => (
          <tr key={tool.id} className="border-t border-[var(--surface-border)]">
            <td className="py-2">
              {tool.name}
              {tool.description && <div className="text-xs opacity-70">{tool.description}</div>}
            </td>
            <td>
              <Badge variant={tool.effectClass === 'read' ? 'default' : 'warning'}>
                {tool.effectClass}
              </Badge>
            </td>
            <td>{tool.approvalNeed}</td>
            <td>
              {tool.status === 'quarantined' ? (
                <span className="flex items-center gap-2">
                  <Badge variant="danger">
                    {t('agents:DETAIL_SERVER.QUARANTINED', {
                      defaultValue: 'Schema changed, review',
                    })}
                  </Badge>
                  {canManage && (
                    <Button
                      size="sm"
                      isDisabled={release.isPending}
                      onPress={() => release.mutate(tool.id)}
                    >
                      {t('agents:DETAIL_SERVER.RELEASE', { defaultValue: 'Release' })}
                    </Button>
                  )}
                </span>
              ) : (
                tool.status
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function McpServerDetailPage({ serverId }: { serverId: string }) {
  const { t } = useI18n(['agents']);
  const { can } = usePermission();
  const server = useMcpServer(serverId);
  if (server.isLoading) {
    return (
      <main className="flex flex-col gap-3 p-6" aria-busy="true">
        <Skeleton variant="text" />
        <Skeleton variant="rectangular" />
      </main>
    );
  }
  const status = (server.error as { status?: number } | null)?.status;
  if (status === 404 || status === 403) {
    return (
      <main className="flex flex-col gap-3 p-6">
        <p>
          {t('agents:DETAIL_SERVER.NOT_FOUND', { defaultValue: "This server isn't available" })}
        </p>
        <Link to="/settings/agents" className="underline">
          {t('agents:DETAIL_SERVER.BACK', { defaultValue: 'Back to agents and tools' })}
        </Link>
      </main>
    );
  }
  if (server.isError || !server.data) {
    return (
      <main className="p-6">
        <Button onPress={() => void server.refetch()}>
          {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
        </Button>
      </main>
    );
  }
  const s = server.data;
  const canManage =
    s.ownerScope === 'platform'
      ? can('manage', 'PlatformAgent')
      : can('manage', 'Agent') || can('manage', 'PlatformAgent');
  return (
    <main className="mx-auto flex max-w-5xl flex-col gap-4 p-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="text-xl font-semibold">{s.displayName}</h1>
          <span className="text-xs opacity-70 break-all">{s.endpoint}</span>
          <ServerBadges server={s} />
        </div>
        <ServerRowActions server={s} canManage={canManage} />
      </header>
      {needsFirstSignIn(s) ? (
        <ServerFirstSignIn server={s} canEdit={canManage} />
      ) : (
        <Banner server={s} />
      )}
      <div className="flex flex-wrap items-start gap-3">
        <Credentials server={s} />
        {canManage && <ReplaceSecretButton server={s} />}
      </div>
      <Tabs aria-label={s.displayName}>
        <TabList>
          <Tab id="tools">{t('agents:DETAIL_SERVER.TAB_TOOLS', { defaultValue: 'Tools' })}</Tab>
          <Tab id="assignments">
            {t('agents:DETAIL_SERVER.TAB_ASSIGNMENTS', { defaultValue: 'Assistants' })}
          </Tab>
          {/* Whoever may manage the server; the API answers 404 to anyone else. */}
          {(canManage || s.ownerScope === 'user' || s.ownerScope === 'team') && (
            <Tab id="activity">
              {t('agents:DETAIL_SERVER.TAB_ACTIVITY', { defaultValue: 'Activity' })}
            </Tab>
          )}
          {s.credentialProfile?.kind === 'user-delegated' && (
            <Tab id="connections">
              {t('agents:DETAIL_SERVER.TAB_CONNECTIONS', { defaultValue: 'My connection' })}
            </Tab>
          )}
        </TabList>
        <TabPanel id="tools">
          <ToolsTab serverId={s.id} canManage={canManage} />
        </TabPanel>
        <TabPanel id="assignments">
          <ServerAssignments server={s} canManage={canManage} />
        </TabPanel>
        {(canManage || s.ownerScope === 'user' || s.ownerScope === 'team') && (
          <TabPanel id="activity">
            <ServerActivity serverId={s.id} />
          </TabPanel>
        )}
        {s.credentialProfile?.kind === 'user-delegated' && (
          <TabPanel id="connections">
            <ConnectionList />
          </TabPanel>
        )}
      </Tabs>
    </main>
  );
}

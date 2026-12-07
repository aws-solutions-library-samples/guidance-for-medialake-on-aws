/**
 * McpServerGrid: servers of one owner scope with
 * their status, trust and risk, a link to the detail page, and row actions for whoever may
 * take them. The API checks every action; a refused one shows a toast
 * with its reason and the list refetches.
 */
import { useState } from 'react';
import { Link } from '@tanstack/react-router';
import { useItemAssignments } from '../components/useItemAssignments';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  Dialog,
  Input,
  Menu,
  MenuItem,
  Skeleton,
  toast,
} from '@/shared/components/ui/primitives';
import { McpServerWizard } from './McpServerWizard';
import {
  useMcpServers,
  useServerCommand,
  type McpServer,
  type OwnerScope,
  type ServerCommand,
} from './serversApi';

export function ServerBadges({ server }: { server: McpServer }) {
  const { t } = useI18n(['agents']);
  const status: Record<
    McpServer['status'],
    { label: string; variant: 'default' | 'success' | 'warning' | 'danger' }
  > = {
    validating: {
      label: t('agents:SERVERS.STATUS_VALIDATING', { defaultValue: 'Checking' }),
      variant: 'default',
    },
    available: {
      label: t('agents:SERVERS.STATUS_AVAILABLE', { defaultValue: 'Available' }),
      variant: 'success',
    },
    suspended: {
      label: t('agents:SERVERS.STATUS_SUSPENDED', { defaultValue: 'Suspended' }),
      variant: 'warning',
    },
    retired: {
      label: t('agents:SERVERS.STATUS_RETIRED', { defaultValue: 'Retired' }),
      variant: 'default',
    },
    'failed-validation': {
      label: t('agents:SERVERS.STATUS_FAILED', { defaultValue: 'Checks failed' }),
      variant: 'danger',
    },
  };
  const approval: Record<McpServer['approvalStatus'], string> = {
    pending: t('agents:SERVERS.APPROVAL_PENDING', { defaultValue: 'Pending approval' }),
    approved: t('agents:SERVERS.APPROVAL_APPROVED', { defaultValue: 'Approved' }),
    rejected: t('agents:SERVERS.APPROVAL_REJECTED', { defaultValue: 'Rejected' }),
  };
  const s = status[server.status] ?? { label: server.status, variant: 'default' as const };
  return (
    <span className="flex flex-wrap gap-1">
      <Badge variant={s.variant}>{s.label}</Badge>
      <Badge
        variant={
          server.approvalStatus === 'approved'
            ? 'success'
            : server.approvalStatus === 'rejected'
              ? 'danger'
              : 'warning'
        }
      >
        {approval[server.approvalStatus]}
      </Badge>
      {server.riskTier && (
        <Badge
          variant={
            server.riskTier === 'high'
              ? 'danger'
              : server.riskTier === 'medium'
                ? 'warning'
                : 'default'
          }
        >
          {t('agents:SERVERS.RISK', { defaultValue: 'Risk: {{tier}}', tier: server.riskTier })}
        </Badge>
      )}
    </span>
  );
}

function errorMessage(error: unknown, fallback: string): string {
  const e = error as { message?: unknown } | null;
  return typeof e?.message === 'string' && e.message ? e.message : fallback;
}

export function ServerRowActions({ server, canManage }: { server: McpServer; canManage: boolean }) {
  const { t } = useI18n(['agents']);
  const command = useServerCommand(server.id);
  const [prompt, setPrompt] = useState<null | 'suspend' | 'reject' | 'retire'>(null);
  const [reason, setReason] = useState('');
  const removed = useItemAssignments('server', server.id, prompt === 'retire');

  const run = (cmd: ServerCommand) =>
    command.mutate(cmd, {
      onError: (error) =>
        toast.error(
          errorMessage(
            error,
            t('agents:SERVERS.ACTION_FAILED', { defaultValue: "That didn't work." })
          )
        ),
      onSuccess: () => setPrompt(null),
    });

  if (!canManage || server.status === 'retired') return null;
  const items: { id: string; label: string; onAction: () => void }[] = [];
  if (server.approvalStatus === 'pending') {
    items.push({
      id: 'approve',
      label: t('agents:SERVERS.APPROVE', { defaultValue: 'Approve' }),
      onAction: () => run({ command: 'approve', decision: 'approve' }),
    });
    items.push({
      id: 'reject',
      label: t('agents:SERVERS.REJECT', { defaultValue: 'Reject' }),
      onAction: () => setPrompt('reject'),
    });
  }
  if (server.status === 'available') {
    items.push({
      id: 'suspend',
      label: t('agents:SERVERS.SUSPEND', { defaultValue: 'Suspend' }),
      onAction: () => setPrompt('suspend'),
    });
  }
  if (server.status === 'suspended') {
    items.push({
      id: 'resume',
      label: t('agents:SERVERS.RESUME', { defaultValue: 'Reactivate' }),
      onAction: () => run({ command: 'resume' }),
    });
  }
  if (server.status === 'available' || server.status === 'failed-validation') {
    items.push({
      id: 'sync',
      label: t('agents:SERVERS.SYNC', { defaultValue: 'Re-sync' }),
      onAction: () => run({ command: 'sync' }),
    });
  }
  items.push({
    id: 'retire',
    label: t('agents:SERVERS.RETIRE', { defaultValue: 'Retire' }),
    onAction: () => setPrompt('retire'),
  });

  return (
    <>
      <Menu
        aria-label={t('agents:SERVERS.ACTIONS', {
          defaultValue: 'Actions for {{name}}',
          name: server.displayName,
        })}
        placement="bottom end"
        onAction={(id) => items.find((item) => item.id === String(id))?.onAction()}
        menuChildren={
          <>
            {items.map((item) => (
              <MenuItem
                key={item.id}
                id={item.id}
                variant={item.id === 'retire' ? 'danger' : 'default'}
              >
                {item.label}
              </MenuItem>
            ))}
          </>
        }
      >
        <Button size="sm" variant="ghost" isDisabled={command.isPending}>
          {command.isPending
            ? t('agents:SERVERS.WORKING', { defaultValue: 'Working…' })
            : t('agents:SERVERS.MORE', { defaultValue: 'Actions' })}
        </Button>
      </Menu>
      <Dialog
        isOpen={prompt !== null}
        onClose={() => setPrompt(null)}
        aria-label={t('agents:SERVERS.CONFIRM', { defaultValue: 'Confirm' })}
      >
        <div className="flex flex-col gap-3">
          <h2 className="font-medium">
            {prompt === 'retire'
              ? t('agents:SERVERS.RETIRE_TITLE', {
                  defaultValue: 'Retire {{name}}? Its tools stop at once.',
                  name: server.displayName,
                })
              : prompt === 'suspend'
                ? t('agents:SERVERS.SUSPEND_TITLE', {
                    defaultValue: 'Suspend {{name}}?',
                    name: server.displayName,
                  })
                : t('agents:SERVERS.REJECT_TITLE', {
                    defaultValue: 'Reject {{name}}?',
                    name: server.displayName,
                  })}
          </h2>
          {prompt === 'retire' && (removed.data?.length ?? 0) > 0 && (
            <p className="text-sm text-warning">
              {t('agents:SERVERS.RETIRE_REMOVES_ASSIGNMENTS', {
                defaultValue: 'This also removes it from {{count}} assistants.',
                count: removed.data?.length ?? 0,
              })}
            </p>
          )}
          {prompt !== 'retire' && (
            <Input
              label={t('agents:SERVERS.REASON', { defaultValue: 'Reason' })}
              value={reason}
              onChange={setReason}
            />
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onPress={() => setPrompt(null)}>
              {t('agents:SERVERS.CANCEL', { defaultValue: 'Cancel' })}
            </Button>
            <Button
              variant="danger"
              isDisabled={prompt === 'suspend' && !reason.trim()}
              onPress={() =>
                run(
                  prompt === 'retire'
                    ? { command: 'retire' }
                    : prompt === 'suspend'
                      ? { command: 'suspend', reason: reason.trim() }
                      : {
                          command: 'approve',
                          decision: 'reject',
                          reason: reason.trim() || undefined,
                        }
                )
              }
            >
              {t('agents:SERVERS.CONFIRM', { defaultValue: 'Confirm' })}
            </Button>
          </div>
        </div>
      </Dialog>
    </>
  );
}

export function McpServerGrid({
  ownerScope,
  teamId,
  canManage,
  canAdd,
  emptyText,
}: {
  ownerScope: OwnerScope;
  teamId?: string;
  canManage: boolean;
  canAdd: boolean;
  emptyText?: string;
}) {
  const { t } = useI18n(['agents']);
  const servers = useMcpServers({ ownerScope, teamId });
  const [adding, setAdding] = useState(false);

  return (
    <div className="flex flex-col gap-3">
      {canAdd && (
        <div>
          <Button size="sm" variant="primary" onPress={() => setAdding(true)}>
            {t('agents:SERVERS.ADD', { defaultValue: 'Add MCP server' })}
          </Button>
        </div>
      )}
      {servers.isLoading && (
        <div aria-busy="true" className="flex flex-col gap-2">
          <Skeleton variant="rectangular" />
          <Skeleton variant="rectangular" />
        </div>
      )}
      {servers.isError && (
        <div className="flex items-center gap-2">
          <p role="alert">
            {t('agents:SERVERS.LOAD_FAILED', { defaultValue: "Servers couldn't be loaded" })}
          </p>
          <Button size="sm" onPress={() => void servers.refetch()}>
            {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
          </Button>
        </div>
      )}
      {servers.data && servers.data.length === 0 && (
        <p className="text-sm">
          {emptyText ?? t('agents:SERVERS.EMPTY', { defaultValue: 'No MCP servers yet' })}
        </p>
      )}
      {servers.data && servers.data.length > 0 && (
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left">
              <th scope="col">{t('agents:SERVERS.COL_NAME', { defaultValue: 'Server' })}</th>
              <th scope="col">{t('agents:SERVERS.COL_STATUS', { defaultValue: 'Status' })}</th>
              <th scope="col">
                <span className="sr-only">
                  {t('agents:SERVERS.MORE', { defaultValue: 'Actions' })}
                </span>
              </th>
            </tr>
          </thead>
          <tbody>
            {servers.data.map((server) => (
              <tr key={server.id} className="border-t border-[var(--surface-border)]">
                <td className="py-2">
                  <Link
                    to="/mcp-servers/$serverId"
                    params={{ serverId: server.id }}
                    className="underline"
                  >
                    {server.displayName}
                  </Link>
                  <div className="text-xs opacity-70">{server.endpoint}</div>
                </td>
                <td className="py-2">
                  <ServerBadges server={server} />
                </td>
                <td className="py-2 text-right">
                  <ServerRowActions server={server} canManage={canManage} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {adding && (
        <McpServerWizard ownerScope={ownerScope} teamId={teamId} onClose={() => setAdding(false)} />
      )}
    </div>
  );
}

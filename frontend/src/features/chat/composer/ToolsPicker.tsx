/**
 * ToolsButton and ToolsPicker.
 *
 * Servers are grouped Platform, Tenant, Team and Personal. A server row is a
 * Checkbox that can be mixed (`aria-checked="mixed"`); a tool row is a Switch
 * labelled "<tool name>, <effect>". A flip saves at once with If-Match; a
 * conflict shows the latest selection and keeps the lost change, with "Apply my
 * change again". A change that would leave more than 128 tools on is refused
 * before it is sent, naming the servers to turn off.
 */
import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  Checkbox,
  Input,
  Popover,
  Skeleton,
  Switch,
} from '@/shared/components/ui/primitives';
import { startConnection } from '@/features/agents/connections/connectionsApi';
import { SignInPanel } from '@/features/agents/connections/SignInPanel';
import { useSignInFlow } from '@/features/agents/connections/useSignInFlow';
import {
  applyFlip,
  enabledToolCount,
  groupServers,
  MAX_EFFECTIVE_TOOLS,
  nextSelection,
  overLimit,
  serverSwitchState,
  type ChatServer,
  type ToolSelection,
} from './toolSelection';
import { useIsLocalOnly } from '../store';
import { useChatServers, useSaveToolSelection, useToolSelection } from './useToolSelection';

type Flip = { kind: 'server'; on: boolean } | { kind: 'tool'; toolId: string; on: boolean };

function errorOf(error: unknown): { code?: string; details?: Record<string, unknown> } {
  const e = error as { code?: unknown; details?: unknown } | null;
  return {
    code: typeof e?.code === 'string' ? e.code : undefined,
    details:
      e?.details && typeof e.details === 'object'
        ? (e.details as Record<string, unknown>)
        : undefined,
  };
}

export function ToolsButton({ sessionId }: { sessionId: string | null }) {
  const { t } = useI18n(['chat']);
  const servers = useChatServers(sessionId);
  const local = useIsLocalOnly(sessionId);
  // A conversation that exists in this page only has no tools to list yet (the server has no
  // row for it). Nothing shows, as with no conversation; it shows after the first send.
  if (!sessionId || local) return null;
  const count = servers.data ? enabledToolCount(servers.data) : null;
  return (
    <Popover
      trigger={
        <Button
          variant="ghost"
          size="sm"
          aria-label={t('chat:TOOLS_PICKER.BUTTON_LABEL', {
            defaultValue: 'Tools: {{count}} on',
            count: count ?? 0,
          })}
        >
          {t('chat:TOOLS_PICKER.BUTTON', { defaultValue: 'Tools' })}
          {count !== null && <span className="ml-1 opacity-70">{count}</span>}
        </Button>
      }
      placement="top start"
    >
      {() => <ToolsPicker sessionId={sessionId} />}
    </Popover>
  );
}

export function ToolsPicker({ sessionId }: { sessionId: string }) {
  const { t } = useI18n(['chat']);
  const servers = useChatServers(sessionId);
  const selection = useToolSelection(sessionId);
  const save = useSaveToolSelection(sessionId);
  const [query, setQuery] = useState('');
  const [pending, setPending] = useState<string | null>(null);
  const [rowError, setRowError] = useState<{ id: string; message: string } | null>(null);
  const [conflict, setConflict] = useState<{ serverId: string; flip: Flip } | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [signIn, setSignIn] = useState<ChatServer | null>(null);
  const flow = useSignInFlow();
  // Page-only conversation: nothing to show and nothing to ask the server (`refetch()` would
  // run even on a held-back query). ToolsButton does not open this for one; this is the backstop.
  const local = useIsLocalOnly(sessionId);

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const list = (servers.data ?? [])
      .map((s) => ({
        ...s,
        tools: q
          ? s.tools.filter(
              (tool) =>
                tool.displayName.toLowerCase().includes(q) ||
                s.displayName.toLowerCase().includes(q)
            )
          : s.tools,
      }))
      .filter((s) => s.tools.length > 0 || !q);
    return groupServers(list);
  }, [servers.data, query]);

  if (local) return null;
  if (servers.isLoading || selection.isLoading) {
    return (
      <div className="flex w-80 flex-col gap-2 p-3" aria-busy="true">
        <Skeleton variant="text" />
        <Skeleton variant="text" />
        <Skeleton variant="text" />
      </div>
    );
  }
  if (servers.isError || selection.isError || !servers.data || !selection.data) {
    return (
      <div className="flex w-80 flex-col gap-2 p-3">
        <p role="alert">
          {t('chat:TOOLS_PICKER.LOAD_FAILED', { defaultValue: "Tools couldn't be loaded" })}
        </p>
        <Button
          size="sm"
          onPress={() => void Promise.all([servers.refetch(), selection.refetch()])}
        >
          {t('chat:TOOLS_PICKER.RETRY', { defaultValue: 'Retry' })}
        </Button>
      </div>
    );
  }
  if (servers.data.length === 0) {
    return (
      <p className="w-80 p-3 text-sm">
        {t('chat:TOOLS_PICKER.EMPTY', { defaultValue: 'No tools are available for this agent.' })}
      </p>
    );
  }

  const effectLabel = (effect: string) =>
    t(`chat:TOOLS_PICKER.EFFECT.${effect.toUpperCase().replace(/-/g, '_')}`, {
      defaultValue: effect,
    });

  const flipTo = async (server: ChatServer, flip: Flip, base: ToolSelection = selection.data!) => {
    setRefusal(null);
    setRowError(null);
    setConflict(null);
    const after = applyFlip(servers.data!, server.serverId, flip);
    const over = overLimit(after);
    if (over && (flip.on ?? false)) {
      setRefusal(
        t('chat:TOOLS_PICKER.TOO_MANY', {
          defaultValue:
            'At most {{max}} tools can be on in one chat ({{count}} would be). Turn off some of: {{servers}}.',
          max: MAX_EFFECTIVE_TOOLS,
          count: over.count,
          servers: over.servers.join(', '),
        })
      );
      return;
    }
    const rowId = flip.kind === 'server' ? server.serverId : flip.toolId;
    setPending(rowId);
    try {
      await save(nextSelection(base, server, flip), after);
      setNotice(
        t('chat:TOOLS_PICKER.APPLIES_NEXT', {
          defaultValue: 'Changes apply from your next message.',
        })
      );
      if (flip.on && server.availability?.status === 'needs-sign-in') {
        setSignIn(server);
        void flow.begin(() => startConnection(server.serverId));
      }
    } catch (error) {
      const { code, details } = errorOf(error);
      if (code === 'LIMIT_EXCEEDED' && details) {
        setRefusal(
          t('chat:TOOLS_PICKER.TOO_MANY', {
            defaultValue:
              'At most {{max}} tools can be on in one chat ({{count}} would be). Turn off some of: {{servers}}.',
            max: Number(details.max ?? MAX_EFFECTIVE_TOOLS),
            count: Number(details.count ?? 0),
            servers: Array.isArray(details.servers) ? details.servers.join(', ') : '',
          })
        );
      } else if (code === 'SELECTION_CONFLICT') {
        await selection.refetch();
        await servers.refetch();
        if (details?.current) setConflict({ serverId: server.serverId, flip });
      } else {
        setRowError({
          id: rowId,
          message: t('chat:TOOLS_PICKER.SAVE_FAILED', { defaultValue: "The change wasn't saved." }),
        });
      }
    } finally {
      setPending(null);
    }
  };

  const groupTitle = (label: { scope: string; teamName?: string | null }) => {
    if (label.scope === 'team') {
      return label.teamName
        ? t('chat:TOOLS_PICKER.GROUP_TEAM_NAMED', {
            defaultValue: 'TEAM · {{name}}',
            name: label.teamName,
          })
        : t('chat:TOOLS_PICKER.GROUP_TEAM', { defaultValue: 'Team' });
    }
    const names: Record<string, string> = {
      platform: t('chat:TOOLS_PICKER.GROUP_PLATFORM', { defaultValue: 'Platform' }),
      tenant: t('chat:TOOLS_PICKER.GROUP_TENANT', { defaultValue: 'Tenant' }),
      user: t('chat:TOOLS_PICKER.GROUP_PERSONAL', { defaultValue: 'Personal' }),
    };
    return names[label.scope] ?? label.scope;
  };

  const noMatches =
    query.trim() !== '' && groups.every((g) => g.servers.every((s) => s.tools.length === 0));

  return (
    <div className="flex max-h-[28rem] w-96 flex-col gap-2 overflow-y-auto p-3">
      <Input
        aria-label={t('chat:TOOLS_PICKER.SEARCH', { defaultValue: 'Search tools' })}
        placeholder={t('chat:TOOLS_PICKER.SEARCH', { defaultValue: 'Search tools' })}
        value={query}
        onChange={setQuery}
      />
      {conflict && (
        <div role="alert" className="flex flex-col gap-1 text-xs">
          <span>
            {t('chat:TOOLS_PICKER.CONFLICT', {
              defaultValue: 'Tool settings changed elsewhere. Showing the latest.',
            })}
          </span>
          <Button
            size="sm"
            variant="ghost"
            onPress={() => {
              const server = servers.data!.find((s) => s.serverId === conflict.serverId);
              if (server) void flipTo(server, conflict.flip);
            }}
          >
            {t('chat:TOOLS_PICKER.APPLY_AGAIN', { defaultValue: 'Apply my change again' })}
          </Button>
        </div>
      )}
      {refusal && (
        <p role="alert" className="text-xs">
          {refusal}
        </p>
      )}
      {noMatches && (
        <div className="flex items-center gap-2 text-sm">
          <span>{t('chat:TOOLS_PICKER.NO_MATCH', { defaultValue: 'No tools match' })}</span>
          <Button size="sm" variant="ghost" onPress={() => setQuery('')}>
            {t('chat:TOOLS_PICKER.CLEAR_SEARCH', { defaultValue: 'Clear search' })}
          </Button>
        </div>
      )}
      {groups.map((group) => (
        <section
          key={group.key}
          aria-label={groupTitle(group.label)}
          className="flex flex-col gap-1"
        >
          <h3 className="text-xs font-semibold uppercase opacity-70">{groupTitle(group.label)}</h3>
          {group.servers.map((server) => {
            const status = server.availability?.status ?? 'available';
            const blocked = status === 'suspended' || status === 'unhealthy';
            const reasonId = `srv-reason-${server.serverId}`;
            const full = servers.data!.find((s) => s.serverId === server.serverId) ?? server;
            const state = serverSwitchState(full.tools);
            return (
              <div
                key={server.serverId}
                className="flex flex-col gap-1 rounded border border-[var(--surface-border)] p-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <Checkbox
                    isSelected={state === 'on'}
                    isIndeterminate={state === 'mixed'}
                    isDisabled={blocked || pending !== null}
                    aria-describedby={blocked ? reasonId : undefined}
                    onChange={(on) => void flipTo(full, { kind: 'server', on })}
                  >
                    {server.displayName}
                  </Checkbox>
                  {pending === server.serverId && (
                    <span className="text-xs opacity-70">
                      {t('chat:TOOLS_PICKER.SAVING', { defaultValue: 'Saving…' })}
                    </span>
                  )}
                  {status === 'needs-sign-in' && (
                    <Badge variant="warning">
                      {t('chat:TOOLS_PICKER.NEEDS_SIGN_IN', { defaultValue: 'Needs sign-in' })}
                    </Badge>
                  )}
                  {blocked && (
                    <Badge variant="danger">
                      {status === 'suspended'
                        ? t('chat:TOOLS_PICKER.SUSPENDED', { defaultValue: 'Suspended' })
                        : t('chat:TOOLS_PICKER.UNAVAILABLE', { defaultValue: 'Unavailable' })}
                    </Badge>
                  )}
                </div>
                {blocked && server.availability?.reason && (
                  <p id={reasonId} className="text-xs opacity-70">
                    {server.availability.reason}
                  </p>
                )}
                {rowError?.id === server.serverId && (
                  <p role="alert" className="text-xs">
                    {rowError.message}
                  </p>
                )}
                {server.tools.map((tool) => (
                  <div key={tool.toolId} className="flex items-center justify-between gap-2 pl-6">
                    <Switch
                      isSelected={tool.enabled}
                      isDisabled={blocked || pending !== null}
                      aria-label={`${tool.displayName}, ${effectLabel(tool.effectClass)}`}
                      onChange={(on) =>
                        void flipTo(full, { kind: 'tool', toolId: tool.toolId, on })
                      }
                    >
                      <span className="text-sm">{tool.displayName}</span>
                    </Switch>
                    <Badge variant={tool.effectClass === 'read' ? 'default' : 'warning'}>
                      {effectLabel(tool.effectClass)}
                    </Badge>
                    {rowError?.id === tool.toolId && (
                      <span role="alert" className="text-xs">
                        {rowError.message}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            );
          })}
        </section>
      ))}
      {signIn && (
        <SignInPanel
          state={flow.state}
          provider={signIn.displayName}
          onRetry={() => void flow.begin(() => startConnection(signIn.serverId))}
          onCancel={() => {
            flow.cancel();
            setSignIn(null);
          }}
        />
      )}
      {notice && (
        <p role="status" className="text-xs opacity-70">
          {notice}
        </p>
      )}
    </div>
  );
}

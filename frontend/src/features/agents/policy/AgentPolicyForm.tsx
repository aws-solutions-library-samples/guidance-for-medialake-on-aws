/**
 * AgentPolicyForm.
 *
 * Loads the tenant policy, edits a draft, and saves it with If-Match on the
 * policyVersion. A conflict keeps the edits with "Reload latest"; a field
 * error names its fieldset. UI action modes come from GET /agents/ui-actions;
 * if that list fails, the loaded modes are saved unchanged.
 */
import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import {
  Button,
  Checkbox,
  Input,
  Select,
  SelectItem,
  Skeleton,
  Switch,
  toast,
} from '@/shared/components/ui/primitives';
import { listAllAgents, listTools } from '../api/agentsApi';
import { PLUGIN_PERMISSIONS, PLUGIN_TOOL_IDS } from './pluginTools';

export interface TenantPolicy {
  policyVersion: number;
  userServersAllowed: boolean;
  teamServersAllowed: boolean;
  userSkillsAllowed?: boolean;
  teamSkillsAllowed?: boolean;
  approvalRequiredActions: string[];
  allowedModelProfileIds: string[] | null;
  catalogueEnablements?: string[];
  uiActionModes?: Record<string, string>;
  memoryEnabled: boolean;
  pauseOnUnattended?: boolean;
  externalClients?: {
    enabled: boolean;
    allowedToolIds: string[];
    allowedAgentIds: string[];
    permissionCap?: string[];
  };
  [k: string]: unknown;
}

export const policyKey = ['agents', 'policy'] as const;

export function usePolicy() {
  return useQuery({
    queryKey: policyKey,
    queryFn: async () => (await api.get<{ data: TenantPolicy }>('agents/policy')).data,
  });
}

/** PUT with If-Match; the answer is the saved policy (its new version). */
export async function savePolicy(
  changes: Partial<TenantPolicy>,
  version: number
): Promise<TenantPolicy> {
  return (
    await api.put<{ data: TenantPolicy }>('agents/policy', changes, {
      headers: { 'If-Match': String(version) },
    })
  ).data;
}

export const EFFECT_CLASSES = [
  'write',
  'destructive',
  'external-publish',
  'permission-change',
  'protected-export',
  'external-message',
  'oauth-scope',
  'high-cost-run',
] as const;

const SWITCHES = [
  'userServersAllowed',
  'teamServersAllowed',
  'userSkillsAllowed',
  'teamSkillsAllowed',
  'memoryEnabled',
  'pauseOnUnattended',
] as const;

type ExternalClients = NonNullable<TenantPolicy['externalClients']>;

/** External MCP clients: the switch, the Media Lake
 * tools and assistants they may use, and an optional permission cap. */
function ExternalClientsFieldset({
  value,
  onChange,
  error,
}: {
  value: ExternalClients;
  onChange: (v: ExternalClients) => void;
  error: string | null;
}) {
  const { t } = useI18n(['agents']);
  const tools = useQuery({
    queryKey: ['agents', 'tools', 'catalogue'],
    queryFn: listTools,
    staleTime: 300_000,
  });
  const agents = useQuery({
    queryKey: ['agents', 'all'],
    queryFn: listAllAgents,
    staleTime: 60_000,
  });
  const mlTools = (tools.data ?? []).filter(
    (x) => x.serverId === 'medialake-api' && x.status === 'active'
  );
  const usableAgents = (agents.data ?? []).filter(
    (a) => a.status === 'active' && !!a.defaultVersion
  );
  const toggle = (list: string[], id: string, on: boolean) =>
    on ? [...list, id] : list.filter((x) => x !== id);
  const [cap, setCap] = useState((value.permissionCap ?? []).join(' '));
  return (
    <fieldset className="flex flex-col gap-2" aria-invalid={error ? true : undefined}>
      <legend className="font-medium">
        {t('agents:POLICY.EXTERNAL', { defaultValue: 'External MCP clients' })}
      </legend>
      <Switch
        isSelected={value.enabled}
        onChange={(on) => {
          // The first time it is turned on, tick the tools the Claude plugin uses (those
          // that exist here) and set the cap to the permissions they need, so the plugin
          // works with one switch. An earlier choice is kept.
          const first = on && value.allowedToolIds.length === 0;
          const firstCap = first && !(value.permissionCap ?? []).length;
          if (firstCap) setCap(PLUGIN_PERMISSIONS.join(' '));
          onChange({
            ...value,
            enabled: on,
            // Before the tool list has loaded, the plugin's tools by id (all seeded).
            allowedToolIds: first
              ? mlTools.length
                ? mlTools.map((x) => x.id).filter((id) => PLUGIN_TOOL_IDS.includes(id))
                : [...PLUGIN_TOOL_IDS]
              : value.allowedToolIds,
            ...(firstCap ? { permissionCap: [...PLUGIN_PERMISSIONS] } : {}),
          });
        }}
      >
        {t('agents:POLICY.EXTERNAL_ON', {
          defaultValue: 'Claude, Kiro and other MCP clients may connect',
        })}
      </Switch>
      {value.enabled && (
        <>
          <p className="text-sm font-medium">
            {t('agents:POLICY.EXTERNAL_TOOLS', { defaultValue: 'Media Lake tools they may use' })}
          </p>
          <div className="grid grid-cols-2 gap-1">
            {mlTools.map((tool) => (
              <Checkbox
                key={tool.id}
                isSelected={value.allowedToolIds.includes(tool.id)}
                onChange={(on) =>
                  onChange({ ...value, allowedToolIds: toggle(value.allowedToolIds, tool.id, on) })
                }
              >
                {tool.name}
              </Checkbox>
            ))}
          </div>
          <p className="text-sm font-medium">
            {t('agents:POLICY.EXTERNAL_AGENTS', { defaultValue: 'Assistants they may start' })}
          </p>
          <div className="grid grid-cols-2 gap-1">
            {usableAgents.map((agent) => (
              <Checkbox
                key={agent.id}
                isSelected={value.allowedAgentIds.includes(agent.id)}
                onChange={(on) =>
                  onChange({
                    ...value,
                    allowedAgentIds: toggle(value.allowedAgentIds, agent.id, on),
                  })
                }
              >
                {agent.displayName}
              </Checkbox>
            ))}
          </div>
          <Input
            label={t('agents:POLICY.EXTERNAL_CAP', {
              defaultValue: 'Permission cap (space separated; empty for the default)',
            })}
            value={cap}
            onChange={(v) => {
              setCap(v);
              const list = v.split(/[\s,]+/).filter(Boolean);
              const next: ExternalClients = { ...value };
              if (list.length) next.permissionCap = list;
              else delete next.permissionCap;
              onChange(next);
            }}
          />
          <p className="text-xs opacity-70">
            {t('agents:POLICY.EXTERNAL_CAP_NOTE', {
              defaultValue:
                'With no cap, external runs may only start assistants. A cap such as search:read assets:read lets them search.',
            })}
          </p>
        </>
      )}
      {error && (
        <p role="alert" className="text-xs">
          {error}
        </p>
      )}
    </fieldset>
  );
}

export function AgentPolicyForm() {
  const { t } = useI18n(['agents']);
  const queryClient = useQueryClient();
  const policy = usePolicy();
  const uiActions = useQuery({
    queryKey: ['agents', 'ui-actions'],
    queryFn: async () =>
      (
        await api.get<{ data: { items: { actionKey: string; defaultMode: string }[] } }>(
          'agents/ui-actions'
        )
      ).data.items,
    staleTime: 300_000,
  });
  const [draft, setDraft] = useState<TenantPolicy | null>(null);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [fieldError, setFieldError] = useState<{ field: string; message: string } | null>(null);

  useEffect(() => {
    if (policy.data && draft === null) setDraft(policy.data);
  }, [policy.data, draft]);

  const changed = useMemo(() => {
    if (!draft || !policy.data) return {};
    const out: Partial<TenantPolicy> = {};
    for (const k of [...SWITCHES, 'approvalRequiredActions', 'uiActionModes'] as const) {
      if (JSON.stringify(draft[k]) !== JSON.stringify(policy.data[k]))
        (out as Record<string, unknown>)[k] = draft[k];
    }
    const ext = draft.externalClients;
    if (ext && JSON.stringify(ext) !== JSON.stringify(policy.data.externalClients))
      out.externalClients = ext;
    return out;
  }, [draft, policy.data]);
  const dirty = Object.keys(changed).length > 0;

  if (policy.isLoading || !draft) {
    if (policy.isError) {
      return (
        <div className="flex items-center gap-2">
          <p role="alert">
            {t('agents:POLICY.LOAD_FAILED', { defaultValue: "The policy couldn't be loaded" })}
          </p>
          <Button size="sm" onPress={() => void policy.refetch()}>
            {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
          </Button>
        </div>
      );
    }
    return <Skeleton variant="rectangular" />;
  }

  const modes = [
    { id: 'auto', label: t('agents:POLICY.MODE_AUTO', { defaultValue: 'Do it' }) },
    {
      id: 'confirm',
      label: t('agents:POLICY.MODE_CONFIRM', { defaultValue: 'Ask in the chat first' }),
    },
    {
      id: 'interrupt',
      label: t('agents:POLICY.MODE_INTERRUPT', { defaultValue: 'Pause for approval' }),
    },
  ];

  const set = <K extends keyof TenantPolicy>(k: K, v: TenantPolicy[K]) =>
    setDraft((d) => (d ? { ...d, [k]: v } : d));

  const save = async () => {
    setSaving(true);
    setConflict(false);
    setFieldError(null);
    try {
      const saved = await savePolicy(changed, policy.data!.policyVersion);
      queryClient.setQueryData(policyKey, saved);
      setDraft(saved);
      toast.success(t('agents:POLICY.SAVED', { defaultValue: 'Policy saved.' }));
    } catch (error) {
      const e = error as {
        code?: string;
        status?: number;
        message?: string;
        details?: { field?: string };
      } | null;
      if (e?.code === 'POLICY_CONFLICT') setConflict(true);
      else if (e?.status === 503)
        setFieldError({
          field: 'teams',
          message: t('agents:POLICY.TEAMS_DOWN', {
            defaultValue: "Couldn't check the teams. Try again.",
          }),
        });
      else
        setFieldError({
          field: e?.details?.field ?? '',
          message:
            e?.message ??
            t('agents:POLICY.SAVE_FAILED', { defaultValue: "The policy wasn't saved." }),
        });
    } finally {
      setSaving(false);
    }
  };

  const labels: Record<(typeof SWITCHES)[number], string> = {
    userServersAllowed: t('agents:POLICY.USER_SERVERS', {
      defaultValue: 'Users may add their own MCP servers',
    }),
    teamServersAllowed: t('agents:POLICY.TEAM_SERVERS', {
      defaultValue: 'Teams may add MCP servers',
    }),
    userSkillsAllowed: t('agents:POLICY.USER_SKILLS', {
      defaultValue: 'Users may add their own skills',
    }),
    teamSkillsAllowed: t('agents:POLICY.TEAM_SKILLS', { defaultValue: 'Teams may add skills' }),
    memoryEnabled: t('agents:POLICY.MEMORY', { defaultValue: 'Assistants remember across chats' }),
    pauseOnUnattended: t('agents:POLICY.PAUSE_UNATTENDED', {
      defaultValue: 'Background runs wait for approvals',
    }),
  };

  return (
    <form
      className="flex max-w-2xl flex-col gap-6"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      {policy.data!.policyVersion === 0 && (
        <p className="text-sm opacity-70">
          {t('agents:POLICY.DEFAULTS', { defaultValue: 'Using the default settings' })}
        </p>
      )}
      {conflict && (
        <div role="alert" className="flex items-center gap-2">
          <span>
            {t('agents:POLICY.CONFLICT', {
              defaultValue: "Someone else saved the policy. Your changes aren't saved yet.",
            })}
          </span>
          <Button
            size="sm"
            onPress={async () => {
              const latest = await policy.refetch();
              if (latest.data) setDraft({ ...latest.data, ...changed });
              setConflict(false);
            }}
          >
            {t('agents:POLICY.RELOAD', { defaultValue: 'Reload latest' })}
          </Button>
        </div>
      )}
      <fieldset className="flex flex-col gap-2">
        <legend className="font-medium">
          {t('agents:POLICY.WHO', { defaultValue: 'Who may add tools' })}
        </legend>
        {SWITCHES.map((k) => (
          <Switch key={k} isSelected={!!draft[k]} onChange={(v) => set(k, v)}>
            {labels[k]}
          </Switch>
        ))}
      </fieldset>
      <fieldset
        className="flex flex-col gap-2"
        aria-invalid={fieldError?.field === 'approvalRequiredActions' || undefined}
      >
        <legend className="font-medium">
          {t('agents:POLICY.APPROVALS', { defaultValue: 'Ask a person before' })}
        </legend>
        {EFFECT_CLASSES.map((effect) => (
          <Checkbox
            key={effect}
            isSelected={draft.approvalRequiredActions.includes(effect)}
            onChange={(on) =>
              set(
                'approvalRequiredActions',
                on
                  ? [...draft.approvalRequiredActions, effect]
                  : draft.approvalRequiredActions.filter((x) => x !== effect)
              )
            }
          >
            {t(`agents:POLICY.EFFECT.${effect.toUpperCase().replace(/-/g, '_')}`, {
              defaultValue: effect,
            })}
          </Checkbox>
        ))}
      </fieldset>
      <fieldset className="flex flex-col gap-2">
        <legend className="font-medium">
          {t('agents:POLICY.UI_ACTIONS', { defaultValue: 'What assistants may do in the app' })}
        </legend>
        {uiActions.isError ? (
          <Button size="sm" onPress={() => void uiActions.refetch()}>
            {t('agents:SERVERS.RETRY', { defaultValue: 'Retry' })}
          </Button>
        ) : (
          (uiActions.data ?? []).map((a) => (
            <Select
              key={a.actionKey}
              label={t(`agents:POLICY.UI.${a.actionKey.toUpperCase()}`, {
                defaultValue: a.actionKey,
              })}
              selectedKey={draft.uiActionModes?.[a.actionKey] ?? a.defaultMode}
              items={modes}
              onSelectionChange={(mode) =>
                set('uiActionModes', {
                  ...(draft.uiActionModes ?? {}),
                  [a.actionKey]: String(mode),
                })
              }
            >
              {(item: { id: string; label: string }) => (
                <SelectItem id={item.id}>{item.label}</SelectItem>
              )}
            </Select>
          ))
        )}
      </fieldset>
      <ExternalClientsFieldset
        value={draft.externalClients ?? { enabled: false, allowedToolIds: [], allowedAgentIds: [] }}
        onChange={(v) => set('externalClients', v)}
        error={fieldError?.field?.startsWith('externalClients') ? fieldError.message : null}
      />
      {fieldError && (
        <p role="alert">
          {fieldError.field ? `${fieldError.field}: ` : ''}
          {fieldError.message}
        </p>
      )}
      <div className="flex gap-2">
        <Button variant="primary" isDisabled={!dirty || saving} onPress={() => void save()}>
          {saving
            ? t('agents:POLICY.SAVING', { defaultValue: 'Saving…' })
            : t('agents:POLICY.SAVE', { defaultValue: 'Save' })}
        </Button>
        <Button
          variant="ghost"
          isDisabled={!dirty || saving}
          onPress={() => setDraft(policy.data!)}
        >
          {t('agents:POLICY.DISCARD', { defaultValue: 'Discard' })}
        </Button>
      </div>
    </form>
  );
}

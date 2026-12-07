/**
 * Agent detail.
 *
 * The agent body (name, status, default version) and its immutable versions.
 * Publishing creates a new version from instructions, models, skills and tools
 * (`POST /agents/{agentId}/versions`); making one the default activates the
 * agent on it (`PUT /agents/{agentId}/default-version`). A system-managed agent
 * is read-only here. The Runs tab is the RunTable for this agent, and
 * each row opens the run detail.
 */

import { SkillToolWarnings } from './SkillToolWarnings';
import { ToolPicker } from './ToolPicker';
import { usePickerTools } from './usePickerTools';
import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';

import { Button, Dialog, Input, Select, SelectItem, TextArea } from '@/config/design-system';
import {
  Checkbox,
  CheckboxGroup,
  Spinner,
  Tab,
  TabList,
  TabPanel,
  Tabs,
} from '@/shared/components/ui/primitives';
import { DataGrid, useDataGrid } from '@/shared/components/ui/data-grid';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import {
  agentKeys,
  getAgent,
  getAgentVersion,
  listAgentVersions,
  listModelProfiles,
  listRuns,
  listSkills,
  listAllTools,
  publishAgentVersion,
  retireAgent,
  setDefaultVersion,
  skillKeys,
  updateAgent,
} from '../api/agentsApi';
import { usePermission } from '@/authorization';
import { AgentCostPanel } from './AgentCostPanel';
import { AgentDeploymentsTab } from './AgentDeploymentsTab';
import { parseCapabilities } from '../utils/deploymentFields';
import { AgentStatusBadge } from './AgentStatusBadge';
import { buildRunColumns } from './run-columns';
import type { AgentVersion, PublishAgentVersionRequest, RunRow } from '../types';

/** The seeded interface agent's limits, used for a first version. */
const DEFAULT_LIMITS = { maxInvocations: 25, maxDurationSeconds: 900, maxDelegationDepth: 2 };

const errorText = (error: unknown, fallback: string) =>
  error instanceof Error && error.message ? error.message : fallback;

function VersionSummary({
  version,
  skillName,
  toolName,
}: {
  version: AgentVersion;
  skillName: (id: string) => string;
  toolName: (id: string) => string;
}) {
  const { t } = useI18n('agents');
  const models =
    'rule' in version.supportedModels
      ? t('DETAIL.ALL_CHAT_MODELS')
      : version.supportedModels.modelProfileIds.join(', ');
  return (
    <dl className="grid grid-cols-1 gap-3 text-sm md:grid-cols-2">
      <div>
        <dt className="text-xs text-text-tertiary">{t('DETAIL.DEFAULT_MODEL')}</dt>
        <dd className="text-text">{version.defaultModelProfileId}</dd>
      </div>
      <div>
        <dt className="text-xs text-text-tertiary">{t('DETAIL.SUPPORTED_MODELS')}</dt>
        <dd className="text-text">{models}</dd>
      </div>
      <div>
        <dt className="text-xs text-text-tertiary">
          {t('DETAIL.SKILLS_TITLE', { count: version.skillRefs.length })}
        </dt>
        <dd className="text-text">
          {version.skillRefs.length
            ? version.skillRefs.map((r) => `${skillName(r.skillId)} (${r.version})`).join(', ')
            : t('DETAIL.NO_SKILLS')}
          <SkillToolWarnings skillRefs={version.skillRefs} directToolIds={version.directToolIds} />
        </dd>
      </div>
      <div>
        <dt className="text-xs text-text-tertiary">
          {t('DETAIL.TOOLS_TITLE', { count: version.directToolIds.length })}
        </dt>
        <dd className="text-text">
          {version.directToolIds.length
            ? version.directToolIds.map(toolName).join(', ')
            : t('DETAIL.NO_TOOLS')}
        </dd>
      </div>
      <div className="md:col-span-2">
        <dt className="text-xs text-text-tertiary">{t('DETAIL.INSTRUCTIONS_TITLE')}</dt>
        <dd className="whitespace-pre-wrap text-text">
          {version.instructions || t('DETAIL.NO_INSTRUCTIONS')}
        </dd>
      </div>
    </dl>
  );
}

function PublishVersionDialog({
  agentId,
  base,
  isOpen,
  onClose,
}: {
  agentId: string;
  base: AgentVersion | undefined;
  isOpen: boolean;
  onClose: () => void;
}) {
  const { t } = useI18n('agents');
  const queryClient = useQueryClient();
  const models = useQuery({ queryKey: [...agentKeys.all, 'models'], queryFn: listModelProfiles });
  const skills = useQuery({ queryKey: skillKeys.lists(), queryFn: () => listSkills() });
  const picker = usePickerTools();

  const chatModels = (models.data ?? []).filter((m) => m.status !== 'retired' && m.chat !== false);
  const publishable = (skills.data ?? []).filter((s) => s.status === 'active' && s.defaultVersion);

  const [instructions, setInstructions] = useState(base?.instructions ?? '');
  const [defaultModel, setDefaultModel] = useState(base?.defaultModelProfileId ?? '');
  const [allModels, setAllModels] = useState(!base || 'rule' in base.supportedModels);
  const [modelIds, setModelIds] = useState<string[]>(
    base && 'modelProfileIds' in base.supportedModels ? base.supportedModels.modelProfileIds : []
  );
  const [skillIds, setSkillIds] = useState<string[]>(base?.skillRefs.map((r) => r.skillId) ?? []);
  const [toolIds, setToolIds] = useState<string[]>(base?.directToolIds ?? []);
  const [releaseNotes, setReleaseNotes] = useState('');
  // A first version starts on the first active chat model, so the form is
  // publishable without opening the picker.
  const modelChoice = defaultModel || chatModels[0]?.id || '';
  // Publishing needs all three limits; a new agent starts from the seeded defaults.
  const [limits, setLimits] = useState({
    maxInvocations: String(base?.limits?.maxInvocations ?? DEFAULT_LIMITS.maxInvocations),
    maxDurationSeconds: String(
      base?.limits?.maxDurationSeconds ?? DEFAULT_LIMITS.maxDurationSeconds
    ),
    maxDelegationDepth: String(
      base?.limits?.maxDelegationDepth ?? DEFAULT_LIMITS.maxDelegationDepth
    ),
  });
  const limitValues = {
    maxInvocations: Number(limits.maxInvocations),
    maxDurationSeconds: Number(limits.maxDurationSeconds),
    maxDelegationDepth: Number(limits.maxDelegationDepth),
  };
  const limitsValid = Object.values(limitValues).every((n) => Number.isInteger(n) && n >= 0);

  const publish = useMutation({
    mutationFn: () => {
      const request: PublishAgentVersionRequest = {
        instructions,
        defaultModelProfileId: modelChoice,
        supportedModels: allModels
          ? { rule: 'all-active-chat-profiles' }
          : { modelProfileIds: Array.from(new Set([modelChoice, ...modelIds])) },
        skillRefs: publishable
          .filter((s) => skillIds.includes(s.id))
          .map((s) => ({ skillId: s.id, version: s.defaultVersion as string })),
        directToolIds: toolIds,
        limits: limitValues,
        ...(releaseNotes.trim() ? { releaseNotes: releaseNotes.trim() } : {}),
      };
      return publishAgentVersion(agentId, request);
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: [...agentKeys.detail(agentId), 'versions'] });
      onClose();
    },
  });

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={t('DETAIL.PUBLISH_TITLE')}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('DETAIL.PUBLISH_TITLE')}</h2>
        <TextArea
          label={t('DETAIL.INSTRUCTIONS')}
          value={instructions}
          onChange={setInstructions}
          rows={6}
        />
        <Select<{ id: string; label: string }>
          label={t('DETAIL.DEFAULT_MODEL')}
          items={chatModels.map((m) => ({ id: m.id, label: m.displayName }))}
          selectedKey={modelChoice || null}
          onSelectionChange={(k) => setDefaultModel(String(k ?? ''))}
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Checkbox isSelected={allModels} onChange={setAllModels}>
          {t('DETAIL.ALL_CHAT_MODELS')}
        </Checkbox>
        {!allModels && (
          <CheckboxGroup
            label={t('DETAIL.SUPPORTED_MODELS')}
            value={modelIds}
            onChange={setModelIds}
          >
            {chatModels.map((m) => (
              <Checkbox key={m.id} value={m.id}>
                {m.displayName}
              </Checkbox>
            ))}
          </CheckboxGroup>
        )}
        <CheckboxGroup
          label={t('DETAIL.SKILLS_TITLE', { count: skillIds.length })}
          value={skillIds}
          onChange={setSkillIds}
        >
          {publishable.length === 0 ? (
            <span className="text-xs text-text-tertiary">{t('DETAIL.NO_SKILLS')}</span>
          ) : (
            publishable.map((s) => (
              <Checkbox key={s.id} value={s.id}>
                {`${s.name} (${s.defaultVersion})`}
                {s.description && (
                  <span className="block text-xs text-text-tertiary">{s.description}</span>
                )}
              </Checkbox>
            ))
          )}
        </CheckboxGroup>
        <SkillToolWarnings
          skillRefs={skillIds.map((skillId) => ({
            skillId,
            version: publishable.find((s) => s.id === skillId)?.defaultVersion ?? '',
          }))}
          directToolIds={toolIds}
        />
        <ToolPicker
          label={t('DETAIL.TOOLS_TITLE', { count: toolIds.length })}
          tools={picker.tools}
          servers={picker.servers}
          value={toolIds}
          onChange={setToolIds}
        />
        <div className="grid grid-cols-3 gap-3">
          {(
            [
              ['maxInvocations', 'DETAIL.LIMIT_INVOCATIONS'],
              ['maxDurationSeconds', 'DETAIL.LIMIT_DURATION'],
              ['maxDelegationDepth', 'DETAIL.LIMIT_DEPTH'],
            ] as const
          ).map(([field, label]) => (
            <Input
              key={field}
              label={t(label)}
              type="number"
              value={limits[field]}
              onChange={(value: string) => setLimits((l) => ({ ...l, [field]: value }))}
            />
          ))}
        </div>
        <Input label={t('DETAIL.RELEASE_NOTES')} value={releaseNotes} onChange={setReleaseNotes} />
      </div>
      <div className="flex gap-2 justify-end mt-6">
        <Button onPress={onClose} variant="secondary">
          {t('DETAIL.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={() => publish.mutate()}
          isDisabled={!instructions.trim() || !modelChoice || !limitsValid || publish.isPending}
        >
          {publish.isPending ? t('DETAIL.PUBLISHING') : t('DETAIL.PUBLISH')}
        </Button>
      </div>
      {publish.isError && (
        <p className="text-sm text-danger mt-3" role="alert">
          {errorText(publish.error, t('DETAIL.PUBLISH_FAILED'))}
        </p>
      )}
    </Dialog>
  );
}

function AgentRunsTab({ agentId }: { agentId: string }) {
  const { t } = useI18n('agents');
  const runs = useQuery({
    queryKey: [...agentKeys.detail(agentId), 'runs'],
    queryFn: async () => (await listRuns({ scope: 'tenant', agentId, pageSize: 50 })).items,
    refetchInterval: 30000,
  });
  const rows: RunRow[] = useMemo(() => runs.data ?? [], [runs.data]);
  const columns = useMemo(() => buildRunColumns(t), [t]);
  const grid = useDataGrid<RunRow>({
    gridId: 'agents.detail.runs',
    'aria-label': t('MONITORING.TABLE_ARIA_LABEL'),
    columns,
    getRowId: (row) => row.id,
    data: rows,
  });
  if (runs.isLoading) return <Spinner size="md" />;
  if (runs.isError)
    return (
      <p className="text-sm text-danger" role="alert">
        {t('USAGE.INVOCATIONS_FAILED')}
      </p>
    );
  if (rows.length === 0)
    return <p className="text-sm text-text-secondary">{t('MONITORING.EMPTY')}</p>;
  return <DataGrid controller={grid} />;
}

type Confirm = 'disable' | 'enable' | 'retire' | null;

function RenameDialog({
  agentId,
  current,
  capabilities,
  isOpen,
  onClose,
}: {
  agentId: string;
  current: string;
  capabilities: string[];
  isOpen: boolean;
  onClose: () => void;
}) {
  const { t } = useI18n('agents');
  const queryClient = useQueryClient();
  const [name, setName] = useState(current);
  const [caps, setCaps] = useState(capabilities.join(', '));
  const parsedCaps = parseCapabilities(caps);
  const capsChanged = parsedCaps.join(',') !== capabilities.join(',');
  const rename = useMutation({
    mutationFn: () =>
      updateAgent(agentId, {
        ...(name.trim() !== current ? { displayName: name.trim() } : {}),
        ...(capsChanged ? { capabilities: parsedCaps } : {}),
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: agentKeys.detail(agentId) });
      void queryClient.invalidateQueries({ queryKey: agentKeys.lists() });
      onClose();
    },
  });
  return (
    <Dialog isOpen={isOpen} onClose={onClose} aria-label={t('DETAIL.RENAME')}>
      <h2 className="text-lg font-semibold text-text">{t('DETAIL.RENAME')}</h2>
      <Input label={t('DETAIL.NAME')} value={name} onChange={setName} autoFocus />
      <div className="mt-3">
        <Input label={t('DETAIL.CAPABILITIES')} value={caps} onChange={setCaps} />
        <p className="mt-1 text-xs text-text-tertiary">{t('DETAIL.CAPABILITIES_HELP')}</p>
      </div>
      <div className="flex gap-2 justify-end mt-6">
        <Button variant="secondary" onPress={onClose}>
          {t('DETAIL.CANCEL')}
        </Button>
        <Button
          variant="primary"
          isDisabled={!name.trim() || (name.trim() === current && !capsChanged) || rename.isPending}
          onPress={() => rename.mutate()}
        >
          {rename.isPending ? t('DETAIL.SAVING') : t('DETAIL.SAVE')}
        </Button>
      </div>
      {rename.isError && (
        <p className="text-sm text-danger mt-3" role="alert">
          {errorText(rename.error, t('DETAIL.ACTION_FAILED'))}
        </p>
      )}
    </Dialog>
  );
}

function AgentDetailContent({ agentId }: { agentId: string }) {
  const { t } = useI18n('agents');
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [publishOpen, setPublishOpen] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const [confirm, setConfirm] = useState<Confirm>(null);
  // Deployments are operator-only; the API refuses everyone else.
  const { can } = usePermission();
  const isOperator = can('manage', 'PlatformAgent');

  const agent = useQuery({ queryKey: agentKeys.detail(agentId), queryFn: () => getAgent(agentId) });
  const versions = useQuery({
    queryKey: [...agentKeys.detail(agentId), 'versions'],
    queryFn: () => listAgentVersions(agentId),
  });
  const skills = useQuery({ queryKey: skillKeys.lists(), queryFn: () => listSkills() });
  // Every tool row, so a version that names a retired tool still shows its name.
  const tools = useQuery({
    queryKey: [...agentKeys.all, 'tools', 'all'],
    queryFn: listAllTools,
    staleTime: 60000,
  });
  // The default version is read on its own (GET .../versions/{version}): it is
  // what runs, and the list may page.
  const defaultVersionId = agent.data?.defaultVersion ?? null;
  const defaultVersion = useQuery({
    queryKey: [...agentKeys.detail(agentId), 'versions', defaultVersionId],
    queryFn: () => getAgentVersion(agentId, defaultVersionId as string),
    enabled: !!defaultVersionId,
  });

  const skillName = (id: string) => skills.data?.find((s) => s.id === id)?.name ?? id;
  const toolName = (id: string) => tools.data?.find((x) => x.id === id)?.name ?? id;

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: agentKeys.detail(agentId) });
    void queryClient.invalidateQueries({ queryKey: agentKeys.lists() });
  };
  const makeDefault = useMutation({
    mutationFn: (version: string) => setDefaultVersion(agentId, version),
    onSuccess: refresh,
  });
  const lifecycle = useMutation({
    mutationFn: async (action: Exclude<Confirm, null>) => {
      if (action === 'retire') return retireAgent(agentId);
      await updateAgent(agentId, { status: action === 'enable' ? 'active' : 'disabled' });
    },
    onSuccess: (_r, action) => {
      setConfirm(null);
      if (action === 'retire') navigate({ to: '/workflows/agents' });
      else refresh();
    },
  });

  if (agent.isLoading || !agent.data) {
    return (
      <div className="flex items-center justify-center py-12">
        {agent.isError ? (
          <p role="alert">{errorText(agent.error, t('LIST.LOAD_FAILED'))}</p>
        ) : (
          <Spinner size="lg" />
        )}
      </div>
    );
  }

  const a = agent.data;
  const readOnly = a.systemManaged || a.status === 'retired';
  const current =
    defaultVersion.data ??
    versions.data?.find((v) => v.version === a.defaultVersion) ??
    versions.data?.[0];

  return (
    <div className="flex flex-col h-full p-6 gap-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div className="flex items-center gap-3">
          <h1 className="text-xl font-semibold text-text">{a.displayName}</h1>
          <AgentStatusBadge status={a.status} t={t} />
          {a.systemManaged && (
            <span className="text-xs text-text-tertiary">{t('DETAIL.TYPE_SYSTEM')}</span>
          )}
        </div>
        {!readOnly && (
          <div className="flex gap-2">
            <Button variant="primary" onPress={() => setPublishOpen(true)}>
              {t('DETAIL.PUBLISH')}
            </Button>
            <Button variant="secondary" onPress={() => setRenameOpen(true)}>
              {t('DETAIL.RENAME')}
            </Button>
            {a.status === 'active' && (
              <Button variant="secondary" onPress={() => setConfirm('disable')}>
                {t('DETAIL.DISABLE')}
              </Button>
            )}
            {a.status === 'disabled' && a.defaultVersion && (
              <Button variant="secondary" onPress={() => setConfirm('enable')}>
                {t('DETAIL.ENABLE')}
              </Button>
            )}
            <Button
              variant="secondary"
              className="text-danger border-danger/30 hover:bg-danger/10"
              onPress={() => setConfirm('retire')}
            >
              {t('DETAIL.RETIRE')}
            </Button>
          </div>
        )}
      </div>

      {(lifecycle.isError || makeDefault.isError) && (
        <div
          className="px-4 py-2 rounded-lg bg-danger/10 border border-danger/30 text-sm text-danger"
          role="alert"
        >
          {errorText(lifecycle.error ?? makeDefault.error, t('DETAIL.ACTION_FAILED'))}
        </div>
      )}

      <Tabs aria-label={a.displayName}>
        <TabList>
          <Tab id="versions">{t('DETAIL.TAB_VERSIONS')}</Tab>
          {isOperator && <Tab id="deployments">{t('DETAIL.TAB_DEPLOYMENTS')}</Tab>}
          <Tab id="runs">{t('DETAIL.TAB_MONITORING')}</Tab>
          <Tab id="cost">{t('DETAIL.TAB_COST')}</Tab>
        </TabList>

        <TabPanel id="versions" className="flex flex-col gap-4 pt-2">
          {versions.isLoading ? (
            <Spinner size="md" />
          ) : !current ? (
            <p className="text-sm text-text-secondary">{t('DETAIL.NO_VERSIONS')}</p>
          ) : (
            <section className="rounded-lg border border-border p-4">
              <h2 className="mb-3 font-medium text-text">
                {t('DETAIL.VERSION_TITLE', { version: current.version })}
                {current.version === a.defaultVersion ? ` · ${t('DETAIL.DEFAULT_BADGE')}` : ''}
              </h2>
              <VersionSummary version={current} skillName={skillName} toolName={toolName} />
            </section>
          )}
          {(versions.data ?? []).length > 0 && (
            <section>
              <h2 className="mb-2 font-medium text-text">{t('DETAIL.VERSIONS_TITLE')}</h2>
              <ul className="flex flex-col gap-1">
                {(versions.data ?? []).map((v) => (
                  <li key={v.version} className="flex items-center gap-3 text-sm">
                    <span className="font-mono">{v.version}</span>
                    {v.releaseNotes && (
                      <span className="truncate text-text-secondary">{v.releaseNotes}</span>
                    )}
                    {v.version === a.defaultVersion ? (
                      <span className="text-xs text-success">{t('DETAIL.DEFAULT_BADGE')}</span>
                    ) : (
                      !readOnly && (
                        <Button
                          size="sm"
                          variant="secondary"
                          isDisabled={makeDefault.isPending}
                          onPress={() => makeDefault.mutate(v.version)}
                        >
                          {t('DETAIL.MAKE_DEFAULT')}
                        </Button>
                      )
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}
        </TabPanel>

        {isOperator && (
          <TabPanel id="deployments" className="pt-2">
            <AgentDeploymentsTab agentId={agentId} versions={versions.data ?? []} />
          </TabPanel>
        )}

        <TabPanel id="runs" className="pt-2">
          <AgentRunsTab agentId={agentId} />
        </TabPanel>

        <TabPanel id="cost" className="pt-2">
          <AgentCostPanel agentId={agentId} />
        </TabPanel>
      </Tabs>

      {renameOpen && (
        <RenameDialog
          agentId={agentId}
          current={a.displayName}
          capabilities={a.capabilities ?? []}
          isOpen={renameOpen}
          onClose={() => setRenameOpen(false)}
        />
      )}

      {publishOpen && (
        <PublishVersionDialog
          agentId={agentId}
          base={current}
          isOpen={publishOpen}
          onClose={() => setPublishOpen(false)}
        />
      )}

      <Dialog
        isOpen={confirm !== null}
        onClose={() => setConfirm(null)}
        aria-label={t('DETAIL.CONFIRM_TITLE')}
      >
        <h2 className="text-lg font-semibold text-text">{t('DETAIL.CONFIRM_TITLE')}</h2>
        <p className="mt-2 text-sm text-text-secondary">
          {confirm === 'retire'
            ? t('DETAIL.CONFIRM_RETIRE_BODY')
            : t('DETAIL.CONFIRM_BODY', {
                action: confirm ? t(`DETAIL.${confirm.toUpperCase()}`) : '',
              })}
        </p>
        <div className="flex gap-2 justify-end mt-6">
          <Button variant="secondary" onPress={() => setConfirm(null)}>
            {t('DETAIL.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={lifecycle.isPending}
            onPress={() => confirm && lifecycle.mutate(confirm)}
          >
            {confirm ? t(`DETAIL.${confirm.toUpperCase()}`) : ''}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

export function AgentDetailPage({ agentId }: { agentId: string }) {
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="agent-detail" onReset={reset}>
          <AgentDetailContent agentId={agentId} />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

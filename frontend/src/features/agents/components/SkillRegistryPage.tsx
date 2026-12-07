/**
 * Skill list (`GET /agents/skills`, `POST /agents/skills`).
 *
 * The owner filter is sent to the server as `ownerScope` rather than applied to
 * a loaded page. The requested-tools column reads each skill's
 * `requestedToolIds`, from its default version. Creating a skill
 * publishes its first version and makes it the default, so the new skill is
 * usable at once; Import does the same from a SKILL.md and its references.
 * Skills follow the Agent Skills standard (agentskills.io): a fixed name and a
 * description saying what the skill does and when to use it. A row opens the skill
 * detail.
 */

import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Button, Dialog, Input, Select, SelectItem, TextArea } from '@/config/design-system';
import { Checkbox, Spinner } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { QueryErrorResetBoundary } from '@tanstack/react-query';

import { useI18n } from '@/i18n';
import {
  agentKeys,
  createSkill,
  importSkill,
  listSkills,
  listAllTools,
  publishSkillVersion,
  skillKeys,
  updateSkill,
} from '../api/agentsApi';
import type { OwnerScope } from '../types';
import { TeamPicker } from './TeamPicker';
import { ToolPicker } from './ToolPicker';
import { usePickerTools } from './usePickerTools';
import {
  SKILL_DESCRIPTION_MAX,
  isSkillName,
  readSkillFiles,
  skillNameFrom,
  splitSkillFiles,
} from '../skillStandard';
import type { SkillReference } from '../types';

type CreatableOwner = Exclude<OwnerScope, 'platform'>;

function OwnerFields({
  ownerScope,
  teamId,
  onOwner,
  onTeam,
}: {
  ownerScope: CreatableOwner;
  teamId: string;
  onOwner: (owner: CreatableOwner) => void;
  onTeam: (teamId: string) => void;
}) {
  const { t } = useI18n('agents');
  return (
    <>
      <Select<{ id: string; label: string }>
        label={t('REGISTRY.OWNER')}
        items={[
          { id: 'tenant', label: t('REGISTRY.ORIGIN_TENANT') },
          { id: 'team', label: t('REGISTRY.ORIGIN_TEAM') },
          { id: 'user', label: t('REGISTRY.ORIGIN_USER') },
        ]}
        selectedKey={ownerScope}
        onSelectionChange={(k) => onOwner((k as CreatableOwner) ?? 'tenant')}
      >
        {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
      </Select>
      {ownerScope === 'team' && (
        // A team id is a system key; choose the team by name (main 5d3cf349e).
        <TeamPicker value={teamId} onChange={onTeam} />
      )}
    </>
  );
}

/** Import: a SKILL.md and its reference files become a skill with version 1. */
function ImportSkillDialog({ isOpen, onClose }: { isOpen: boolean; onClose: () => void }) {
  const { t } = useI18n('agents');
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [ownerScope, setOwnerScope] = useState<CreatableOwner>('tenant');
  const [teamId, setTeamId] = useState('');
  const [picked, setPicked] = useState<{
    skillMd: string | null;
    references: SkillReference[];
    refused: string[];
  } | null>(null);
  const run = useMutation({
    mutationFn: () =>
      importSkill({
        ownerScope,
        ...(ownerScope === 'team' ? { teamId } : {}),
        skillMd: picked?.skillMd ?? '',
        references: picked?.references ?? [],
      }),
    onSuccess: (skill) => {
      void queryClient.invalidateQueries({ queryKey: skillKeys.lists() });
      setPicked(null);
      onClose();
      navigate({ to: '/workflows/skills/$skillId', params: { skillId: skill.id } });
    },
  });
  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={t('REGISTRY.IMPORT_TITLE')}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('REGISTRY.IMPORT_TITLE')}</h2>
        <p className="text-sm text-text-secondary">{t('REGISTRY.IMPORT_HELP')}</p>
        <OwnerFields
          ownerScope={ownerScope}
          teamId={teamId}
          onOwner={setOwnerScope}
          onTeam={setTeamId}
        />
        <label className="flex flex-col gap-1 text-sm text-text">
          {t('REGISTRY.IMPORT_FILES')}
          <input
            type="file"
            multiple
            // No accept filter: a picked skill folder may hold scripts/ or assets/,
            // which are listed as skipped rather than silently dropped.
            aria-label={t('REGISTRY.IMPORT_FILES')}
            onChange={(e) => {
              const files = e.target.files;
              if (!files) return;
              void readSkillFiles(files).then((read) => setPicked(splitSkillFiles(read)));
            }}
          />
        </label>
        <label className="flex flex-col gap-1 text-sm text-text">
          {t('REGISTRY.IMPORT_FOLDER')}
          <input
            type="file"
            multiple
            // A folder keeps each file's path, so references/ arrives as it is.
            {...{ webkitdirectory: '' }}
            aria-label={t('REGISTRY.IMPORT_FOLDER')}
            onChange={(e) => {
              const files = e.target.files;
              if (!files) return;
              void readSkillFiles(files).then((read) => setPicked(splitSkillFiles(read)));
            }}
          />
        </label>
        {picked && !picked.skillMd && (
          <p className="text-sm text-danger" role="alert">
            {t('REGISTRY.IMPORT_NO_SKILL_MD')}
          </p>
        )}
        {picked?.skillMd && (
          <p className="text-xs text-text-secondary">
            {t('REGISTRY.IMPORT_FOUND', { count: picked.references.length })}
          </p>
        )}
        {picked && picked.refused.length > 0 && (
          <p className="text-xs text-text-tertiary">
            {t('REGISTRY.IMPORT_SKIPPED', { files: picked.refused.join(', ') })}
          </p>
        )}
      </div>
      <div className="flex gap-2 justify-end mt-6">
        <Button variant="secondary" onPress={onClose}>
          {t('REGISTRY.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={() => run.mutate()}
          isDisabled={
            !picked?.skillMd || (ownerScope === 'team' && !teamId.trim()) || run.isPending
          }
        >
          {run.isPending ? t('REGISTRY.IMPORTING') : t('REGISTRY.IMPORT_ACTION')}
        </Button>
      </div>
      {run.isError && (
        <p className="text-sm text-danger mt-3" role="alert">
          {run.error instanceof Error ? run.error.message : t('REGISTRY.FAILED')}
        </p>
      )}
    </Dialog>
  );
}

function SkillRegistryContent() {
  const { t } = useI18n('agents');
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [search, setSearch] = useState('');
  const [showRetired, setShowRetired] = useState(false);
  const picker = usePickerTools();
  const [owner, setOwner] = useState<'' | OwnerScope>('');
  const [showCreate, setShowCreate] = useState(false);
  const [showImport, setShowImport] = useState(false);
  const emptyForm = {
    name: '',
    description: '',
    instructions: '',
    toolIds: [] as string[],
    ownerScope: 'tenant' as CreatableOwner,
    teamId: '',
  };
  const [form, setForm] = useState(emptyForm);
  const nameOk = isSkillName(form.name);

  const skills = useQuery({
    queryKey: [...skillKeys.lists(), { owner }],
    queryFn: () => listSkills(owner ? { ownerScope: owner } : {}),
  });
  const tools = useQuery({
    queryKey: [...agentKeys.all, 'tools', 'all'],
    queryFn: listAllTools,
    staleTime: 60000,
  });
  const toolName = (id: string) => tools.data?.find((x) => x.id === id)?.name ?? id;

  const rows = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (skills.data ?? []).filter(
      (s) =>
        (showRetired || s.status !== 'retired') &&
        (!needle ||
          s.name.toLowerCase().includes(needle) ||
          (s.description ?? '').toLowerCase().includes(needle))
    );
  }, [skills.data, search, showRetired]);

  const create = useMutation({
    mutationFn: async () => {
      // A team skill needs its team; the tenant's switches decide if team and
      // personal skills are allowed, and the API refuses them when off.
      const skill = await createSkill({
        ownerScope: form.ownerScope,
        name: form.name,
        ...(form.ownerScope === 'team' ? { teamId: form.teamId.trim() } : {}),
      });
      const version = await publishSkillVersion(skill.id, {
        description: form.description.trim(),
        instructions: form.instructions,
        requestedToolIds: form.toolIds,
      });
      return updateSkill(skill.id, { defaultVersion: version.version });
    },
    onSuccess: (skill) => {
      void queryClient.invalidateQueries({ queryKey: skillKeys.lists() });
      setShowCreate(false);
      setForm(emptyForm);
      navigate({ to: '/workflows/skills/$skillId', params: { skillId: skill.id } });
    },
  });

  const ownerOptions = [
    { id: '', label: t('REGISTRY.ORIGIN_ALL') },
    { id: 'platform', label: t('REGISTRY.ORIGIN_PLATFORM') },
    { id: 'tenant', label: t('REGISTRY.ORIGIN_TENANT') },
    { id: 'team', label: t('REGISTRY.ORIGIN_TEAM') },
    { id: 'user', label: t('REGISTRY.ORIGIN_USER') },
  ];
  const ownerLabel = (scope: string) =>
    t(`REGISTRY.ORIGIN_${scope === 'user' ? 'USER' : scope.toUpperCase()}`);

  return (
    <div className="flex flex-col h-full p-6 gap-4">
      <div className="flex items-center justify-between" data-onboarding="skills-header">
        <h1 className="text-xl font-semibold text-text">{t('REGISTRY.TITLE')}</h1>
        <div className="flex gap-2">
          <Button variant="secondary" onPress={() => setShowImport(true)}>
            {t('REGISTRY.IMPORT')}
          </Button>
          <Button variant="primary" onPress={() => setShowCreate(true)}>
            {t('REGISTRY.CREATE')}
          </Button>
        </div>
      </div>
      <ImportSkillDialog isOpen={showImport} onClose={() => setShowImport(false)} />

      <Dialog
        isOpen={showCreate}
        onClose={() => setShowCreate(false)}
        size="lg"
        aria-label={t('REGISTRY.MODAL_TITLE')}
      >
        <div className="space-y-4">
          <h2 className="text-lg font-semibold text-text">{t('REGISTRY.MODAL_TITLE')}</h2>
          <Input
            label={t('REGISTRY.NAME')}
            value={form.name}
            onChange={(name) => setForm((f) => ({ ...f, name }))}
            placeholder={t('REGISTRY.NAME_PLACEHOLDER')}
            autoFocus
          />
          {form.name && !nameOk && (
            <p className="text-xs text-danger" role="status">
              {t('REGISTRY.NAME_RULE')}
              {skillNameFrom(form.name) && (
                <>
                  {' '}
                  <button
                    type="button"
                    className="underline"
                    onClick={() => setForm((f) => ({ ...f, name: skillNameFrom(f.name) }))}
                  >
                    {t('REGISTRY.NAME_USE', { name: skillNameFrom(form.name) })}
                  </button>
                </>
              )}
            </p>
          )}
          <OwnerFields
            ownerScope={form.ownerScope}
            teamId={form.teamId}
            onOwner={(ownerScope) => setForm((f) => ({ ...f, ownerScope }))}
            onTeam={(teamId) => setForm((f) => ({ ...f, teamId }))}
          />
          <TextArea
            label={t('REGISTRY.DESCRIPTION')}
            value={form.description}
            onChange={(description) =>
              setForm((f) => ({ ...f, description: description.slice(0, SKILL_DESCRIPTION_MAX) }))
            }
            placeholder={t('REGISTRY.DESCRIPTION_PLACEHOLDER')}
            rows={2}
          />
          <p className="text-xs text-text-tertiary">{t('REGISTRY.DESCRIPTION_HELP')}</p>
          <TextArea
            label={t('REGISTRY.INSTRUCTIONS')}
            value={form.instructions}
            onChange={(instructions) => setForm((f) => ({ ...f, instructions }))}
            placeholder={t('REGISTRY.INSTRUCTIONS_PLACEHOLDER')}
            rows={6}
          />
          <ToolPicker
            label={t('REGISTRY.REQUESTED_TOOLS')}
            tools={picker.tools}
            servers={picker.servers}
            value={form.toolIds}
            onChange={(toolIds) => setForm((f) => ({ ...f, toolIds }))}
          />
          <p className="text-xs text-text-tertiary">{t('REGISTRY.REQUESTED_TOOLS_NOTE')}</p>
        </div>
        <div className="flex gap-2 justify-end mt-6">
          <Button variant="secondary" onPress={() => setShowCreate(false)}>
            {t('REGISTRY.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={() => create.mutate()}
            isDisabled={
              !nameOk ||
              !form.description.trim() ||
              !form.instructions.trim() ||
              (form.ownerScope === 'team' && !form.teamId.trim()) ||
              create.isPending
            }
          >
            {create.isPending ? t('REGISTRY.CREATING') : t('REGISTRY.CREATE_ACTION')}
          </Button>
        </div>
        {create.isError && (
          <p className="text-sm text-danger mt-3" role="alert">
            {create.error instanceof Error ? create.error.message : t('REGISTRY.FAILED')}
          </p>
        )}
      </Dialog>

      <div className="flex gap-3 items-end">
        <div className="flex-1">
          <Input
            label={t('REGISTRY.SEARCH')}
            value={search}
            onChange={setSearch}
            placeholder={t('REGISTRY.SEARCH_PLACEHOLDER')}
          />
        </div>
        <Select<{ id: string; label: string }>
          label={t('REGISTRY.ORIGIN')}
          items={ownerOptions}
          selectedKey={owner}
          onSelectionChange={(key) => setOwner((key as OwnerScope) || '')}
          className="min-w-[150px]"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <Checkbox isSelected={showRetired} onChange={setShowRetired} className="self-end pb-2">
          {t('REGISTRY.SHOW_RETIRED')}
        </Checkbox>
      </div>

      {skills.isLoading ? (
        <div className="flex justify-center py-12">
          <Spinner size="lg" />
        </div>
      ) : skills.isError ? (
        <p className="text-sm text-danger" role="alert">
          {t('REGISTRY.LOAD_FAILED')}
        </p>
      ) : rows.length === 0 ? (
        <div className="flex flex-col items-center py-12 text-text-secondary">
          <p className="text-sm">{t('REGISTRY.EMPTY')}</p>
          <p className="text-xs mt-1">{t('REGISTRY.EMPTY_HINT')}</p>
        </div>
      ) : (
        <ul className="flex flex-col gap-2">
          {rows.map((skill) => (
            <li key={skill.id}>
              <button
                type="button"
                onClick={() =>
                  navigate({ to: '/workflows/skills/$skillId', params: { skillId: skill.id } })
                }
                className="w-full text-left p-3 rounded-lg border border-border hover:border-primary"
              >
                <div className="flex items-center justify-between gap-3">
                  <span className="flex items-center gap-2">
                    <span className="font-medium text-text">{skill.name}</span>
                    {skill.status === 'retired' && (
                      <span className="rounded border border-border px-1.5 text-xs text-text-tertiary">
                        {t('REGISTRY.RETIRED_BADGE')}
                      </span>
                    )}
                  </span>
                  <span className="text-xs text-text-tertiary">
                    {skill.defaultVersion ?? t('REGISTRY.NO_VERSION')} ·{' '}
                    {ownerLabel(skill.ownerScope)}
                  </span>
                </div>
                {skill.description && (
                  <p className="mt-1 line-clamp-2 text-sm text-text-secondary">
                    {skill.description}
                  </p>
                )}
                <p className="mt-1 truncate text-xs text-text-tertiary">
                  {skill.requestedToolIds.length
                    ? skill.requestedToolIds.map(toolName).join(', ')
                    : t('REGISTRY.NO_REQUESTED_TOOLS')}
                </p>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function SkillRegistryPage() {
  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="skills-list" onReset={reset}>
          <SkillRegistryContent />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}

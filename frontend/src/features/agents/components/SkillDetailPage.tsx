/**
 * Skill detail, on the Agent Skills standard.
 *
 * Shows the default version's description (what the model routes by), the
 * instructions, reference files, requested tools and the SKILL.md metadata;
 * publishes a new version; makes a version the default; exports a version as
 * SKILL.md; assigns a platform or tenant skill to agents; and retires the skill.
 * A skill's name is fixed at create. Requested tools carry a note:
 * access still depends on the agent, tenant policy and the chat.
 */

import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { Button, Dialog, TextArea } from '@/config/design-system';
import { Checkbox, Spinner } from '@/shared/components/ui/primitives';
import { usePermission } from '@/authorization';
import { useI18n } from '@/i18n';
import {
  agentKeys,
  exportSkillVersion,
  getSkill,
  listSkillVersions,
  listAllTools,
  publishSkillVersion,
  retireSkill,
  skillKeys,
  updateSkill,
} from '../api/agentsApi';
import { SKILL_DESCRIPTION_MAX } from '../skillStandard';
import type { SkillReference, SkillVersion } from '../types';
import { ItemAssignments } from './ItemAssignments';
import { useItemAssignments } from './useItemAssignments';
import { ToolPicker } from './ToolPicker';
import { usePickerTools } from './usePickerTools';

const errorText = (error: unknown, fallback: string) =>
  error instanceof Error && error.message ? error.message : fallback;

function download(fileName: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/markdown' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = fileName;
  link.click();
  URL.revokeObjectURL(url);
}

function VersionDetails({
  version,
  toolName,
}: {
  version: SkillVersion;
  toolName: (id: string) => string;
}) {
  const { t } = useI18n('agents');
  const refs = version.references ?? [];
  const metadata = Object.entries(version.metadata ?? {});
  return (
    <section className="rounded-lg border border-border p-4 space-y-3">
      <h2 className="font-medium text-text">{t('REGISTRY.CURRENT_VERSION')}</h2>
      <div>
        <h3 className="text-sm font-medium text-text">{t('REGISTRY.DESCRIPTION')}</h3>
        <p className="text-sm text-text">{version.description}</p>
      </div>
      <div>
        <h3 className="text-sm font-medium text-text">{t('REGISTRY.INSTRUCTIONS')}</h3>
        <p className="whitespace-pre-wrap text-sm text-text">{version.instructions}</p>
      </div>
      {(version.warnings ?? []).length > 0 && (
        <ul className="flex flex-col gap-1" aria-label={t('REGISTRY.WARNINGS')}>
          {(version.warnings ?? []).map((w) => (
            <li key={w} className="text-xs text-warning">
              {w}
            </li>
          ))}
        </ul>
      )}
      <div>
        <h3 className="text-sm font-medium text-text">{t('REGISTRY.REFERENCES')}</h3>
        {refs.length ? (
          <ul className="text-sm text-text-secondary">
            {refs.map((r) => (
              <li key={r.path} className="font-mono">
                {r.path}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-sm text-text-secondary">{t('REGISTRY.NO_REFERENCES')}</p>
        )}
      </div>
      <div>
        <h3 className="text-sm font-medium text-text">{t('REGISTRY.REQUESTED_TOOLS')}</h3>
        <p className="text-sm text-text-secondary">
          {version.requestedToolIds.length
            ? version.requestedToolIds.map(toolName).join(', ')
            : t('REGISTRY.NO_TOOLS')}
        </p>
        <p className="mt-1 text-xs text-text-tertiary">{t('REGISTRY.REQUESTED_TOOLS_NOTE')}</p>
      </div>
      {(version.license || version.compatibility || metadata.length > 0) && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs text-text-secondary">
          {version.license && (
            <>
              <dt>{t('REGISTRY.LICENSE')}</dt>
              <dd>{version.license}</dd>
            </>
          )}
          {version.compatibility && (
            <>
              <dt>{t('REGISTRY.COMPATIBILITY')}</dt>
              <dd>{version.compatibility}</dd>
            </>
          )}
          {metadata.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="font-mono">{k}</dt>
              <dd>{v}</dd>
            </div>
          ))}
        </dl>
      )}
    </section>
  );
}

export function SkillDetailPage({ skillId }: { skillId: string }) {
  const { t } = useI18n('agents');
  const { can } = usePermission();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [publishOpen, setPublishOpen] = useState(false);
  const [confirmRetire, setConfirmRetire] = useState(false);
  const [description, setDescription] = useState('');
  const [instructions, setInstructions] = useState('');
  const [references, setReferences] = useState<SkillReference[]>([]);
  const [toolIds, setToolIds] = useState<string[]>([]);
  const [makeDefault, setMakeDefault] = useState(true);
  const picker = usePickerTools();

  const skill = useQuery({ queryKey: skillKeys.detail(skillId), queryFn: () => getSkill(skillId) });
  const versions = useQuery({
    queryKey: [...skillKeys.detail(skillId), 'versions'],
    queryFn: () => listSkillVersions(skillId),
  });
  const tools = useQuery({
    queryKey: [...agentKeys.all, 'tools', 'all'],
    queryFn: listAllTools,
    staleTime: 60000,
  });
  const toolName = (id: string) => tools.data?.find((x) => x.id === id)?.name ?? id;

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: skillKeys.detail(skillId) });
    void queryClient.invalidateQueries({ queryKey: skillKeys.lists() });
  };
  const publish = useMutation({
    mutationFn: async () => {
      const version = await publishSkillVersion(skillId, {
        description: description.trim(),
        instructions,
        references,
        requestedToolIds: toolIds,
      });
      // The new version becomes the default unless the publisher cleared the box.
      if (makeDefault) await updateSkill(skillId, { defaultVersion: version.version });
      return version;
    },
    onSuccess: () => {
      setPublishOpen(false);
      refresh();
    },
  });
  const patch = useMutation({
    mutationFn: (body: { defaultVersion: string }) => updateSkill(skillId, body),
    onSuccess: refresh,
  });
  const exporting = useMutation({
    mutationFn: (version: string) => exportSkillVersion(skillId, version),
    onSuccess: (exported) => {
      const name = skill.data?.name ?? 'skill';
      download(`${name}-SKILL.md`, exported.skillMd);
      for (const ref of exported.references) {
        download(`${name}-${ref.path.replace(/\//g, '-')}`, ref.content);
      }
    },
  });
  const removed = useItemAssignments('skill', skillId, confirmRetire);
  const retire = useMutation({
    mutationFn: () => retireSkill(skillId),
    onSuccess: () => navigate({ to: '/workflows/skills' }),
  });

  if (skill.isLoading || !skill.data) {
    return (
      <div className="flex justify-center py-12">
        {skill.isError ? (
          <p role="alert">{errorText(skill.error, t('REGISTRY.LOAD_FAILED'))}</p>
        ) : (
          <Spinner size="lg" />
        )}
      </div>
    );
  }

  const s = skill.data;
  const readOnly = s.ownerScope === 'platform' || s.status === 'retired';
  const current = versions.data?.find((v) => v.version === s.defaultVersion) ?? versions.data?.[0];
  const canAssign =
    s.ownerScope === 'platform'
      ? can('manage', 'PlatformAgent')
      : can('manage', 'Agent') || can('manage', 'PlatformAgent');

  const openPublish = () => {
    setDescription(current?.description ?? s.description ?? '');
    setInstructions(current?.instructions ?? '');
    setReferences(current?.references ?? []);
    setToolIds(current?.requestedToolIds ?? []);
    setMakeDefault(true);
    setPublishOpen(true);
  };

  return (
    <div className="flex flex-col h-full p-6 gap-4">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <div>
          <h1 className="text-xl font-semibold text-text font-mono">{s.name}</h1>
          {s.description && <p className="text-sm text-text-secondary">{s.description}</p>}
          <p className="text-xs text-text-tertiary">
            {s.ownerScope} · {s.status} · {s.defaultVersion ?? t('REGISTRY.NO_VERSION')}
          </p>
        </div>
        <div className="flex gap-2">
          {current && (
            <Button
              variant="secondary"
              isDisabled={exporting.isPending}
              onPress={() => exporting.mutate(current.version)}
            >
              {t('REGISTRY.EXPORT')}
            </Button>
          )}
          {!readOnly && (
            <>
              <Button variant="primary" onPress={openPublish}>
                {t('REGISTRY.PUBLISH_VERSION')}
              </Button>
              <Button
                variant="secondary"
                className="text-danger border-danger/30 hover:bg-danger/10"
                onPress={() => setConfirmRetire(true)}
              >
                {t('REGISTRY.RETIRE')}
              </Button>
            </>
          )}
        </div>
      </div>

      {(patch.isError || retire.isError || exporting.isError) && (
        <p className="text-sm text-danger" role="alert">
          {errorText(patch.error ?? retire.error ?? exporting.error, t('REGISTRY.FAILED'))}
        </p>
      )}

      {current && <VersionDetails version={current} toolName={toolName} />}

      <section>
        <h2 className="mb-2 font-medium text-text">{t('REGISTRY.VERSIONS')}</h2>
        {versions.isLoading ? (
          <Spinner size="md" />
        ) : (versions.data ?? []).length === 0 ? (
          <p className="text-sm text-text-secondary">{t('REGISTRY.NO_VERSIONS')}</p>
        ) : (
          <ul className="flex flex-col gap-1">
            {(versions.data ?? []).map((v) => (
              <li key={v.version} className="flex items-center gap-3 text-sm">
                <span className="font-mono">{v.version}</span>
                <span className="truncate text-xs text-text-tertiary">{v.description}</span>
                {v.version === s.defaultVersion ? (
                  <span className="text-xs text-success">{t('REGISTRY.DEFAULT_BADGE')}</span>
                ) : (
                  !readOnly && (
                    <Button
                      size="sm"
                      variant="secondary"
                      isDisabled={patch.isPending}
                      onPress={() => patch.mutate({ defaultVersion: v.version })}
                    >
                      {t('REGISTRY.MAKE_DEFAULT')}
                    </Button>
                  )
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      {s.status !== 'retired' && (
        <section>
          <h2 className="mb-2 font-medium text-text">{t('REGISTRY.ASSIGNMENTS')}</h2>
          <ItemAssignments
            itemType="skill"
            itemId={s.id}
            ownerScope={s.ownerScope}
            canManage={canAssign}
            texts={{
              personal: t('REGISTRY.ASSIGN_PERSONAL'),
              help: t('REGISTRY.ASSIGN_HELP'),
              forbidden: t('REGISTRY.ASSIGN_FORBIDDEN'),
            }}
          />
        </section>
      )}

      <Dialog
        isOpen={publishOpen}
        onClose={() => setPublishOpen(false)}
        size="lg"
        aria-label={t('REGISTRY.PUBLISH_MODAL_TITLE')}
      >
        <div className="space-y-4">
          <h2 className="text-lg font-semibold text-text">{t('REGISTRY.PUBLISH_MODAL_TITLE')}</h2>
          <TextArea
            label={t('REGISTRY.DESCRIPTION')}
            value={description}
            onChange={(d) => setDescription(d.slice(0, SKILL_DESCRIPTION_MAX))}
            placeholder={t('REGISTRY.DESCRIPTION_PLACEHOLDER')}
            rows={2}
          />
          <p className="text-xs text-text-tertiary">{t('REGISTRY.DESCRIPTION_HELP')}</p>
          <TextArea
            label={t('REGISTRY.PUBLISH_INSTRUCTIONS')}
            value={instructions}
            onChange={setInstructions}
            placeholder={t('REGISTRY.PUBLISH_INSTRUCTIONS_PLACEHOLDER')}
            rows={8}
          />
          {references.length > 0 && (
            <div>
              <h3 className="text-sm font-medium text-text">{t('REGISTRY.REFERENCES')}</h3>
              <ul className="flex flex-col gap-1">
                {references.map((r) => (
                  <li key={r.path} className="flex items-center justify-between gap-2 text-sm">
                    <span className="font-mono">{r.path}</span>
                    <Button
                      size="sm"
                      variant="ghost"
                      onPress={() => setReferences((rs) => rs.filter((x) => x.path !== r.path))}
                    >
                      {t('REGISTRY.REMOVE_REFERENCE')}
                    </Button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          <ToolPicker
            label={t('REGISTRY.REQUESTED_TOOLS')}
            tools={picker.tools}
            servers={picker.servers}
            value={toolIds}
            onChange={setToolIds}
          />
          <Checkbox isSelected={makeDefault} onChange={setMakeDefault}>
            {t('REGISTRY.MAKE_DEFAULT_ON_PUBLISH')}
          </Checkbox>
        </div>
        <div className="flex gap-2 justify-end mt-6">
          <Button variant="secondary" onPress={() => setPublishOpen(false)}>
            {t('REGISTRY.CANCEL')}
          </Button>
          <Button
            variant="primary"
            isDisabled={!description.trim() || !instructions.trim() || publish.isPending}
            onPress={() => publish.mutate()}
          >
            {publish.isPending ? t('REGISTRY.PUBLISHING') : t('REGISTRY.PUBLISH_ACTION')}
          </Button>
        </div>
        {publish.isError && (
          <p className="text-sm text-danger mt-3" role="alert">
            {errorText(publish.error, t('REGISTRY.PUBLISH_FAILED'))}
          </p>
        )}
      </Dialog>

      <Dialog
        isOpen={confirmRetire}
        onClose={() => setConfirmRetire(false)}
        aria-label={t('REGISTRY.RETIRE')}
      >
        <h2 className="text-lg font-semibold text-text">{t('REGISTRY.RETIRE')}</h2>
        <p className="mt-2 text-sm text-text-secondary">{t('REGISTRY.CONFIRM_RETIRE_BODY')}</p>
        {(removed.data?.length ?? 0) > 0 && (
          <p className="mt-2 text-sm text-warning">
            {t('REGISTRY.RETIRE_REMOVES_ASSIGNMENTS', { count: removed.data?.length ?? 0 })}
          </p>
        )}
        <div className="flex gap-2 justify-end mt-6">
          <Button variant="secondary" onPress={() => setConfirmRetire(false)}>
            {t('REGISTRY.CANCEL')}
          </Button>
          <Button variant="primary" isDisabled={retire.isPending} onPress={() => retire.mutate()}>
            {t('REGISTRY.RETIRE')}
          </Button>
        </div>
      </Dialog>
    </div>
  );
}

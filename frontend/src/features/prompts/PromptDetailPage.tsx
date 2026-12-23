/**
 * Prompt page: header with the name, prompt-type chip, label chips and
 * actions; tabs Editor | Versions | Usage. The Editor tab holds the draft editor and
 * the playground; Versions the published versions, labels and diffs; Usage the
 * rollups and execution log. Source (export / import) is a dialog off the header.
 *
 */

import { useCallback, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import { Archive, ArchiveRestore, ArrowLeft, FileCode2, Pencil } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  Button,
  Chip,
  Spinner,
  Tab,
  TabList,
  TabPanel,
  Tabs,
  toast,
} from '@/shared/components/ui/primitives';
import { PageHeader } from '@/shared/components/layout';
import { ActorLabel } from '@/shared/components/ui/ActorLabel';
// Version currency: a prompt this tenant imported from a
// template is subject to the same "a newer version exists" question a pipeline is,
// and it was only ever answered on the pipeline surfaces. Same bulk endpoint and the
// same shared chip — the point of both being shared is that no surface drifts.
import {
  updateAvailabilityKeyOf,
  useTemplateUpdateAvailability,
} from '@/features/templates/api/updateAvailability';
import { UpdateAvailableChip } from '@/features/templates/components/TemplateUpdateAvailabilityChip';
import { useArchivePrompt, usePrompt, useRestorePrompt, useUpdatePrompt } from './api';
import { usePromptPermissions } from './hooks/usePromptPermissions';
import { formatDateTime } from './utils/format';
import type { UpdatePromptInput } from './types';
import { EditorTab } from './components/EditorTab';
import { UsageTab } from './components/UsageTab';
import { VersionsTab } from './components/VersionsTab';
import { SourceDialog } from './components/SourceDialog';
import { EditMetadataDialog } from './components/EditMetadataDialog';
import { ArchivePromptDialog } from './components/ArchivePromptDialog';

interface PromptDetailPageProps {
  promptId: string;
}

export function PromptDetailPage({ promptId }: PromptDetailPageProps) {
  const { t } = useI18n(['prompts', 'common']);
  const navigate = useNavigate();
  const { canEdit, canDelete } = usePromptPermissions();

  const { data: prompt, isLoading, error } = usePrompt(promptId);
  const updateMutation = useUpdatePrompt();
  const archiveMutation = useArchivePrompt();
  const restoreMutation = useRestorePrompt();

  // One reference, the same call the pipelines list makes for a whole page. The chip
  // renders nothing at all unless the server says `update_available`, so a
  // hand-authored prompt — which has no lineage — costs one cheap answer and shows
  // no placeholder (AR30: no consumer keeps a flag of its own).
  const currencyRef = { destination: 'prompts', runtimeResourceId: promptId };
  const { data: currencyByRef } = useTemplateUpdateAvailability(promptId ? [currencyRef] : []);
  const currencyItem = currencyByRef?.[updateAvailabilityKeyOf(currencyRef)];

  const [showEdit, setShowEdit] = useState(false);
  const [showArchive, setShowArchive] = useState(false);
  const [showSource, setShowSource] = useState(false);

  const handleBack = useCallback(() => {
    navigate({ to: '/workflows/prompts' as string });
  }, [navigate]);

  const handleEditSubmit = useCallback(
    (input: UpdatePromptInput) => {
      updateMutation.mutate(
        { id: promptId, data: input },
        {
          onSuccess: () => {
            setShowEdit(false);
            toast.success(t('TOAST.UPDATE_SUCCESS'));
          },
          onError: () => toast.error(t('TOAST.UPDATE_FAILED')),
        }
      );
    },
    [updateMutation, promptId, t]
  );

  const handleArchive = useCallback(() => {
    archiveMutation.mutate(promptId, {
      onSuccess: () => {
        setShowArchive(false);
        toast.success(t('TOAST.ARCHIVE_SUCCESS'));
      },
      onError: () => toast.error(t('TOAST.ARCHIVE_FAILED')),
    });
  }, [archiveMutation, promptId, t]);

  const handleRestore = useCallback(() => {
    restoreMutation.mutate(promptId, {
      onSuccess: () => toast.success(t('TOAST.RESTORE_SUCCESS')),
      onError: () => toast.error(t('TOAST.RESTORE_FAILED')),
    });
  }, [restoreMutation, promptId, t]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" />
      </div>
    );
  }

  if (error || !prompt) {
    return (
      <div className="text-center py-24">
        <p className="text-lg text-danger">
          {error ? t('ERRORS.DETAIL_LOAD_FAILED') : t('DETAIL.NOT_FOUND')}
        </p>
        <Button variant="ghost" onPress={handleBack} className="mt-4">
          <ArrowLeft className="w-4 h-4 mr-1.5" />
          {t('ACTIONS.BACK')}
        </Button>
      </div>
    );
  }

  const isArchived = prompt.status === 'archived';

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6 p-6"
    >
      <PageHeader
        // A NAMED parent link, not a bare "back" arrow: this is a real nested route,
        // so the parent has both a name and a URL, and "Prompts" says where you go
        // where "Back" only says that you can. It also removes the `ml-12` indents
        // the description and meta row needed to clear the old icon button.
        //
        // Not a breadcrumb trail: the hierarchy is two deep, so a trail's last crumb
        // would repeat the title directly beneath it — which is what it did on the
        // first attempt, duplicating the prompt name on screen and in the reading
        // order. Trails start earning their keep at three levels.
        back={{ label: t('CATALOG.TITLE'), to: '/workflows/prompts' }}
        title={prompt.name}
        description={prompt.description || undefined}
        badge={
          <>
            <Chip size="sm" className="bg-status-info-bg text-status-info-text">
              {t(`PROMPT_TYPE.${prompt.promptType.toUpperCase()}`)}
            </Chip>
            {isArchived && (
              <Chip size="sm" className="bg-surface text-text-secondary">
                {t('STATUS.ARCHIVED')}
              </Chip>
            )}
            {prompt.latestVersion ? (
              <Chip size="sm" className="bg-primary/15 text-primary font-mono">
                {t('CATALOG.VERSION_SHORT', { version: prompt.latestVersion })}
              </Chip>
            ) : (
              <Chip size="sm" className="bg-surface text-text-secondary">
                {t('CATALOG.UNVERSIONED')}
              </Chip>
            )}
            {Object.entries(prompt.labels ?? {})
              .filter(([label]) => label !== 'latest')
              .map(([label, version]) => (
                <Chip
                  key={label}
                  size="sm"
                  className="bg-status-success-bg text-status-success-text"
                  title={version}
                >
                  {label} → {version}
                </Chip>
              ))}
            {/* Only when the source template has a newer version this tenant may
                see. Carries the click-through to the source entry; there is no
                update control, because acting on a newer version is a fresh import
                until the upgrade planner ships (AR31). */}
            <UpdateAvailableChip surface="detail" item={currencyItem} />
          </>
        }
        actions={
          <>
            <Button
              variant="secondary"
              size="sm"
              onPress={() => setShowSource(true)}
              data-testid="prompt-source"
            >
              <FileCode2 className="w-4 h-4 mr-1.5" />
              {t('SOURCE.OPEN')}
            </Button>
            {canEdit ? (
              <Button variant="ghost" size="sm" onPress={() => setShowEdit(true)}>
                <Pencil className="w-4 h-4 mr-1.5" />
                {t('DETAIL.EDIT_METADATA')}
              </Button>
            ) : null}
            {canDelete && !isArchived ? (
              <Button
                variant="ghost"
                size="sm"
                onPress={() => setShowArchive(true)}
                className="text-status-error-text"
              >
                <Archive className="w-4 h-4 mr-1.5" />
                {t('ACTIONS.ARCHIVE')}
              </Button>
            ) : null}
            {canDelete && isArchived ? (
              <Button
                variant="ghost"
                size="sm"
                onPress={handleRestore}
                isPending={restoreMutation.isPending}
              >
                <ArchiveRestore className="w-4 h-4 mr-1.5" />
                {t('ACTIONS.RESTORE')}
              </Button>
            ) : null}
          </>
        }
      />

      <div className="flex flex-wrap gap-4 text-xs text-text-secondary">
        {prompt.slug ? (
          <span>
            {t('DETAIL.SLUG')}{' '}
            {/* The stable reference a workflow binds (`prompt.promptId` accepts it);
                shown as code so it reads as an identifier, not a title. */}
            <code className="rounded bg-surface-variant px-1 text-text" data-testid="prompt-slug">
              {prompt.slug}
            </code>
          </span>
        ) : null}
        <span>
          {t('DETAIL.OWNER')} {/* A Cognito sub rendered verbatim where a person's name belongs. */}
          <ActorLabel
            actorId={prompt.owner}
            unresolvedLabel={t('OWNER_OTHER')}
            className="text-text"
          />
        </span>
        <span>
          {t('DETAIL.UPDATED')}{' '}
          <span className="text-text">{formatDateTime(prompt.updatedAt)}</span>
        </span>
      </div>

      {isArchived ? (
        <div className="rounded-lg bg-status-warning-bg px-4 py-2 text-sm text-status-warning-text">
          {t('DETAIL.ARCHIVED_BANNER')}
        </div>
      ) : null}

      <Tabs defaultSelectedKey="editor">
        <TabList aria-label={t('DETAIL.TABS')}>
          <Tab id="editor">{t('DETAIL.TAB_EDITOR')}</Tab>
          <Tab id="versions">{t('DETAIL.TAB_VERSIONS')}</Tab>
          <Tab id="usage">{t('DETAIL.TAB_USAGE')}</Tab>
        </TabList>
        <TabPanel id="editor">
          <EditorTab prompt={prompt} />
        </TabPanel>
        <TabPanel id="versions">
          <VersionsTab prompt={prompt} />
        </TabPanel>
        <TabPanel id="usage">
          <UsageTab promptId={promptId} />
        </TabPanel>
      </Tabs>

      {showEdit ? (
        <EditMetadataDialog
          isPending={updateMutation.isPending}
          prompt={prompt}
          onClose={() => setShowEdit(false)}
          onSubmit={handleEditSubmit}
        />
      ) : null}
      <ArchivePromptDialog
        isOpen={showArchive}
        isPending={archiveMutation.isPending}
        promptName={prompt.name}
        onClose={() => setShowArchive(false)}
        onConfirm={handleArchive}
      />
      {showSource ? (
        <SourceDialog promptId={promptId} slug={prompt.slug} onClose={() => setShowSource(false)} />
      ) : null}
    </motion.div>
  );
}

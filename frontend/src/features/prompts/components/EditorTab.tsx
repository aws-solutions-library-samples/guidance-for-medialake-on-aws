/**
 * The Editor tab: left, the body (or definitions) with the Variables
 * list and the collapsed Output and Settings sections; right, the playground running
 * the draft. Save writes the whole draft and shows the server's validation; Publish
 * opens the preview dialog. Edits are guarded against navigation while dirty.
 */

import { useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { useTenantPolicy } from '@/features/config';
import { useDraft, usePublishVersion, useSaveDraft } from '../api';
import { useDraftDirtyGuard } from '../hooks/useDraftDirtyGuard';
import { usePromptPermissions } from '../hooks/usePromptPermissions';
import { referencedNames } from '../utils/template';
import {
  emptyContent,
  type DraftValidation,
  type Prompt,
  type PromptContent,
  type PublishInput,
  type VariableType,
} from '../types';
import { BodyEditor } from './editor/BodyEditor';
import { VariablesList, newVariable } from './editor/VariablesList';
import { OutputSettingsSections } from './editor/OutputSettingsSections';
import { SegmentationEditor } from './editor/SegmentationEditor';
import { Playground } from './playground/Playground';
import { PublishVersionDialog } from './PublishVersionDialog';

interface EditorTabProps {
  prompt: Prompt;
}

function contentOf(
  draft: PromptContent | undefined,
  promptType: Prompt['promptType']
): PromptContent {
  if (!draft) return emptyContent(promptType);
  const content: Partial<PromptContent> = {
    promptType: draft.promptType,
    variables: draft.variables,
    cache: draft.cache,
    recommended: draft.recommended,
    body: draft.body,
    produces: draft.produces,
    output: draft.output,
    timeSource: draft.timeSource,
    instructions: draft.instructions,
    segmentDuration: draft.segmentDuration,
    definitions: draft.definitions,
  };
  return { ...emptyContent(promptType), ...content };
}

export function EditorTab({ prompt }: EditorTabProps) {
  const { t } = useI18n(['prompts', 'common']);
  const { canEdit, canPublish } = usePromptPermissions();
  const { data: draft, isLoading } = useDraft(prompt.promptId);
  const save = useSaveDraft(prompt.promptId);
  const publish = usePublishVersion(prompt.promptId);
  const { data: policy } = useTenantPolicy();

  // `edits` is null until the author changes something; the saved content is derived
  // from the draft query, so a save (which refreshes the query) needs no effect.
  const [edits, setEdits] = useState<PromptContent | null>(null);
  const [validation, setValidation] = useState<DraftValidation | null>(null);
  const [showPublish, setShowPublish] = useState(false);
  const saved = useMemo(
    () => (draft ? contentOf(draft, prompt.promptType) : null),
    [draft, prompt.promptType]
  );
  const content = edits ?? saved;
  const setContent = (update: (c: PromptContent | null) => PromptContent | null) =>
    setEdits((e) => update(e ?? saved));

  const dirty = useMemo(
    () => Boolean(content && saved && JSON.stringify(content) !== JSON.stringify(saved)),
    [content, saved]
  );
  useDraftDirtyGuard(dirty);

  const enabledLibraryTypes = useMemo<VariableType[]>(() => {
    const flags = policy?.featureFlags;
    const out: VariableType[] = [];
    if (flags?.voiceLibrary) out.push('voice');
    if (flags?.characterLibrary) out.push('character');
    if (flags?.styleLibrary) out.push('style');
    return out;
  }, [policy]);

  const patch = (p: Partial<PromptContent>) => setContent((c) => (c ? { ...c, ...p } : c));
  const declare = (name: string, type: VariableType) =>
    setContent((c) =>
      c && !c.variables.some((v) => v.name === name)
        ? { ...c, variables: [...c.variables, newVariable(name, type)] }
        : c
    );

  const handleSave = () => {
    if (!content) return;
    save.mutate(content, {
      onSuccess: (result) => {
        setValidation(result.validation);
        setEdits(null);
        toast.success(result.validation.valid ? t('DRAFT.SAVED') : t('DRAFT.SAVED_WITH_ERRORS'));
      },
      onError: (e) => toast.error(e instanceof Error ? e.message : t('DRAFT.SAVE_FAILED')),
    });
  };

  const handlePublish = (input: PublishInput) => {
    publish.mutate(input, {
      onSuccess: (version) => {
        setShowPublish(false);
        toast.success(t('VERSIONS.PUBLISHED', { version: version.version }));
      },
      onError: (e) => toast.error(e instanceof Error ? e.message : t('VERSIONS.PUBLISH_FAILED')),
    });
  };

  if (isLoading || !content) {
    return (
      <div className="flex justify-center py-12">
        <Spinner size="lg" />
      </div>
    );
  }

  const referenced = referencedNames(
    content.promptType === 'segmentation'
      ? (content.instructions ?? '') + content.definitions.map((d) => d.description).join('\n')
      : content.body
  );
  const readOnly = !canEdit || prompt.archived;

  return (
    <div
      className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]"
      data-testid="prompt-editor"
    >
      <div className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="text-sm text-text-secondary">
            {dirty
              ? t('DRAFT.UNSAVED')
              : draft?.updatedAt
                ? t('DRAFT.LAST_SAVED', { at: new Date(draft.updatedAt).toLocaleString() })
                : null}
          </div>
          {!readOnly && (
            <div className="flex gap-2">
              <Button
                variant="secondary"
                size="sm"
                onPress={handleSave}
                isDisabled={!dirty || save.isPending}
                isPending={save.isPending}
                data-testid="draft-save"
              >
                {t('DRAFT.SAVE')}
              </Button>
              {canPublish && (
                <Button
                  variant="primary"
                  size="sm"
                  onPress={() => setShowPublish(true)}
                  isDisabled={dirty || save.isPending}
                  data-testid="draft-publish"
                >
                  {t('VERSIONS.PUBLISH')}
                </Button>
              )}
            </div>
          )}
        </div>

        {validation && (validation.errors.length > 0 || validation.warnings.length > 0) && (
          <ul
            className="rounded-lg border border-border bg-surface p-3 text-sm"
            data-testid="draft-validation"
          >
            {validation.errors.map((issue, i) => (
              <li key={`e${i}`} className="text-status-error-text">
                {issue.field ? `${issue.field}: ` : ''}
                {issue.message}
              </li>
            ))}
            {validation.warnings.map((issue, i) => (
              <li key={`w${i}`} className="text-status-warning-text">
                {issue.field ? `${issue.field}: ` : ''}
                {issue.message}
              </li>
            ))}
          </ul>
        )}

        <Surface variant="card" className="p-4">
          {content.promptType === 'segmentation' ? (
            <SegmentationEditor
              content={content}
              onChange={patch}
              onDeclareVariable={declare}
              readOnly={readOnly}
            />
          ) : (
            <BodyEditor
              label={t('EDITOR.BODY')}
              value={content.body}
              onChange={(body) => patch({ body })}
              variables={content.variables}
              onDeclareVariable={declare}
              readOnly={readOnly}
              data-testid="prompt-body"
            />
          )}
        </Surface>

        <Surface variant="card" className="p-4">
          <h3 className="mb-3 text-sm font-semibold text-text">{t('VARIABLES.TITLE')}</h3>
          <VariablesList
            variables={content.variables}
            onChange={(variables) => patch({ variables })}
            referenced={referenced}
            readOnly={readOnly}
            enabledLibraryTypes={enabledLibraryTypes}
          />
        </Surface>

        <OutputSettingsSections content={content} onChange={patch} readOnly={readOnly} />
      </div>

      <Surface variant="card" className="p-4 xl:sticky xl:top-4 xl:self-start">
        <h3 className="mb-3 text-sm font-semibold text-text">{t('PLAYGROUND.TITLE')}</h3>
        <Playground
          promptId={prompt.promptId}
          content={saved ?? content}
          target={{ draft: true }}
          dirty={dirty}
        />
      </Surface>

      {showPublish && (
        <PublishVersionDialog
          promptId={prompt.promptId}
          isPending={publish.isPending}
          onClose={() => setShowPublish(false)}
          onConfirm={handlePublish}
        />
      )}
    </div>
  );
}

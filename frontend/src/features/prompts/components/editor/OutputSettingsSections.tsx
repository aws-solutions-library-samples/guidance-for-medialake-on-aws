/**
 * The collapsed Output and Settings sections of the editor.
 *
 * `produces` decides what is shown: an output schema only for `json`; `temperature`
 * and `maxTokens` for text and json; `negativePrompt`, `aspectRatio`, `count`,
 * `seed`, `guidance` for image and video; `duration` and `generateAudio` for video;
 * `duration`, `voiceSettings`, `language` for audio. The recommended model is an
 * alias (preferred) or a provider model id.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import {
  Accordion,
  AccordionItem,
  Checkbox,
  Input,
  Select,
  SelectItem,
  TextArea,
} from '@/shared/components/ui/primitives';
import { useSelectable } from '@/features/ai/models/api/aliasHooks';
import type { Capability } from '@/features/ai/models/types';
import { toPrettyJson } from '../../utils/diff';
import type { Produces, PromptContent, PromptSettings } from '../../types';

const PRODUCES: Produces[] = ['text', 'json', 'image', 'video', 'audio'];

/** Which capability a `produces` needs from a model (for the recommended picker). */
export function capabilityFor(
  produces: Produces,
  promptType: PromptContent['promptType']
): Capability {
  if (promptType === 'segmentation') return 'video';
  if (produces === 'image') return 'image';
  if (produces === 'video') return 'video';
  if (produces === 'audio') return 'audio';
  return 'chat';
}

const SETTINGS_BY_PRODUCES: Record<Produces, (keyof PromptSettings)[]> = {
  text: ['temperature', 'maxTokens', 'reasoningEffort'],
  json: ['temperature', 'maxTokens', 'reasoningEffort'],
  image: [
    'negativePrompt',
    'aspectRatio',
    'resolution',
    'count',
    'seed',
    'guidance',
    'enhancePrompt',
    'outputFormat',
  ],
  video: [
    'negativePrompt',
    'aspectRatio',
    'resolution',
    'duration',
    'seed',
    'guidance',
    'generateAudio',
    'enhancePrompt',
  ],
  audio: ['duration', 'language', 'outputFormat', 'seed', 'negativePrompt'],
};

const NUMBER_SETTINGS: (keyof PromptSettings)[] = [
  'temperature',
  'maxTokens',
  'duration',
  'count',
  'seed',
  'guidance',
];
const BOOLEAN_SETTINGS: (keyof PromptSettings)[] = ['generateAudio', 'enhancePrompt'];

export interface OutputSettingsSectionsProps {
  content: PromptContent;
  onChange: (patch: Partial<PromptContent>) => void;
  readOnly?: boolean;
}

export function OutputSettingsSections({
  content,
  onChange,
  readOnly,
}: OutputSettingsSectionsProps) {
  const { t } = useI18n(['prompts']);
  const settings = content.recommended?.settings ?? {};
  const model = content.recommended?.model ?? null;
  const capability = capabilityFor(content.produces, content.promptType);
  const { data: selectable } = useSelectable(capability);

  const modelItems = useMemo(() => {
    const items: { id: string; label: string }[] = [{ id: '', label: t('SETTINGS.NO_MODEL') }];
    for (const item of selectable ?? []) {
      if (item.kind === 'alias')
        items.push({
          id: `alias:${item.aliasId}`,
          label: `${item.displayName} (${t('SETTINGS.ALIAS')})`,
        });
      else
        items.push({
          id: `model:${item.providerId}:${item.providerModelId}`,
          label: item.displayName,
        });
    }
    return items;
  }, [selectable, t]);
  const selectedModel = model?.alias
    ? `alias:${model.alias}`
    : model?.modelId
      ? `model:${model.providerId}:${model.modelId}`
      : '';

  const setSettings = (patch: Partial<PromptSettings>) =>
    onChange({ recommended: { model, settings: { ...settings, ...patch } } });
  const setModel = (key: string) => {
    let next: PromptContent['recommended'] = { model: null, settings };
    if (key.startsWith('alias:')) next = { model: { alias: key.slice(6) }, settings };
    else if (key.startsWith('model:')) {
      const [, providerId, ...rest] = key.split(':');
      next = { model: { providerId, modelId: rest.join(':') }, settings };
    }
    onChange({ recommended: next });
  };

  const schemaText = content.output?.schema ? toPrettyJson(content.output.schema) : '';
  const fields = SETTINGS_BY_PRODUCES[content.produces];

  return (
    <Accordion allowsMultipleExpanded>
      <AccordionItem id="output" title={t('OUTPUT.TITLE')}>
        <div className="flex flex-col gap-3 p-3">
          <Select
            label={t('OUTPUT.PRODUCES')}
            items={PRODUCES.map((id) => ({ id }))}
            selectedKey={content.produces}
            isDisabled={readOnly || content.promptType === 'segmentation'}
            onSelectionChange={(key) =>
              key &&
              onChange({ produces: key as Produces, ...(key !== 'json' ? { output: null } : {}) })
            }
          >
            {(item) => (
              <SelectItem id={item.id}>{t(`PRODUCES.${item.id.toUpperCase()}`)}</SelectItem>
            )}
          </Select>
          {content.produces === 'json' && content.promptType === 'standard' && (
            <>
              <TextArea
                label={t('OUTPUT.SCHEMA')}
                rows={8}
                isDisabled={readOnly}
                textAreaClassName="font-mono text-xs"
                value={schemaText}
                onChange={(text) => {
                  if (!text.trim())
                    return onChange({
                      output: { ...(content.output ?? { strict: false }), schema: null },
                    });
                  try {
                    const schema = JSON.parse(text) as Record<string, unknown>;
                    onChange({
                      output: { ...(content.output ?? { strict: false }), schema, block: null },
                    });
                  } catch {
                    // Keep typing; the server validates on save.
                  }
                }}
              />
              <p className="text-xs text-text-secondary">{t('OUTPUT.SCHEMA_HELP')}</p>
              <Checkbox
                isSelected={content.output?.strict ?? false}
                isDisabled={readOnly}
                onChange={(strict) =>
                  onChange({ output: { ...(content.output ?? { schema: null }), strict } })
                }
              >
                {t('OUTPUT.STRICT')}
              </Checkbox>
              <p className="text-xs text-text-secondary">{t('OUTPUT.STRICT_HELP')}</p>
            </>
          )}
        </div>
      </AccordionItem>
      <AccordionItem id="settings" title={t('SETTINGS.TITLE')}>
        <div className="flex flex-col gap-3 p-3">
          <Select
            label={t('SETTINGS.RECOMMENDED_MODEL')}
            items={modelItems}
            selectedKey={selectedModel}
            isDisabled={readOnly}
            onSelectionChange={(key) => setModel(String(key ?? ''))}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
          <p className="text-xs text-text-secondary">{t('SETTINGS.RECOMMENDED_HELP')}</p>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {fields.map((field) => {
              const value = settings[field];
              if (BOOLEAN_SETTINGS.includes(field)) {
                return (
                  <Checkbox
                    key={field}
                    isSelected={Boolean(value)}
                    isDisabled={readOnly}
                    onChange={(v) => setSettings({ [field]: v })}
                  >
                    {t(`SETTING.${field.toUpperCase()}`)}
                  </Checkbox>
                );
              }
              if (field === 'negativePrompt') {
                return (
                  <TextArea
                    key={field}
                    label={t('SETTING.NEGATIVEPROMPT')}
                    rows={2}
                    isDisabled={readOnly}
                    value={(value as string | null) ?? ''}
                    onChange={(v) => setSettings({ negativePrompt: v || null })}
                    className="md:col-span-2"
                  />
                );
              }
              const isNumber = NUMBER_SETTINGS.includes(field);
              return (
                <Input
                  key={field}
                  label={t(`SETTING.${field.toUpperCase()}`)}
                  type={isNumber ? 'number' : 'text'}
                  size="sm"
                  isDisabled={readOnly}
                  value={value === null || value === undefined ? '' : String(value)}
                  onChange={(v) =>
                    setSettings({ [field]: v === '' ? null : isNumber ? Number(v) : v })
                  }
                />
              );
            })}
          </div>
          <Checkbox
            isSelected={content.cache === 'auto'}
            isDisabled={readOnly}
            onChange={(auto) => onChange({ cache: auto ? 'auto' : 'off' })}
          >
            {t('SETTINGS.CACHE_AUTO')}
          </Checkbox>
          <p className="text-xs text-text-secondary">{t('SETTINGS.CACHE_HELP')}</p>
        </div>
      </AccordionItem>
    </Accordion>
  );
}

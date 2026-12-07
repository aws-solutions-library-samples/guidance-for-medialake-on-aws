/**
 * Display names for provider types.
 */

import type { ProviderType } from '../types';

/**
 * The i18n key of each provider type's display name. A `Record` over the whole
 * union, so adding a provider type does not type-check until its label is added.
 */
export const PROVIDER_TYPE_LABEL_KEYS: Record<ProviderType, string> = {
  bedrock: 'AI_MODELS.PROVIDER_TYPES.BEDROCK',
  fireworks: 'AI_MODELS.PROVIDER_TYPES.FIREWORKS',
  fal: 'AI_MODELS.PROVIDER_TYPES.FAL',
  meta: 'AI_MODELS.PROVIDER_TYPES.META',
  twelvelabs: 'AI_MODELS.PROVIDER_TYPES.TWELVELABS',
  higgsfield: 'AI_MODELS.PROVIDER_TYPES.HIGGSFIELD',
  elevenlabs: 'AI_MODELS.PROVIDER_TYPES.ELEVENLABS',
  audioshake: 'AI_MODELS.PROVIDER_TYPES.AUDIOSHAKE',
  huggingface: 'AI_MODELS.PROVIDER_TYPES.HUGGINGFACE',
  'aws-transcribe': 'AI_MODELS.PROVIDER_TYPES.AWS_TRANSCRIBE',
  custom: 'AI_MODELS.PROVIDER_TYPES.CUSTOM',
  internal: 'AI_MODELS.PROVIDER_TYPES.INTERNAL',
};

/**
 * The display name of a provider's type. A type this build does not know (a
 * newer server) shows as its id rather than as nothing.
 */
export function providerTypeLabel(t: (key: string) => string, type: string | undefined): string {
  if (!type) return '';
  const key = (PROVIDER_TYPE_LABEL_KEYS as Partial<Record<string, string>>)[type];
  return key ? t(key) : type;
}

/**
 * The display name of a catalog row's model provider (`providerName`). The built-in
 * self-hosted catalogs wrote `Internal (Vision)`, `Internal (Audio)` and the like; they all
 * read as the platform's own label, whatever the stored value, so a row that has not been
 * synced since the rename shows the same text as one that has.
 */
export function modelProviderLabel(t: (key: string) => string, name: string | undefined): string {
  if (!name) return '';
  return /^internal\b/i.test(name) ? t(PROVIDER_TYPE_LABEL_KEYS.internal) : name;
}

/**
 * A readable model name from a usage or invocation model reference.
 *
 * `internal/huggingface/onnx-community/swin-tiny#default` reads as `onnx-community/swin-tiny`,
 * `bedrock/amazon.nova-lite-v1:0` as `amazon.nova-lite-v1:0`; an alias id stays as it is. The
 * full reference stays available as secondary text.
 */
export function modelDisplayName(modelId: string | undefined, provider?: string): string {
  if (!modelId) return '';
  let name = modelId;
  if (provider && name.startsWith(`${provider}/`)) name = name.slice(provider.length + 1);
  if (name.startsWith('huggingface/')) name = name.slice('huggingface/'.length);
  return name.replace(/#default$/, '');
}

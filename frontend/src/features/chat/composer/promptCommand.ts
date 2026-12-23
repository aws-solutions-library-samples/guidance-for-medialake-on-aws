/**
 * The chat composer's prompt command: the pure rules behind
 * `/prompt` and the "Use a prompt" dialog.
 *
 * The assistant decides Apply or Run itself when it calls `use_prompt`
 * (`decide_mode` in the interface agent's `prompt_tools.py`); the
 * dialog shows the same answer ahead of time, so the user knows whether the
 * assistant will follow the prompt or a model will run it, and can force Run.
 * The message sent is plain text: the assistant's `use_prompt` / `run_prompt`
 * tools are runtime-local, so the directive reaches them as the user's words.
 */
import type { PromptContent, PromptVariable } from '@/features/prompts/types';
import { LIBRARY_VARIABLE_TYPES, MEDIA_VARIABLE_TYPES } from '@/features/prompts/types';

export type PromptUseMode = 'apply' | 'run';

export type PromptRunReason =
  'produces_media' | 'segmentation' | 'library' | 'strict_json' | 'media_missing';

/** `/prompt` or `/prompt <search words>`; `null` for any other text. */
export function parseSlashPrompt(text: string): { query: string } | null {
  const match = /^\/prompt(?:\s+(.*))?$/su.exec(text.trim());
  if (!match) return null;
  return { query: (match[1] ?? '').trim() };
}

/** A media value as the Prompt Service and `use_prompt` carry it. */
export interface AssetValue {
  assetId: string;
  title?: string;
}

/** What the composer knows about an asset in the conversation (the Asset Bin). */
export interface ConversationAsset {
  assetId: string;
  title: string;
  /** Asset Bin asset type (`document` is the prompt variable type `file`). */
  type: 'image' | 'video' | 'audio' | 'document' | 'other';
}

function variableAssetType(variable: PromptVariable): ConversationAsset['type'] | null {
  switch (variable.type) {
    case 'image':
    case 'video':
    case 'audio':
      return variable.type;
    case 'file':
      return 'document';
    default:
      return null;
  }
}

/**
 * Pre-fill the media variables from the assets already in the conversation, in
 * bin order, each asset used once, up to the variable's `count.max` (1 when the
 * variable takes a single asset).
 */
export function prefillMediaVariables(
  variables: PromptVariable[],
  assets: ConversationAsset[]
): Record<string, unknown> {
  const values: Record<string, unknown> = {};
  const taken = new Set<string>();
  for (const variable of variables) {
    const type = variableAssetType(variable);
    if (!type) continue;
    const max = Math.max(1, variable.count?.max ?? 1);
    const picked: AssetValue[] = [];
    for (const asset of assets) {
      if (picked.length >= max) break;
      if (asset.type !== type || taken.has(asset.assetId)) continue;
      taken.add(asset.assetId);
      picked.push({ assetId: asset.assetId, title: asset.title });
    }
    if (picked.length === 0) continue;
    values[variable.name] = variable.count && variable.count.max > 1 ? picked : picked[0];
  }
  return values;
}

function hasMediaValue(value: unknown): boolean {
  if (Array.isArray(value)) return value.some(hasMediaValue);
  return Boolean(value && typeof value === 'object' && 'assetId' in value);
}

/**
 * The default mode: Apply when the prompt is standard, produces text or
 * JSON the assistant can follow (not strict), uses no reference library, and every
 * media variable is already filled from the conversation; otherwise Run. The
 * assistant re-checks its own model's fit when it applies.
 */
export function decideDefaultMode(
  content: Pick<PromptContent, 'promptType' | 'produces' | 'output' | 'variables'>,
  values: Record<string, unknown>
): { mode: PromptUseMode; reason?: PromptRunReason } {
  if (content.promptType === 'segmentation') return { mode: 'run', reason: 'segmentation' };
  if (content.produces !== 'text' && content.produces !== 'json')
    return { mode: 'run', reason: 'produces_media' };
  if (content.variables.some((v) => LIBRARY_VARIABLE_TYPES.includes(v.type)))
    return { mode: 'run', reason: 'library' };
  if (content.produces === 'json' && content.output?.strict)
    return { mode: 'run', reason: 'strict_json' };
  const mediaMissing = content.variables.some(
    (v) => MEDIA_VARIABLE_TYPES.includes(v.type) && !hasMediaValue(values[v.name])
  );
  if (mediaMissing) return { mode: 'run', reason: 'media_missing' };
  return { mode: 'apply' };
}

export interface PromptDirectiveInput {
  slug: string;
  version: string;
  mode: PromptUseMode;
  /** A Models alias or model id; only for Run. */
  model?: string | null;
  variables: Record<string, unknown>;
}

/**
 * The user message that asks the assistant to use the prompt. Variables travel as
 * a JSON block so the assistant hands them to `use_prompt` unchanged (media as
 * `{"assetId": ...}`, which is the shape the tool documents).
 */
export function buildPromptDirective({
  slug,
  version,
  mode,
  model,
  variables,
}: PromptDirectiveInput): string {
  const lines = [`Use the prompt \`${slug}\` (version ${version}) with these variables:`];
  lines.push('```json', JSON.stringify(variables, null, 2), '```');
  if (mode === 'run') {
    lines.push(
      model
        ? `Run it on the model \`${model}\` with run_prompt instead of applying it yourself.`
        : 'Run it on a model with run_prompt instead of applying it yourself.'
    );
  } else {
    lines.push(
      'Apply it yourself with use_prompt when it fits your model; otherwise run it with run_prompt.'
    );
  }
  return lines.join('\n');
}

/**
 * modelCapabilities — what the chosen model allows, applied to the parameters bound to it
 * with `model_capability`.
 *
 * The binding names a sibling `model_reference` parameter and a key of the model's
 * `embeddingCapabilities`. A pinned provider model with a known capability surface
 * restricts the parameter:
 *
 * - a list key (`families`, `scopes`, `segmentationMethods`) keeps only the options the
 *   model offers; an empty list makes the parameter a "Not offered by <model>" fact;
 * - `supportsFused: false` makes the boolean an "Off · Not offered by <model>" fact;
 * - `fixedDimension` makes the number a "<n> · Set by <model>" fact.
 *
 * A model alias, a reference string, an unknown model or a `null` surface restricts
 * nothing: an alias can be re-pointed after the save, and the Models Service still
 * refuses an impossible request at run time. Client only; the server reads none of it.
 */

import type { NodeFieldDescriptor, SelectOption } from '../api/nodeTypes';
import type { EmbeddingCapabilities, SelectableProviderModel } from '@/features/ai/models/types';

type T = (key: string, options?: Record<string, unknown>) => string;

const LIST_KEYS = new Set(['families', 'scopes', 'segmentationMethods']);

/** The provider model a `model_reference` value pins, when the catalog lists it. */
export function pinnedModel(
  value: unknown,
  items: readonly { kind: string }[] | undefined
): SelectableProviderModel | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const ref = value as { kind?: unknown; providerId?: unknown; providerModelId?: unknown };
  if (ref.kind !== 'providerModel') return undefined;
  return (items ?? []).find(
    (i): i is SelectableProviderModel =>
      i.kind === 'providerModel' &&
      (i as SelectableProviderModel).providerId === ref.providerId &&
      (i as SelectableProviderModel).providerModelId === ref.providerModelId
  );
}

export interface CapabilityFact {
  value: string;
  reason: string;
}

export interface CapabilityEffects {
  /** Parameters the model fixes: shown as read-only facts. */
  facts: Map<string, CapabilityFact>;
  /** Parameters whose options the model narrows: the option values it offers. */
  options: Map<string, ReadonlySet<string>>;
}

export function hasCapabilityBindings(parameters: readonly NodeFieldDescriptor[]): boolean {
  return parameters.some((p) => p.modelCapability);
}

export function capabilityEffects(
  parameters: readonly NodeFieldDescriptor[],
  values: Record<string, unknown>,
  items: readonly { kind: string }[] | undefined,
  t: T
): CapabilityEffects {
  const facts = new Map<string, CapabilityFact>();
  const options = new Map<string, ReadonlySet<string>>();
  for (const p of parameters) {
    const binding = p.modelCapability;
    if (!binding) continue;
    const model = pinnedModel(values[binding.field], items);
    const caps: EmbeddingCapabilities | null | undefined = model?.embeddingCapabilities;
    if (!model || !caps) continue;
    const name = model.displayName || model.providerModelId;
    const key = binding.key as keyof EmbeddingCapabilities;
    if (LIST_KEYS.has(binding.key)) {
      const offered = caps[key];
      if (!Array.isArray(offered)) continue;
      if (offered.length === 0) {
        facts.set(p.name, {
          value: t('NODE_PANEL.FIELD.NOT_USED'),
          reason: t('NODE_PANEL.FIELD.NOT_OFFERED_BY', { model: name }),
        });
      } else {
        options.set(p.name, new Set(offered.map(String)));
      }
    } else if (binding.key === 'supportsFused' && caps.supportsFused === false) {
      facts.set(p.name, {
        value: t('NODE_PANEL.FIELD.OFF'),
        reason: t('NODE_PANEL.FIELD.NOT_OFFERED_BY', { model: name }),
      });
    } else if (binding.key === 'fixedDimension' && typeof caps.fixedDimension === 'number') {
      facts.set(p.name, {
        value: new Intl.NumberFormat().format(caps.fixedDimension),
        reason: t('NODE_PANEL.FIELD.SET_BY_MODEL', { model: name }),
      });
    }
  }
  return { facts, options };
}

/** Narrowed lists by source list, kept while the narrowing is the same (N5). */
const narrowed = new WeakMap<object, { signature: string; out: NodeFieldDescriptor[] }>();

/** Parameters with each narrowed option list applied (same objects when nothing narrows). */
export function narrowOptions(
  parameters: NodeFieldDescriptor[],
  options: ReadonlyMap<string, ReadonlySet<string>>
): NodeFieldDescriptor[] {
  if (options.size === 0) return parameters;
  const signature = JSON.stringify([...options].map(([k, v]) => [k, [...v].sort()]));
  const hit = narrowed.get(parameters);
  if (hit?.signature === signature) return hit.out;
  const out = parameters.map((p) => {
    const keep = options.get(p.name);
    const list = (p as { options?: SelectOption[] }).options;
    if (!keep || !list) return p;
    // An option with an empty value ("Model default") always stays.
    return {
      ...p,
      options: list.filter((o) => o.value === '' || keep.has(String(o.value))),
    } as NodeFieldDescriptor;
  });
  narrowed.set(parameters, { signature, out });
  return out;
}

export interface SyncProblem {
  /** The parameter the error shows on (the one the derived line sits under). */
  field: string;
  message: string;
}

/**
 * The sync-modality guard: a derived parameter whose value is `sync`, on a pinned
 * model whose `syncModalities` lacks the value of the field the line sits under.
 */
export function syncProblem(
  parameters: readonly NodeFieldDescriptor[],
  values: Record<string, unknown>,
  derivedValues: ReadonlyMap<string, { value: unknown; shownUnder: string }>,
  items: readonly { kind: string }[] | undefined,
  t: T
): SyncProblem | null {
  const modelParam = parameters.find((p) => p.type === 'model_reference');
  if (!modelParam) return null;
  const model = pinnedModel(values[modelParam.name], items);
  if (!model || !Array.isArray(model.syncModalities)) return null;
  for (const { value, shownUnder } of derivedValues.values()) {
    if (value !== 'sync') continue;
    const modality = values[shownUnder];
    if (typeof modality === 'string' && !model.syncModalities.includes(modality)) {
      const field = parameters.find((p) => p.name === shownUnder);
      const label =
        (field as { options?: SelectOption[] } | undefined)?.options?.find(
          (o) => o.value === modality
        )?.label ?? modality;
      return {
        field: shownUnder,
        message: t('NODE_PANEL.FIELD.SYNC_UNSUPPORTED', { modality: label }),
      };
    }
  }
  return null;
}

/**
 * panelText — the words a parameter box shows about a value: the value itself in a
 * default line, the field a condition depends on, and the "Required when" sentence.
 *
 * Manifest text (labels, option labels) is data, so it goes through `manifestAwareT`.
 */

import type { NodeComputeInfo, NodeFieldDescriptor, SelectOption } from '../../api/nodeTypes';
import { manifestAwareT } from '../../utils/manifestText';
import { parseCondition, type Condition } from '../../utils/nodeConditions';
import type { StepComputeChoice } from './panelDraft';

type T = (key: string, opts?: Record<string, unknown>) => string;

const MAX_SHOWN = 40;

function clip(text: string): string {
  return text.length > MAX_SHOWN ? `${text.slice(0, MAX_SHOWN - 1)}…` : text;
}

function options(param: NodeFieldDescriptor): readonly SelectOption[] {
  return (param as { options?: SelectOption[] }).options ?? [];
}

/** A value as one short phrase: an option's label, On or Off, a count, or the text. */
/** A select or multiselect's `optionsSource`, else "" (other field types have none). */
export function sourceOf(param: NodeFieldDescriptor): string {
  const source = (param as { optionsSource?: unknown }).optionsSource;
  return typeof source === 'string' ? source : '';
}

export interface ReadableValueContext {
  /** A step's name from its alias; references read "Step › field". */
  stepLabel?: (alias: string) => string | undefined;
  /** value → label for options a field loads from the API (connectors, pipelines). */
  optionLabels?: ReadonlyMap<string, string>;
}

const REFERENCE = /\{\{\s*nodes\.([A-Za-z0-9_-]+)\.output\.([A-Za-z0-9_.[\]]+?)\s*\}\}/g;

/**
 * A value as a person reads it, for the group summaries and the node card: a
 * reference as "Parse & Validate › asset_id", an id from an API-loaded list as the
 * name the list gives it. Anything else as `formatValue` shows it.
 */
export function readableValue(
  param: NodeFieldDescriptor,
  value: unknown,
  rawT: T,
  context: ReadableValueContext = {}
): string {
  const { stepLabel, optionLabels } = context;
  if (typeof value === 'string' && value.includes('{{')) {
    return clip(
      value.replace(
        REFERENCE,
        (_m, alias: string, path: string) => `${stepLabel?.(alias) ?? alias} › ${path}`
      )
    );
  }
  if (optionLabels && sourceOf(param).startsWith('api:')) {
    const name = (v: unknown) => optionLabels.get(String(v)) ?? String(v);
    if (Array.isArray(value)) return clip(value.map(name).join(', '));
    if (typeof value === 'string' && value) return clip(name(value));
  }
  return formatValue(param, value, rawT);
}

export function formatValue(param: NodeFieldDescriptor, value: unknown, rawT: T): string {
  const t = manifestAwareT(rawT);
  if (value === undefined || value === null || value === '') return rawT('NODE_PANEL.FIELD.EMPTY');
  // An empty list reads as Empty too, not as nothing ("Default:").
  if (Array.isArray(value) && value.length === 0) return rawT('NODE_PANEL.FIELD.EMPTY');
  if (typeof value === 'boolean')
    return rawT(value ? 'NODE_PANEL.FIELD.ON' : 'NODE_PANEL.FIELD.OFF');
  const labelOf = (v: unknown) => {
    const option = options(param).find((o) => o.value === v);
    return option ? t(option.label) : String(v);
  };
  if (Array.isArray(value)) {
    if (value.every((v) => typeof v !== 'object')) return clip(value.map(labelOf).join(', '));
    return rawT('NODE_PANEL.FIELD.ITEMS', { count: value.length });
  }
  if (typeof value === 'object') return clip(JSON.stringify(value));
  return clip(labelOf(value));
}

/** Every field a condition reads, first one first (dotted paths name their top field). */
export function conditionFields(condition: Condition): string[] {
  const out: string[] = [];
  const walk = (c: Condition) => {
    if ('field' in c) {
      const top = c.field.split('.')[0]!;
      if (!out.includes(top)) out.push(top);
    } else if ('all' in c) c.all.forEach(walk);
    else if ('any' in c) c.any.forEach(walk);
    else walk(c.not);
  };
  walk(condition);
  return out;
}

/** The condition, or null when the manifest's rule is absent or malformed. */
export function tryCondition(raw: unknown): Condition | null {
  if (raw === undefined || raw === null) return null;
  try {
    return parseCondition(raw);
  } catch {
    return null;
  }
}

/**
 * "Required when Modality is Text" for a single equality on a known field; the general
 * sentence for anything more complex.
 */
export function requiredWhenText(
  raw: unknown,
  parameters: readonly NodeFieldDescriptor[],
  rawT: T
): string {
  const t = manifestAwareT(rawT);
  const condition = tryCondition(raw);
  if (condition && 'field' in condition && 'equals' in condition) {
    const field = parameters.find((p) => p.name === condition.field);
    if (field) {
      return rawT('NODE_PANEL.FIELD.REQUIRED_WHEN', {
        field: t(field.label),
        value: formatValue(field, condition.equals, rawT),
      });
    }
  }
  return rawT('NODE_PANEL.FIELD.REQUIRED_WHEN_CONDITION');
}

/** Numeric semver order; a non-numeric part compares as text. Newest first when negated. */
export function compareSemver(a: string, b: string): number {
  const pa = a.split(/[.-]/);
  const pb = b.split(/[.-]/);
  for (let i = 0; i < Math.max(pa.length, pb.length); i += 1) {
    const x = pa[i] ?? '0';
    const y = pb[i] ?? '0';
    const nx = Number(x);
    const ny = Number(y);
    const diff = Number.isNaN(nx) || Number.isNaN(ny) ? x.localeCompare(y) : nx - ny;
    if (diff !== 0) return diff;
  }
  return 0;
}

/** A step keeps its node's title, or an auto-numbered form of it ("Generate Embeddings 2"). */
export function isRenamed(stepName: string, nodeTitle: string): boolean {
  const name = stepName.trim();
  if (name === nodeTitle) return false;
  return !new RegExp(`^${nodeTitle.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}( \\(?\\d+\\)?)?$`).test(
    name
  );
}

/** The Compute fact: the node's own sizing in its compute type's words. */
export function computeDefaultText(compute: NodeComputeInfo | null | undefined, rawT: T): string {
  if (!compute) return rawT('NODE_PANEL.SETTINGS.COMPUTE_NONE');
  const d = compute.default;
  const number = (n: number | undefined) => new Intl.NumberFormat().format(n ?? 0);
  const gb = (mb: number | undefined) => number(Math.round(((mb ?? 0) / 1024) * 10) / 10);
  switch (compute.type) {
    case 'lambda':
      return rawT('NODE_PANEL.SETTINGS.COMPUTE_LAMBDA', {
        profile: rawT(`NODE_PANEL.SETTINGS.PROFILE.${d.profile ?? 'BACKGROUND'}`),
        memory: number(d.memoryMb),
      });
    case 'fargate':
      return rawT('NODE_PANEL.SETTINGS.COMPUTE_FARGATE', {
        vcpu: number(d.vcpu),
        memory: gb(d.memoryMb),
      });
    case 'batch':
      return rawT('NODE_PANEL.SETTINGS.COMPUTE_BATCH', {
        gpu: number(d.gpuCount),
        vcpu: number(d.vcpu),
        memory: gb(d.memoryMb),
      });
    default:
      return rawT('NODE_PANEL.SETTINGS.COMPUTE_AGENTCORE');
  }
}

/** One choice of the step's Compute control: `null` is the node's own sizing. */
export interface ComputeChoiceItem {
  id: string;
  label: string;
  choice: StepComputeChoice | null;
}

/**
 * What a step may choose for its sizing, in its compute type's words.
 * The first item is the node's own sizing; an option that resolves to it is left out,
 * so choosing the default always stores `null`. Batch and AgentCore steps offer
 * no sizing this release, so they get the default alone.
 */
export function computeChoices(
  compute: NodeComputeInfo | null | undefined,
  rawT: T
): ComputeChoiceItem[] {
  if (!compute) return [];
  const items: ComputeChoiceItem[] = [
    { id: 'default', label: computeDefaultText(compute, rawT), choice: null },
  ];
  const number = (n: number | undefined) => new Intl.NumberFormat().format(n ?? 0);
  const gb = (mb: number) => number(Math.round((mb / 1024) * 10) / 10);
  const d = compute.default;
  for (const option of compute.options) {
    if (compute.type === 'lambda') {
      const profile = typeof option.profile === 'string' ? option.profile : null;
      if (!profile || profile === d.profile) continue;
      items.push({
        id: `profile:${profile}`,
        label: rawT('NODE_PANEL.SETTINGS.COMPUTE_LAMBDA_OPTION', {
          profile: rawT(`NODE_PANEL.SETTINGS.PROFILE.${profile}`),
          memory: number(Number(option.memoryMb)),
        }),
        choice: { profile },
      });
    } else if (compute.type === 'fargate') {
      const vcpu = Number(option.vcpu);
      const low = Number(option.minMemoryMb);
      const high = Number(option.maxMemoryMb);
      if (!vcpu || vcpu === d.vcpu) continue;
      // The node's memory, kept when the tier allows it, else the nearest it does.
      const memoryMb = Math.min(Math.max(d.memoryMb ?? low, low), high);
      items.push({
        id: `vcpu:${vcpu}`,
        label: rawT('NODE_PANEL.SETTINGS.COMPUTE_FARGATE_OPTION', {
          vcpu: number(vcpu),
          memory: gb(memoryMb),
        }),
        choice: { vcpu, memoryMb },
      });
    }
  }
  return items;
}

/** The id of the item a stored choice selects; an unknown override falls to the default. */
export function computeChoiceId(
  items: ComputeChoiceItem[],
  choice: StepComputeChoice | null
): string {
  if (!choice) return 'default';
  const match = items.find(
    (item) =>
      item.choice !== null &&
      item.choice.profile === choice.profile &&
      item.choice.vcpu === choice.vcpu
  );
  return match?.id ?? 'default';
}

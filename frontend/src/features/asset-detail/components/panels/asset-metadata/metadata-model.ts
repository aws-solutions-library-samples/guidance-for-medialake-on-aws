/**
 * Pure helpers for the Asset Metadata tab.
 */

import type { MetadataNamespaceEntry } from '../../../api/metadata';
import type { AssetRepresentation } from '../../../types';
import { modelLabels, promptContributions, type Provenance } from '@/shared/provenance/types';
import { isFieldJob, type FieldJob } from '@/features/schema/jobs';
import { formatFieldValue, formatOfKey, type FieldFormat } from '@/shared/utils/fieldValue';

/**
 * Render a metadata value compactly: structures as JSON, everything else through
 * the shared field-value formatter so a namespace mirror's numbers, booleans and
 * timestamps read the same here as they do on every other metadata surface
 * (`8000000` → `8 Mbps`, `true` → `Yes`, an ISO string → a locale date).
 *
 * `format` is the field's catalog type and unit, when the block names the field: it is what
 * selects units. A key the block does not name has none and is shown by its runtime type.
 */
export function formatValue(value: unknown, format?: FieldFormat): string {
  if (value == null) return '—';
  return formatFieldValue(value, format) || '—';
}

/**
 * The value as text for EDITING — verbatim, never unit-formatted.
 *
 * Kept separate from {@link formatValue} because the inline editor seeds its
 * draft from what it shows and writes that draft straight back. Sharing one
 * string would round-trip the presentation into storage: a bitrate read as
 * `8 Mbps` would be saved as the literal `"8 Mbps"`, and a grouped `1,048,576`
 * as a string with a comma in it. Reading and writing want different text.
 */
export function editableValue(value: unknown): string {
  if (value == null) return '';
  if (['string', 'number', 'boolean'].includes(typeof value)) return String(value);
  try {
    return JSON.stringify(value) ?? '';
  } catch {
    return String(value);
  }
}

/**
 * Case-insensitive card filter over the namespace key, its governed display
 * name, and the mirror's keys/values. The display name is included because it
 * is what the card is titled with — filtering for "Descriptive" must find the
 * `descriptive` card.
 */
export function namespaceMatches(
  namespace: string,
  values: Record<string, unknown>,
  query: string,
  displayName?: string,
  /**
   * What the card draws its fields with: each field's catalog format and label. The filter
   * searches the text the reader SEES, so it is given the same maps the rows are drawn with.
   */
  fields?: {
    formats?: ReadonlyMap<string, FieldFormat>;
    labels?: ReadonlyMap<string, { displayName: string }>;
  }
): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  if (namespace.toLowerCase().includes(q)) return true;
  if (displayName?.toLowerCase().includes(q)) return true;
  return Object.entries(values).some(
    ([key, value]) =>
      key.toLowerCase().includes(q) ||
      // The label as drawn, and both the raw and the drawn value: a reader searches for what
      // they SEE ("8 Mbps", "Résumé"), and an operator pasting a value from a log or the API
      // searches for what is STORED ("8000000"). Matching only one side makes the filter
      // feel broken from whichever side you came in on.
      (fields?.labels?.get(key)?.displayName.toLowerCase().includes(q) ?? false) ||
      editableValue(value).toLowerCase().includes(q) ||
      formatValue(value, formatOfKey(key, fields?.formats)).toLowerCase().includes(q)
  );
}

/**
 * The namespace that holds an asset's description and tags. The Identity card shows and
 * edits it beside the title, so it is not listed a second time as a namespace card.
 */
export const BASE_NAMESPACE = 'descriptive.base';

/** Split the metadata read's namespaces into the Identity card's one and the rest. */
export function splitBase<T extends { namespace: string }>(
  entries: readonly T[]
): { base: T | null; others: T[] } {
  return {
    base: entries.find((entry) => entry.namespace === BASE_NAMESPACE) ?? null,
    others: entries.filter((entry) => entry.namespace !== BASE_NAMESPACE),
  };
}

/** Identity-card filter (title/description/tags). */
export function identityMatches(
  query: string,
  fields: { title?: string | null; description?: string | null; tags?: string[] }
): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  if ('identity'.includes(q)) return true;
  return [fields.title ?? '', fields.description ?? '', ...(fields.tags ?? [])].some((v) =>
    v.toLowerCase().includes(q)
  );
}

/** ✦ marks model/system authorship; humans are named. */
export interface ProvenanceLine {
  system: boolean;
  /**
   * Author label. System writes name the producing pipeline when it resolves,
   * a model id when one is reported, and fall back to a short run reference
   * only when nothing nameable is available. Human writes name the user.
   */
  author: string;
  updatedAt: string | null;
}

/** A short, human-scannable tail of an opaque id (last-resort attribution). */
export function shortRunRef(runId: string): string {
  return runId.slice(-8);
}

/**
 * Build the attribution line for a namespace card.
 *
 * `pipelineName` is resolved by the caller from `provenance.executionId` (the
 * producing execution). A pipeline write used to render as `run #1a2b3c4d` — a
 * UUID tail the reader could do nothing with — so a resolved name always wins;
 * the run reference remains only as the fallback when the execution can no
 * longer be resolved (expired/deleted run).
 */
export function provenanceLine(
  entry: MetadataNamespaceEntry,
  labels?: {
    pipelineName?: string;
    runFallbackLabel?: (ref: string) => string;
    /** Resolve a user id to a display name; a person's write showed a bare UUID without it. */
    resolveUser?: (id: string | null | undefined) => string;
  }
): ProvenanceLine | null {
  const prov = entry.provenance;
  if (!prov && !entry.updatedAt) return null;
  // The first model of the version's stamp, by its name at write time; the read's
  // own model id is the fallback for a version with no stamp.
  const modelId =
    modelLabels(prov?.provenance)[0] ??
    (typeof prov?.modelId === 'string' ? prov.modelId : undefined);
  const runId = typeof prov?.createdByRunId === 'string' ? prov.createdByRunId : undefined;
  const executionId = typeof prov?.executionId === 'string' ? prov.executionId : undefined;
  const createdBy = typeof prov?.createdBy === 'string' ? prov.createdBy : undefined;
  const system = Boolean(modelId || runId || executionId);
  const pipelineName = labels?.pipelineName?.trim() || undefined;
  const runRef = runId ? shortRunRef(runId) : undefined;
  const runLabel = runRef ? (labels?.runFallbackLabel?.(runRef) ?? `run #${runRef}`) : undefined;
  // Friendly name first; the opaque run reference only when there is no name.
  const author = system
    ? [pipelineName ?? runLabel, modelId].filter(Boolean).join(' · ')
    : createdBy
      ? (labels?.resolveUser?.(createdBy) ?? createdBy)
      : '';
  return { system, author, updatedAt: entry.updatedAt };
}

/**
 * Who to name as the asset's author on the attribution line.
 *
 * A user-created asset names the user. A connector-discovered asset registers
 * with NO user (`createdBy` is empty), so it names the connector — by display
 * name when the caller resolved one, else a generic "connector" label. Only when
 * neither exists is there genuinely nothing to say, and that is the one case
 * that should read as a dash: before this every ingested asset showed
 * "Added by —", which reads as "nobody recorded it" when a machine did it.
 */
export function addedByLabel(
  asset: { createdBy?: string | null; connectorId?: string | null },
  connectorName: string | undefined,
  connectorFallback: string
): string {
  if (asset.createdBy) return asset.createdBy;
  if (connectorName) return connectorName;
  if (asset.connectorId) return connectorFallback;
  return '—';
}

// ─── Version attribution ────────────────────────────────────────────────

/** The kind of actor a version row shows, derived from the record. */
export type VersionActorKind = 'person' | 'workflow' | 'agent' | 'service' | 'api_key' | 'unknown';

export interface VersionAttribution {
  kind: VersionActorKind;
  /** Resolved display name for a person, or the pipeline/service label. */
  who: string;
  /** For an AI-produced value: the prompt reference, version and name at write time. */
  prompt?: { promptId: string; version?: number; alias?: string; name?: string };
  /** Model id, when a model produced the value. */
  modelId?: string;
  /** For an agent write: who the agent acted for (resolved), shown beside the agent. */
  onBehalfOf?: string;
}

/**
 * Describe who wrote a version, for a history row or a compare-column header.
 *
 * `createdByType` is authoritative when present (it comes from the middleware's
 * principal claim, never a request body). Older rows without it are inferred:
 * a model id or run id means a workflow, otherwise a person. A person's id is
 * resolved through `resolveUser` (name → email → raw id) so a row never shows
 * a bare UUID when the directory knows the name.
 */
export function versionAttribution(
  v: {
    createdBy?: string | null;
    createdByType?: string | null;
    createdByRunId?: string | null;
    modelId?: string | null;
    provenance?: Provenance | null;
  },
  resolveUser: (id: string | null | undefined) => string,
  pipelineName?: string
): VersionAttribution {
  // The first prompt contribution of the stamp, labelled by its name at write time.
  const first = promptContributions(v.provenance)[0];
  const prompt = first?.prompt
    ? {
        promptId: first.prompt.id,
        version: typeof first.prompt.version === 'number' ? first.prompt.version : undefined,
        alias: first.promptAlias,
        name: first.prompt.nameAtWrite || undefined,
      }
    : undefined;
  const modelId = modelLabels(v.provenance)[0] ?? v.modelId ?? undefined;

  // A write the owner verified as an agent run names the agent — not the gateway
  // service the call arrived as, which is what createdByType says.
  const agentRun = v.provenance?.origin === 'agent' ? v.provenance.agentRun : undefined;
  if (agentRun) {
    return {
      kind: 'agent',
      who: agentRun.agent.nameAtWrite || agentRun.agent.id,
      prompt,
      modelId,
      ...(agentRun.principal?.id ? { onBehalfOf: resolveUser(agentRun.principal.id) } : {}),
    };
  }
  const inferredKind: VersionActorKind =
    v.createdByType === 'user'
      ? 'person'
      : v.createdByType === 'workflow'
        ? 'workflow'
        : v.createdByType === 'service'
          ? 'service'
          : v.createdByType === 'api_key'
            ? 'api_key'
            : modelId || v.createdByRunId
              ? 'workflow'
              : v.createdBy
                ? 'person'
                : 'unknown';

  if (inferredKind === 'person') {
    return { kind: 'person', who: resolveUser(v.createdBy), prompt, modelId };
  }
  if (inferredKind === 'workflow') {
    const run = v.createdByRunId ? `run #${v.createdByRunId.slice(-8)}` : undefined;
    return { kind: 'workflow', who: pipelineName ?? run ?? 'workflow', prompt, modelId };
  }
  if (inferredKind === 'service' || inferredKind === 'api_key') {
    return { kind: inferredKind, who: v.createdBy ?? inferredKind, prompt, modelId };
  }
  return { kind: 'unknown', who: '—', prompt, modelId };
}

/**
 * A model id without its provider/region namespace, for a compact label.
 *
 * Bedrock ids are dotted namespaces — `anthropic.claude-sonnet-4-5`,
 * `us.anthropic.claude-3-5-sonnet-20240620-v1:0` — and the model is the part
 * after them. Taking the text after the LAST dot (what the history rows used to
 * do) also cuts a version dot: `pegasus1.5` became `5`. So the label starts at
 * the last dotted segment that begins with a letter — a namespace segment always
 * does, a version fragment never does — and keeps everything after it.
 */
export function shortModelId(modelId: string): string {
  const parts = modelId.split('.');
  for (let i = parts.length - 1; i > 0; i -= 1) {
    if (/^[A-Za-z]/.test(parts[i])) return parts.slice(i).join('.');
  }
  return modelId;
}

/** The representation that IS the asset: the ⭑ original, else the first stamped one. */
export function originalRepresentation(
  representations: readonly AssetRepresentation[] | undefined
): AssetRepresentation | undefined {
  const reps = representations ?? [];
  return reps.find((r) => r.originalSource) ?? reps.find((r) => r.provenance);
}

// ─── Which fields a card shows, and in what order ───────────────────────

/** Where a named field of a block is drawn on a detail card. */
export type FieldShow = 'card' | 'more' | 'hidden';

/** One saved entry of a block's `presentation.fieldDisplay`: list order is draw order. */
export interface FieldDisplayEntry {
  name: string;
  show: FieldShow;
  /** What the field is for on a screen, when the block names one. At most one field per job. */
  job?: FieldJob;
}

/** What a block does with a payload key it does not name. */
export type UnnamedKeys = 'more' | 'hidden';

const FIELD_SHOWS: readonly string[] = ['card', 'more', 'hidden'];

/**
 * A saved list as read: a missing list is empty, a missing or unknown `show` is `card`, a
 * missing, `null` or unknown `job` is no job.
 */
export function readFieldDisplay(raw: unknown): FieldDisplayEntry[] {
  if (!Array.isArray(raw)) return [];
  const entries: FieldDisplayEntry[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const { name, show, job } = item as { name?: unknown; show?: unknown; job?: unknown };
    if (typeof name !== 'string' || !name) continue;
    entries.push({
      name,
      show: typeof show === 'string' && FIELD_SHOWS.includes(show) ? (show as FieldShow) : 'card',
      // A missing, `null` or unknown job reads as no job, as an unknown `show` reads as `card`.
      ...(isFieldJob(job) ? { job } : {}),
    });
  }
  return entries;
}

/** The saved unnamed-keys pick: `hidden` only when it says so, else `more`. */
export function readUnnamedKeys(raw: unknown): UnnamedKeys {
  return raw === 'hidden' ? 'hidden' : 'more';
}

/** A lookup from a field name to its state: the first listed entry wins, no entry is `card`. */
export function showOfFrom(
  fieldDisplay: readonly FieldDisplayEntry[]
): (name: string) => FieldShow {
  const states = new Map<string, FieldShow>();
  for (const entry of fieldDisplay) if (!states.has(entry.name)) states.set(entry.name, entry.show);
  return (name) => states.get(name) ?? 'card';
}

/** A lookup from a job to the name of the field holding it; the first holder listed wins. */
export function jobsFrom(
  fieldDisplay: readonly FieldDisplayEntry[]
): ReadonlyMap<FieldJob, string> {
  const jobs = new Map<FieldJob, string>();
  for (const entry of fieldDisplay) {
    if (entry.job && !jobs.has(entry.job)) jobs.set(entry.job, entry.name);
  }
  return jobs;
}

/**
 * The order a detail card draws a block's fields in: the names the block's saved
 * `presentation.fieldDisplay` lists first, in list order, then every other name of the live
 * version in the version's own order.
 *
 * A saved name the version does not carry (stale between a publish and its prune) is
 * ignored, and no name is listed twice.
 */
export function displayOrder(
  versionNames: readonly string[],
  fieldDisplay: readonly FieldDisplayEntry[]
): string[] {
  const known = new Set(versionNames);
  const seen = new Set<string>();
  const ordered: string[] = [];
  for (const name of [...fieldDisplay.map((entry) => entry.name), ...versionNames]) {
    if (!known.has(name) || seen.has(name)) continue;
    seen.add(name);
    ordered.push(name);
  }
  return ordered;
}

const hasValue = (value: unknown): boolean => value !== undefined && value !== null;

/**
 * Split a card's values into the rows it draws and the rows behind its `＋ N more fields`
 * pill.
 *
 * - `shown`: `card` names in `order` that have a value, in `order`.
 * - `more`: `more` names that have a value, in `order`; then keys the block does not name
 *   (unnamed keys), by name. With `unnamedKeys` `hidden` the unnamed keys are dropped.
 * - `hidden` names are in neither list.
 *
 * With no `order` (the block or its version is still loading, or the namespace has no
 * block) there is nothing to govern against, so every value is `shown` in stored order and
 * nothing is hidden: the settings are a display convenience, so a card fails open and never
 * flashes empty or reshuffles when the block arrives.
 */
export function splitForDisplay(
  values: Record<string, unknown>,
  order: readonly string[],
  showOf: (name: string) => FieldShow,
  unnamedKeys: UnnamedKeys
): { shown: Array<[string, unknown]>; more: Array<[string, unknown]> } {
  if (order.length === 0) {
    return { shown: Object.entries(values).filter(([, value]) => hasValue(value)), more: [] };
  }
  const named = new Set(order);
  const shown: Array<[string, unknown]> = [];
  const folded: Array<[string, unknown]> = [];
  for (const name of order) {
    const value = values[name];
    if (!hasValue(value)) continue;
    const show = showOf(name);
    if (show === 'hidden') continue;
    (show === 'more' ? folded : shown).push([name, value]);
  }
  if (unnamedKeys === 'hidden') return { shown, more: folded };
  const loose = Object.entries(values)
    .filter(([key, value]) => !named.has(key) && hasValue(value))
    .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  return { shown, more: [...folded, ...loose] };
}

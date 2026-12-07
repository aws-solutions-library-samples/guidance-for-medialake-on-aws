/**
 * Pure helpers for the Asset Metadata tab.
 */

import type { MetadataNamespaceEntry } from '../../../api/metadata';
import type { AssetRepresentation } from '../../../types';
import { modelLabels, promptContributions, type Provenance } from '@/shared/provenance/types';
import { formatFieldValue } from '@/shared/utils/fieldValue';

/**
 * Render a metadata value compactly: structures as JSON, everything else through
 * the shared field-value formatter so a namespace mirror's numbers, booleans and
 * timestamps read the same here as they do on every other metadata surface
 * (`8000000` → `8 Mbps`, `true` → `Yes`, an ISO string → a locale date).
 *
 * `key` is optional but worth passing — it is what selects units.
 */
export function formatValue(value: unknown, key?: string): string {
  if (value == null) return '—';
  return formatFieldValue(value, key) || '—';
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
  displayName?: string
): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  if (namespace.toLowerCase().includes(q)) return true;
  if (displayName?.toLowerCase().includes(q)) return true;
  return Object.entries(values).some(
    ([key, value]) =>
      key.toLowerCase().includes(q) ||
      // Both the raw and the formatted text: a reader searches for what they SEE
      // ("8 Mbps"), and an operator pasting a value from a log or the API
      // searches for what is STORED ("8000000"). Matching only one of the two
      // makes the filter feel broken from whichever side you came in on.
      editableValue(value).toLowerCase().includes(q) ||
      formatValue(value, key).toLowerCase().includes(q)
  );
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

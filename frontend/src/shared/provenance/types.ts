/**
 * The provenance contract (contracts/events/provenance.defs.schema.json) as the UI
 * reads it. ONE stamp per artefact version; every name on it is a snapshot taken
 * when the version was written (`nameAtWrite`) — the page never looks a name up.
 * A rename is correlated through the owner's name history, on demand.
 */

export type ResourceKind =
  | 'prompt'
  | 'pipeline'
  | 'node'
  | 'model'
  | 'block'
  | 'connector'
  | 'asset'
  | 'entity'
  | 'collection'
  | 'user'
  | 'api_key'
  | 'service'
  | 'agent'
  | 'provider';

export interface ResourceRef {
  kind: ResourceKind;
  id: string;
}

export interface ResourceSnapshot extends ResourceRef {
  /** Display name when the stamp was written; may be empty. */
  nameAtWrite: string;
  version?: number | string;
  /** Immutable machine coordinate: prompt slug, `provider/model`, `node@version`, namespace. */
  coordinate?: string;
}

/**
 * A free-text prompt no Prompt Service prompt owns (a generation job's prompt).
 * `id` is the sha256 of the full text; `text` is capped (4096 characters) and
 * `truncated` says so — `length` is the full length.
 */
export interface InlinePrompt {
  id: string;
  text: string;
  length: number;
  truncated?: boolean;
}

/** The caller's generation parameters, scalars only, with nothing that grants access. */
export type GenerationParameters = Record<
  string,
  string | number | boolean | null | Array<string | number | boolean | null>
>;

export interface GenerationContribution {
  role: string;
  invocationId: string;
  model: ResourceSnapshot;
  /** The model provider as named when the call was made. */
  provider?: ResourceSnapshot;
  prompt?: ResourceSnapshot;
  inlinePrompt?: InlinePrompt;
  parameters?: GenerationParameters;
  promptAlias?: string;
  enforcementMode?: string;
  sourceNodeRunId?: string;
  hops?: number;
  invokedAt?: string;
  assurance: 'asserted' | 'attested';
  sourceStep?: string;
}

export interface WriterRun {
  executionId: string;
  nodeRunId: string;
  pipeline: ResourceSnapshot;
  node: ResourceSnapshot;
  nodeInstanceId?: string;
  manifestDigest?: string;
  isTest?: boolean;
  isDraft?: boolean;
}

/** The verified agent run that wrote a value (present exactly when origin is `agent`). */
export interface AgentRun {
  invocationId: string;
  agent: ResourceSnapshot;
  sessionId?: string;
  kind?: 'interactive' | 'task';
  tool?: string;
  /** Who the agent acted for. */
  principal?: ResourceRef;
}

export interface ArtifactRef {
  kind: string;
  id: string;
  version?: number;
  namespace?: string;
}

export interface Provenance {
  contractVersion?: number;
  origin: 'pipeline' | 'user' | 'connector' | 'model' | 'system' | 'agent';
  actor: ResourceRef;
  writerRun?: WriterRun;
  agentRun?: AgentRun;
  producerLabel?: string;
  contributions: GenerationContribution[];
  derivedFrom: ArtifactRef[];
  writtenAt: string;
  /** A run id the writer claimed that the owner could not verify. */
  unverifiedNodeRunId?: string;
}

/** A display name label from a snapshot: the name as it was, else the coordinate, else the id. */
export function snapshotLabel(snapshot: ResourceSnapshot | undefined | null): string {
  if (!snapshot) return '';
  return snapshot.nameAtWrite?.trim() || snapshot.coordinate || snapshot.id;
}

/** Contributions that ran a prompt, in stamp order. */
export function promptContributions(
  stamp: Provenance | null | undefined
): GenerationContribution[] {
  return (stamp?.contributions ?? []).filter((c) => Boolean(c.prompt?.id));
}

/** Distinct model labels across the contributions, in stamp order. */
export function modelLabels(stamp: Provenance | null | undefined): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const c of stamp?.contributions ?? []) {
    const key = c.model.coordinate || c.model.id;
    if (!key || seen.has(key)) continue;
    seen.add(key);
    out.push(snapshotLabel(c.model));
  }
  return out;
}

/** A name-history revision as the owners return it (`GET …/name-history`). */
export interface NameRevision {
  resource: ResourceRef;
  revision: number;
  name: string;
  previousName?: string | null;
  coordinate?: string;
  changedAt: string;
  changedBy?: string;
  reason?: 'created' | 'renamed' | 'superseded' | 'deleted';
}

/**
 * The model call a GENERATED artefact came from: the first contribution of a
 * stamp whose origin is `model` (a saved generation) or `connector` with a
 * contribution (an object whose tags named a job — the legacy, identities-only
 * case). `undefined` for everything else: a pipeline's output has its own views.
 */
export function generationContribution(
  stamp: Provenance | null | undefined
): GenerationContribution | undefined {
  if (!stamp) return undefined;
  if (stamp.origin !== 'model' && stamp.origin !== 'connector') return undefined;
  return stamp.contributions?.[0];
}

/** The provider id of a contribution: its snapshot, else the model coordinate's head. */
export function providerId(contribution: GenerationContribution): string {
  if (contribution.provider?.id) return contribution.provider.id;
  const coordinate = contribution.model?.coordinate ?? '';
  return coordinate.includes('/') ? coordinate.split('/', 1)[0] : '';
}

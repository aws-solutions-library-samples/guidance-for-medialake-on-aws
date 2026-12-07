/**
 * Agents API client (docs/api/agents.yaml).
 *
 * Agent bodies, versions and the default version; skills and their versions;
 * the tool catalogue; model profiles; runs; and cost. Every non-idempotent POST
 * sends a fresh `Idempotency-Key`.
 */

import type { CursorListPage } from '@/shared/api';
import { api } from '@/shared/api';
import { createQueryKeys } from '@/shared/api';

import type {
  Agent,
  AgentCost,
  AgentDeployment,
  CreateDeploymentRequest,
  DeploymentPatch,
  RuntimeProfile,
  AgentVersion,
  DomainCost,
  ModelProfile,
  OwnerScope,
  Page,
  PublishAgentVersionRequest,
  Run,
  RunKind,
  Skill,
  SkillMdExport,
  SkillReference,
  SkillVersion,
  ToolDefinition,
  InvocationRecord,
} from '../types';

export const agentKeys = createQueryKeys('agents');
export const skillKeys = createQueryKeys('agents-skills');

interface DataEnvelope<T> {
  data: T;
}

const key = () => ({ headers: { 'Idempotency-Key': crypto.randomUUID() } });
const enc = encodeURIComponent;

function query(params: Record<string, string | number | undefined | null>): string {
  const search = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') search.set(k, String(v));
  }
  const qs = search.toString();
  return qs ? `?${qs}` : '';
}

/** Every page of a list, bounded so a lookup that cannot finish degrades. */
async function allPages<T>(path: string, maxPages = 20): Promise<T[]> {
  const items: T[] = [];
  let cursor: string | undefined;
  for (let page = 0; page < maxPages; page += 1) {
    const sep = path.includes('?') ? '&' : '?';
    const url = `${path}${sep}pageSize=100${cursor ? `&cursor=${enc(cursor)}` : ''}`;
    const result = (await api.get<DataEnvelope<Page<T>>>(url)).data;
    items.push(...result.items);
    cursor = result.pagination.nextCursor ?? undefined;
    if (!cursor) break;
  }
  return items;
}

// ----- agents --------------------------------------------------------------

export async function listAgents(params: { cursor?: string; pageSize?: number } = {}) {
  return (await api.get<DataEnvelope<Page<Agent>>>(`agents${query(params)}`)).data;
}

export const listAllAgents = () => allPages<Agent>('agents');

/** A task node can reference an active agent with a default version, not a system one. */
export const isSelectableAgent = (a: Agent) =>
  a.status === 'active' && !!a.defaultVersion && !a.systemManaged;

/** Every agent id to its display name, for naming spend and runs. */
export async function listAgentNames(): Promise<Map<string, string>> {
  return new Map((await listAllAgents()).map((a) => [a.id, a.displayName]));
}

export async function getAgent(agentId: string): Promise<Agent> {
  return (await api.get<DataEnvelope<Agent>>(`agents/${enc(agentId)}`)).data;
}

export async function createAgent(request: {
  ownerScope: OwnerScope;
  displayName: string;
  capabilities?: string[];
}): Promise<Agent> {
  return (await api.post<DataEnvelope<Agent>>('agents', request, key())).data;
}

export async function updateAgent(
  agentId: string,
  patch: { displayName?: string; capabilities?: string[]; status?: 'active' | 'disabled' }
): Promise<Agent> {
  return (await api.patch<DataEnvelope<Agent>>(`agents/${enc(agentId)}`, patch)).data;
}

/** Retire the agent (DELETE emits AgentDeleted). */
export async function retireAgent(agentId: string): Promise<void> {
  await api.delete(`agents/${enc(agentId)}`);
}

export async function listAgentVersions(agentId: string): Promise<AgentVersion[]> {
  return allPages<AgentVersion>(`agents/${enc(agentId)}/versions`);
}

export async function getAgentVersion(agentId: string, version: string): Promise<AgentVersion> {
  return (
    await api.get<DataEnvelope<AgentVersion>>(`agents/${enc(agentId)}/versions/${enc(version)}`)
  ).data;
}

export async function publishAgentVersion(
  agentId: string,
  request: PublishAgentVersionRequest
): Promise<AgentVersion> {
  return (
    await api.post<DataEnvelope<AgentVersion>>(`agents/${enc(agentId)}/versions`, request, key())
  ).data;
}

export async function setDefaultVersion(agentId: string, version: string): Promise<Agent> {
  return (await api.put<DataEnvelope<Agent>>(`agents/${enc(agentId)}/default-version`, { version }))
    .data;
}

// ----- skills ----------------------------------------------------------------

export async function listSkills(
  params: { ownerScope?: OwnerScope; teamId?: string } = {}
): Promise<Skill[]> {
  return allPages<Skill>(`agents/skills${query(params)}`);
}

export async function getSkill(skillId: string): Promise<Skill> {
  return (await api.get<DataEnvelope<Skill>>(`agents/skills/${enc(skillId)}`)).data;
}

export async function createSkill(request: {
  ownerScope: OwnerScope;
  name: string;
  teamId?: string;
}): Promise<Skill> {
  return (await api.post<DataEnvelope<Skill>>('agents/skills', request, key())).data;
}

/** Create a skill from a SKILL.md: version 1 is published and made the default. */
export async function importSkill(request: {
  ownerScope: OwnerScope;
  teamId?: string;
  skillMd: string;
  references: SkillReference[];
}): Promise<Skill> {
  return (await api.post<DataEnvelope<Skill>>('agents/skills', request, key())).data;
}

/** A version as SKILL.md and its reference files. */
export async function exportSkillVersion(skillId: string, version: string): Promise<SkillMdExport> {
  return (
    await api.get<DataEnvelope<SkillMdExport>>(
      `agents/skills/${enc(skillId)}/versions/${enc(version)}/skill-md`
    )
  ).data;
}

/** A skill's name is fixed at create; a patch sets the default version. */
export async function updateSkill(
  skillId: string,
  patch: { defaultVersion: string }
): Promise<Skill> {
  return (await api.patch<DataEnvelope<Skill>>(`agents/skills/${enc(skillId)}`, patch)).data;
}

export async function retireSkill(skillId: string): Promise<void> {
  await api.delete(`agents/skills/${enc(skillId)}`);
}

export async function listSkillVersions(skillId: string): Promise<SkillVersion[]> {
  return allPages<SkillVersion>(`agents/skills/${enc(skillId)}/versions`);
}

export async function publishSkillVersion(
  skillId: string,
  request: {
    description: string;
    instructions: string;
    references?: SkillReference[];
    requestedToolIds?: string[];
  }
): Promise<SkillVersion> {
  return (
    await api.post<DataEnvelope<SkillVersion>>(
      `agents/skills/${enc(skillId)}/versions`,
      request,
      key()
    )
  ).data;
}

// ----- tools and model profiles --------------------------------------------

/** The active tools: what a picker may offer. */
export const listTools = () => allPages<ToolDefinition>('agents/tools');

/** Every tool row, retired included: for naming a tool an existing version still refers to. */
export const listAllTools = () => allPages<ToolDefinition>('agents/tools?status=all');

export interface ItemAssignment {
  id: string;
  agentId: string;
  itemType: 'server' | 'tool' | 'skill';
  itemId: string;
  scope: 'platform' | 'tenant';
}

/** One skill's or server's assignments: what retiring it removes. */
export const listItemAssignments = (itemType: 'server' | 'skill', itemId: string) =>
  allPages<ItemAssignment>(`agents/assignments?itemType=${itemType}&itemId=${enc(itemId)}`);

export const listModelProfiles = () => allPages<ModelProfile>('agents/models');

/**
 * Recent invocations across EVERY agent in the tenant.
 *
 * `agents/invocations/recent`, not `agents/invocations`: the latter has the same
 * shape as `agents/{agentId}` on the server, whose route registers earlier, so
 * the domain list would be answered as "no such agent".
 */
/** Which storage tier answered. Part of the response contract, not a debug field. */
export type SearchedTier = 'hot' | 'recent' | 'archive';

export interface InvocationTierMeta {
  searchedTier: SearchedTier;
  window?: string;
  recentQueryAvailable?: boolean;
  coldQueryAvailable?: boolean;
}

/**
 * One page in the STANDARD list envelope, carrying the tier that answered.
 *
 * Deliberately `CursorListPage` and not a bespoke shape: that is what lets the shared
 * cursor primitive find `pagination.hasMore` and the grid's server mode page the list. The
 * bespoke shape this replaced is what made the list stop at one page.
 */
export type TieredInvocationsResult = CursorListPage<InvocationRecord, InvocationTierMeta>;

/**
 * Recent invocations WITH the tier that answered.
 *
 * Separate from `listRecentInvocations` because the tier lives in the envelope's `meta`,
 * which that function discards by design — it returns a bare array so callers can
 * `.filter()` safely.
 *
 * Three tiers answer this endpoint and they cover different windows: `hot` is the instant
 * DynamoDB view bounded by the TTL, `recent` is the searchable projection bounded by the
 * ISM policy, `archive` is the durable export. A caller that cannot tell which answered
 * cannot tell "this tenant has done nothing" from "this tenant's history is older than
 * the tier you asked".
 */
export async function listRecentInvocationsTiered(params?: {
  limit?: number;
  from?: string;
  /** Defaults to `hot` server-side. Escalation is deliberate: an archive read is a scan. */
  tier?: SearchedTier;
  status?: string;
  cursor?: string;
}): Promise<TieredInvocationsResult> {
  const searchParams = new URLSearchParams();
  if (params?.limit) searchParams.set('limit', String(params.limit));
  if (params?.from) searchParams.set('from', params.from);
  if (params?.tier) searchParams.set('tier', params.tier);
  if (params?.status) searchParams.set('status', params.status);
  if (params?.cursor) searchParams.set('cursor', params.cursor);
  const qs = searchParams.toString();
  const response = await api.get<
    DataEnvelope<InvocationRecord[] | { items: InvocationRecord[] }> & {
      meta?: InvocationTierMeta;
    }
  >(`agents/invocations/recent${qs ? `?${qs}` : ''}`);

  const data = response.data;
  const items = Array.isArray(data)
    ? data
    : data && 'items' in data
      ? (data as { items: InvocationRecord[] }).items
      : [];
  const pagination = (
    response as { data?: { pagination?: { nextCursor?: string | null; hasMore?: boolean } } }
  )?.data?.pagination;
  return {
    data: {
      items,
      pagination: {
        nextCursor: pagination?.nextCursor ?? null,
        // Defaulted FALSE, not true: a backend that omits the flag is one we cannot page
        // safely, and guessing `true` would re-fetch the tail forever.
        hasMore: pagination?.hasMore ?? false,
        pageSize: params?.limit ?? items.length,
      },
    },
    // Defaulted rather than assumed present, so an older backend that does not report a
    // tier renders as the instant view instead of crashing on an undefined read. It
    // reports no deeper tier available, which is the safe reading: the UI will not offer
    // an escalation the server may not serve.
    meta: response.meta ?? { searchedTier: 'hot' },
  };
}

export async function listRecentInvocations(params?: {
  limit?: number;
  /** ISO-8601 lower bound on startedAt, so the list matches the selected range. */
  from?: string;
}): Promise<InvocationRecord[]> {
  const page = await listRecentInvocationsTiered(params);
  return page.data.items;
}

// ----- runs ------------------------------------------------------------------

export interface ListRunsParams {
  scope?: 'mine' | 'tenant';
  agentId?: string;
  kind?: RunKind;
  status?: string;
  from?: string;
  to?: string;
  cursor?: string;
  pageSize?: number;
}

export async function listRuns(params: ListRunsParams = {}): Promise<Page<Run>> {
  return (await api.get<DataEnvelope<Page<Run>>>(`agents/runs${query({ ...params })}`)).data;
}

// ----- cost ------------------------------------------------------------------

/** Spend for one agent over the hot window, totalled per dimension. */
export async function getAgentCost(
  agentId: string,
  range?: { from?: string; to?: string }
): Promise<AgentCost> {
  return (
    await api.get<DataEnvelope<AgentCost>>(`agents/${enc(agentId)}/cost${query({ ...range })}`)
  ).data;
}

/** Spend across every agent in the tenant, with a per-agent breakdown. */
export async function getDomainCost(range?: { from?: string; to?: string }): Promise<DomainCost> {
  return (await api.get<DataEnvelope<DomainCost>>(`agents/cost${query({ ...range })}`)).data;
}

// ----- deployments and runtime profiles (operators) ---------

export const listAgentDeployments = (agentId: string) =>
  allPages<AgentDeployment>(`agents/${enc(agentId)}/deployments`);

export async function createDeployment(
  agentId: string,
  request: CreateDeploymentRequest
): Promise<AgentDeployment> {
  return (
    await api.post<DataEnvelope<AgentDeployment>>(
      `agents/${enc(agentId)}/deployments`,
      request,
      key()
    )
  ).data;
}

export async function updateDeployment(
  agentId: string,
  deploymentId: string,
  patch: DeploymentPatch
): Promise<AgentDeployment> {
  return (
    await api.patch<DataEnvelope<AgentDeployment>>(
      `agents/${enc(agentId)}/deployments/${enc(deploymentId)}`,
      patch
    )
  ).data;
}

export const listRuntimeProfiles = () => allPages<RuntimeProfile>('agents/runtime-profiles');

// ----- child runs (delegation rows) ---------------------------------------

export const listChildRuns = (runId: string) => allPages<Run>(`agents/runs/${enc(runId)}/children`);

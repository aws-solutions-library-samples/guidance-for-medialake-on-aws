/**
 * The canvas's side of the assistant's frontend tools.
 *
 * `canvas_get_pipeline` reads the open canvas, unsaved changes included.
 * `canvas_apply_edits` applies a batch of edits (`planAgentEdits`) as one undo step and
 * then validates the result the same two ways a Save would: the canvas's own checks
 * (disconnected nodes) and `POST /pipelines/validate`, which knows the catalog, the graph
 * rules and the node settings. Problems are shown on the nodes, as a failed Save shows
 * them, and returned to the model so it can fix them in its next edit.
 *
 * Nothing here saves. Saving stays the user's action.
 */
import { api } from '@/shared/api';
import { logger } from '@/utils/logger';
import { useWorkflowStore } from '../store';
import { getSaveIssues, getSaveIssuesActions, type SaveIssue } from '../store/saveIssuesStore';
import { serializePipeline } from '../services/pipelineSerializer';
import { findDisconnectedNodes } from '../utils/graphConnectivity';
import { planAgentEdits, type AgentEdit, type CanvasNode } from './agentEdits';
import type { CatalogNodeLike } from './resolveChangeSet';

export interface CanvasToolContext {
  pipelineId: string | null;
  catalog: readonly CatalogNodeLike[];
}

export interface CanvasIssue {
  code: string;
  message: string;
  /** The node the issue is about, when it is about one. */
  node?: string;
  /** The setting it is about. */
  field?: string;
  fieldScope?: 'parameter' | 'step';
}

export interface CanvasValidation {
  valid: boolean;
  errors: CanvasIssue[];
  warnings: CanvasIssue[];
  /** False when the server check could not run; the client checks still did. */
  serverChecked: boolean;
}

const nodesOf = () => useWorkflowStore.getState().nodes as unknown as CanvasNode[];

/** The open canvas as the model reads it: compact, ids first, settings as set. */
export function summarizeCanvas(ctx: CanvasToolContext) {
  const state = useWorkflowStore.getState();
  const issues = getSaveIssues();
  return {
    pipelineId: ctx.pipelineId,
    name: state.metadata?.name ?? '',
    unsavedChanges: state.isDirty,
    nodes: nodesOf().map((n) => ({
      id: n.id,
      nodeId: n.data.nodeId,
      version: n.data.version,
      label: n.data.label,
      settings: n.data.fieldValues ?? {},
      inputs: (n.data.config?.inputs ?? []).map((p) => p.id),
      outputs: [
        ...(n.data.config?.outputs ?? []).map((p) => p.id),
        ...(n.data.dynamicOutputs ?? []).map((p) => p.id),
      ],
      ...(issues[n.id]?.length ? { issues: issues[n.id]!.map((i) => i.message) } : {}),
    })),
    connections: state.edges.map((e) => ({
      id: e.id,
      from: e.source,
      fromHandle: e.sourceHandle ?? null,
      to: e.target,
      toHandle: e.targetHandle ?? null,
    })),
  };
}

interface ValidateResponse {
  data?: {
    valid?: boolean;
    errors?: Array<{
      code?: string;
      message?: string;
      instanceId?: string;
      field?: string;
      fieldScope?: string;
    }>;
    warnings?: Array<{ code?: string; message?: string; instanceId?: string }>;
  };
}

/**
 * Validate the canvas as it stands and show the problems on its nodes.
 *
 * The server check is the authority; if it cannot run (offline, 5xx) the client checks
 * still report, and `serverChecked: false` says the answer is partial rather than
 * passing it off as clean.
 */
export async function validateCanvas(ctx: CanvasToolContext): Promise<CanvasValidation> {
  const state = useWorkflowStore.getState();
  const nodes = state.nodes;
  const edges = state.edges;
  const errors: CanvasIssue[] = [];
  const warnings: CanvasIssue[] = [];

  for (const node of findDisconnectedNodes(nodes as never, edges as never)) {
    errors.push({
      code: 'DISCONNECTED',
      message: 'This node is not connected to the rest of the pipeline.',
      node: (node as { id: string }).id,
    });
  }

  let serverChecked = false;
  if (nodes.length > 0) {
    try {
      const payload = serializePipeline(nodes as never, edges, undefined, {
        name: state.metadata?.name?.trim() || 'Untitled Pipeline',
      });
      const response = await api.post<ValidateResponse>('pipelines/validate', {
        name: payload.name,
        configuration: payload.configuration,
        ...(ctx.pipelineId ? { pipelineId: ctx.pipelineId } : {}),
      });
      const data = (response as ValidateResponse).data ?? {};
      for (const e of data.errors ?? []) {
        errors.push({
          code: e.code ?? 'INVALID',
          message: e.message ?? '',
          node: e.instanceId,
          ...(e.field ? { field: e.field } : {}),
          ...(e.fieldScope === 'parameter' || e.fieldScope === 'step'
            ? { fieldScope: e.fieldScope }
            : {}),
        });
      }
      for (const w of data.warnings ?? []) {
        warnings.push({ code: w.code ?? 'WARNING', message: w.message ?? '', node: w.instanceId });
      }
      serverChecked = true;
    } catch (error) {
      logger.warn('[WorkflowCanvas] Assistant edit validation could not reach the server', {
        error: String(error),
      });
    }
  }

  // Shown on the nodes exactly as a failed Save shows them.
  const byNode: Record<string, SaveIssue[]> = {};
  for (const issue of errors) {
    if (!issue.node) continue;
    (byNode[issue.node] ??= []).push({
      code: issue.code,
      message: issue.message,
      ...(issue.field ? { field: issue.field } : {}),
      ...(issue.fieldScope ? { fieldScope: issue.fieldScope } : {}),
    });
  }
  getSaveIssuesActions().report(byNode);

  return { valid: errors.length === 0 && serverChecked, errors, warnings, serverChecked };
}

/** Apply a batch of edits, then validate. The answer the model reads. */
export async function applyCanvasEdits(ctx: CanvasToolContext, args: Record<string, unknown>) {
  const edits = Array.isArray(args.edits) ? (args.edits as AgentEdit[]) : null;
  if (!edits || edits.length === 0) {
    return { ok: false, error: 'edits must be a non-empty array' };
  }
  const state = useWorkflowStore.getState();
  const plan = planAgentEdits({
    nodes: nodesOf(),
    edges: state.edges,
    catalog: ctx.catalog,
    edits,
  });
  if (plan.changed) {
    state.actions.replaceGraph(plan.nodes as never, plan.edges);
  }
  if (plan.name) state.actions.setWorkflowName(plan.name);

  const validation = await validateCanvas(ctx);
  const failed = plan.results.filter((r) => !r.ok).length;
  return {
    ok: failed === 0,
    applied: plan.results.length - failed,
    failed,
    results: plan.results,
    refs: plan.refs,
    validation,
    canvas: summarizeCanvas(ctx),
  };
}

type SaveOutcome = { ok: true; pipelineId?: string | null } | { ok: false; error: string };

export interface PersistToolDeps extends CanvasToolContext {
  save: () => Promise<SaveOutcome | undefined>;
  deploy: () => Promise<SaveOutcome | undefined>;
  confirm: (request: {
    toolCallId: string;
    kind: 'save' | 'deploy';
    title: string;
    details: string[];
    approveLabel: string;
    allowRemember?: boolean;
  }) => Promise<boolean>;
  t: (key: string, vars?: Record<string, unknown>) => string;
}

/** Facts the user sees on the confirm card. */
function persistDetails(deps: PersistToolDeps): string[] {
  const state = useWorkflowStore.getState();
  return [
    deps.t('CANVAS.AGENT.CONFIRM_NAME', { name: state.metadata?.name || 'Untitled Pipeline' }),
    deps.pipelineId ? deps.t('CANVAS.AGENT.CONFIRM_EXISTING') : deps.t('CANVAS.AGENT.CONFIRM_NEW'),
    deps.t('CANVAS.AGENT.CONFIRM_SIZE', { nodes: state.nodes.length, edges: state.edges.length }),
  ];
}

/** Wait until the canvas the save navigated to has registered its tools again. */
async function canvasReady(pipelineId: string | null | undefined, timeoutMs = 10_000) {
  const { useFrontendToolRegistry } = await import('@/features/chat/runtime/frontendToolRegistry');
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    const onIt =
      !pipelineId || window.location.pathname.endsWith(`/workflows/canvas/${pipelineId}`);
    if (onIt && useFrontendToolRegistry.getState().handlers.canvas_get_pipeline) return;
    await new Promise((r) => setTimeout(r, 200));
  }
}

/** Save the canvas as a draft, after the user agrees. Validation must pass first. */
export async function saveCanvasTool(
  deps: PersistToolDeps,
  args: Record<string, unknown>,
  toolCallId: string
) {
  if (typeof args.name === 'string' && args.name.trim()) {
    useWorkflowStore.getState().actions.setWorkflowName(args.name.trim().slice(0, 128));
  }
  const validation = await validateCanvas(deps);
  if (!validation.valid) {
    return {
      ok: false,
      error: validation.serverChecked
        ? 'The pipeline does not pass validation yet; fix these first.'
        : 'Validation could not reach the server; try again.',
      validation,
    };
  }
  const approved = await deps.confirm({
    toolCallId,
    kind: 'save',
    title: deps.t('CANVAS.AGENT.CONFIRM_SAVE_TITLE'),
    details: persistDetails(deps),
    approveLabel: deps.t('CANVAS.AGENT.CONFIRM_SAVE'),
    allowRemember: true,
  });
  if (!approved) return { ok: false, declined: true, error: 'The user declined saving.' };
  const outcome = await deps.save();
  if (!outcome?.ok) return { ok: false, error: outcome?.error ?? 'Save failed.' };
  await canvasReady(outcome.pipelineId);
  return { ok: true, saved: true, pipelineId: outcome.pipelineId ?? null };
}

const TERMINAL = new Set(['deployed', 'failed', 'paused']);

/** Deploy the canvas, after the user agrees, and wait for the deployment to finish. */
export async function deployCanvasTool(
  deps: PersistToolDeps,
  args: Record<string, unknown>,
  toolCallId: string
) {
  const validation = await validateCanvas(deps);
  if (!validation.valid) {
    return {
      ok: false,
      error: 'The pipeline does not pass validation yet; fix these first.',
      validation,
    };
  }
  const approved = await deps.confirm({
    toolCallId,
    kind: 'deploy',
    title: deps.t('CANVAS.AGENT.CONFIRM_DEPLOY_TITLE'),
    details: [...persistDetails(deps), deps.t('CANVAS.AGENT.CONFIRM_DEPLOY_EFFECT')],
    approveLabel: deps.t('CANVAS.AGENT.CONFIRM_DEPLOY'),
  });
  if (!approved) return { ok: false, declined: true, error: 'The user declined deploying.' };
  const outcome = await deps.deploy();
  if (!outcome?.ok) return { ok: false, error: outcome?.error ?? 'Deploy failed.' };
  const pipelineId = outcome.pipelineId;
  if (!pipelineId) return { ok: false, error: 'Deploy started but returned no pipeline id.' };
  await canvasReady(pipelineId);
  if (args.wait === false) return { ok: true, pipelineId, status: 'deploying' };

  // Deploying builds Lambda functions and a state machine: usually a few minutes.
  const deadline = Date.now() + 12 * 60_000;
  let status = 'deploying';
  let error: string | undefined;
  while (Date.now() < deadline) {
    await new Promise((r) => setTimeout(r, 5000));
    try {
      const res = (await api.get<{ data?: { status?: string; deploymentError?: unknown } }>(
        `pipelines/${encodeURIComponent(pipelineId)}`
      )) as { data?: { status?: string; deploymentError?: unknown } };
      status = String(res.data?.status ?? status).toLowerCase();
      if (TERMINAL.has(status)) {
        if (status === 'failed')
          error = JSON.stringify(res.data?.deploymentError ?? 'failed').slice(0, 600);
        break;
      }
    } catch (e) {
      logger.warn('[WorkflowCanvas] Deploy status poll failed', { error: String(e) });
    }
  }
  return {
    ok: status === 'deployed',
    pipelineId,
    status: TERMINAL.has(status) ? status : 'still deploying after 12 minutes',
    ...(error ? { error } : {}),
  };
}

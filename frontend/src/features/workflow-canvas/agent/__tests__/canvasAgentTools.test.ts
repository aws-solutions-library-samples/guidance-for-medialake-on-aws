/**
 * The canvas side of the assistant's tools: apply as one undo step, validate the way a
 * Save would, show the problems on the nodes, and tell the model what happened.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const postMock = vi.fn();
const getMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { post: (...a: unknown[]) => postMock(...a), get: (...a: unknown[]) => getMock(...a) },
}));
vi.mock('@/features/chat/runtime/frontendToolRegistry', () => ({
  useFrontendToolRegistry: { getState: () => ({ handlers: { canvas_get_pipeline: () => null } }) },
}));

import { useWorkflowStore } from '../../store';
import { getSaveIssues, getSaveIssuesActions } from '../../store/saveIssuesStore';
import {
  applyCanvasEdits,
  deployCanvasTool,
  saveCanvasTool,
  summarizeCanvas,
} from '../canvasAgentTools';

const CATALOG = [
  {
    nodeId: 'upload-trigger',
    latestVersion: '1.0.0',
    title: 'Upload Trigger',
    category: 'triggers',
    connections: { inputs: [], outputs: [{ name: 'trigger', types: ['media'] }] },
  },
  {
    nodeId: 'analyze-image',
    latestVersion: '2.1.0',
    title: 'Analyze Image',
    category: 'ai',
    connections: {
      inputs: [{ name: 'image', types: ['image'] }],
      outputs: [{ name: 'analysis', types: ['json'] }],
    },
  },
];
const ctx = { pipelineId: 'pl-1', catalog: CATALOG };

const build = [
  { op: 'add_node', ref: 't', nodeId: 'upload-trigger' },
  { op: 'add_node', ref: 'a', nodeId: 'analyze-image' },
  { op: 'connect', from: 't', to: 'a' },
];

beforeEach(() => {
  useWorkflowStore.getState().actions.resetWorkflow();
  useWorkflowStore.getState().actions.clearHistory();
  getSaveIssuesActions().clear();
  postMock.mockReset();
});
afterEach(() => vi.clearAllMocks());

describe('applyCanvasEdits', () => {
  it('applies a batch as ONE undo step and leaves it unsaved', async () => {
    postMock.mockResolvedValue({ data: { valid: true, errors: [], warnings: [] } });
    const answer = await applyCanvasEdits(ctx, { edits: build });

    expect(answer.ok).toBe(true);
    expect(answer.applied).toBe(3);
    const state = useWorkflowStore.getState();
    expect(state.nodes).toHaveLength(2);
    expect(state.edges).toHaveLength(1);
    expect(state.isDirty).toBe(true);

    state.actions.undo();
    expect(useWorkflowStore.getState().nodes).toHaveLength(0);
  });

  it('validates through the server with the pipeline id, and reports a clean result', async () => {
    postMock.mockResolvedValue({ data: { valid: true, errors: [], warnings: [] } });
    const answer = await applyCanvasEdits(ctx, { edits: build });
    const [url, body] = postMock.mock.calls[0];
    expect(url).toBe('pipelines/validate');
    expect(body.pipelineId).toBe('pl-1');
    expect(body.configuration.nodes).toHaveLength(2);
    expect(answer.validation!).toMatchObject({ valid: true, serverChecked: true, errors: [] });
  });

  it('shows server errors on their nodes and hands them to the model', async () => {
    let analyzeId = '';
    postMock.mockImplementation(
      async (
        _url: string,
        body: { configuration: { nodes: Array<{ instanceId: string; nodeType: string }> } }
      ) => {
        analyzeId = body.configuration.nodes.find(
          (n) => n.nodeType === 'analyze-image'
        )!.instanceId;
        return {
          data: {
            valid: false,
            errors: [
              {
                code: 'PIPE_035',
                message: "'analyze': setting 'prompt' is required",
                instanceId: analyzeId,
              },
            ],
            warnings: [],
          },
        };
      }
    );
    const answer = await applyCanvasEdits(ctx, { edits: build });
    expect(answer.validation!.valid).toBe(false);
    expect(answer.validation!.errors[0]).toMatchObject({ code: 'PIPE_035', node: analyzeId });
    expect(getSaveIssues()[analyzeId]!.map((i) => i.message)).toEqual([
      "'analyze': setting 'prompt' is required",
    ]);
    expect(answer.canvas!.nodes.find((n) => n.id === analyzeId)?.issues).toHaveLength(1);
  });

  it('reports the canvas checks, and says so, when the server cannot be reached', async () => {
    postMock.mockRejectedValue(new Error('offline'));
    const answer = await applyCanvasEdits(ctx, {
      edits: [
        { op: 'add_node', nodeId: 'upload-trigger' },
        { op: 'add_node', nodeId: 'analyze-image' },
      ],
    });
    expect(answer.validation!.serverChecked).toBe(false);
    expect(answer.validation!.valid).toBe(false);
    expect(answer.validation!.errors.map((e) => e.code)).toEqual(['DISCONNECTED', 'DISCONNECTED']);
  });

  it('refuses a call with no edits', async () => {
    expect(await applyCanvasEdits(ctx, {})).toMatchObject({ ok: false });
    expect(postMock).not.toHaveBeenCalled();
  });

  it('names the pipeline', async () => {
    postMock.mockResolvedValue({ data: { valid: true, errors: [], warnings: [] } });
    await applyCanvasEdits(ctx, { edits: [{ op: 'set_name', name: 'Image tagging' }] });
    expect(summarizeCanvas(ctx).name).toBe('Image tagging');
  });
});

describe('canvas_save and canvas_deploy', () => {
  const deps = (over: Record<string, unknown> = {}) => ({
    ...ctx,
    pipelineId: null,
    save: vi.fn().mockResolvedValue({ ok: true, pipelineId: 'pl-new' }),
    deploy: vi.fn().mockResolvedValue({ ok: true, pipelineId: 'pl-new' }),
    confirm: vi.fn().mockResolvedValue(true),
    t: (key: string) => key,
    ...over,
  });
  const clean = { data: { valid: true, errors: [], warnings: [] } };

  it('refuses to save an invalid pipeline without asking', async () => {
    postMock.mockResolvedValue({
      data: { valid: false, errors: [{ code: 'PIPE_009', message: 'x' }], warnings: [] },
    });
    await applyCanvasEdits(ctx, { edits: build });
    const d = deps();
    const out = await saveCanvasTool(d as never, {}, 'tc1');
    expect(out.ok).toBe(false);
    expect(d.confirm).not.toHaveBeenCalled();
    expect(d.save).not.toHaveBeenCalled();
  });

  it('asks, then saves and answers the new id', async () => {
    postMock.mockResolvedValue(clean);
    await applyCanvasEdits(ctx, { edits: build });
    const d = deps();
    const out = await saveCanvasTool(d as never, { name: 'Image notes' }, 'tc1');
    expect(d.confirm).toHaveBeenCalledWith(
      expect.objectContaining({ toolCallId: 'tc1', kind: 'save', allowRemember: true })
    );
    expect(out).toMatchObject({ ok: true, pipelineId: 'pl-new' });
    expect(summarizeCanvas(ctx).name).toBe('Image notes');
  });

  it('does nothing when the user declines a deploy', async () => {
    postMock.mockResolvedValue(clean);
    await applyCanvasEdits(ctx, { edits: build });
    const d = deps({ confirm: vi.fn().mockResolvedValue(false) });
    const out = await deployCanvasTool(d as never, {}, 'tc1');
    expect(out).toMatchObject({ ok: false, declined: true });
    expect(d.deploy).not.toHaveBeenCalled();
  });

  it('deploys and, when asked not to wait, answers at once', async () => {
    postMock.mockResolvedValue(clean);
    await applyCanvasEdits(ctx, { edits: build });
    const d = deps();
    const out = await deployCanvasTool(d as never, { wait: false }, 'tc1');
    expect(d.confirm).toHaveBeenCalledWith(expect.objectContaining({ kind: 'deploy' }));
    expect(d.confirm.mock.calls[0][0].allowRemember).toBeUndefined();
    expect(out).toMatchObject({ ok: true, pipelineId: 'pl-new', status: 'deploying' });
  });
});

/**
 * The commit plan and the store applying it as one undo step: both parameter copies,
 * reference rewrites, version updates on every step of the type, dropped edges, and
 * dynamic outputs reconciled.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import type { NodeConnection, NodeFieldDescriptor } from '../../../api/nodeTypes';
import { useWorkflowStore, buildNodeConfig, type AddNodeSpec } from '../../../store/workflowStore';
import { initPanelState, panelReducer, type PanelState } from '../panelDraft';
import { isEmptyPlan, planPanelCommit } from '../panelCommit';

const actions = () => useWorkflowStore.getState().actions;
const store = () => useWorkflowStore.getState();

const PARAMS: NodeFieldDescriptor[] = [
  {
    name: 'modality',
    type: 'select',
    label: 'Modality',
    required: true,
    default: 'image',
    options: [],
  } as NodeFieldDescriptor,
  { name: 'prompt', type: 'text', label: 'Prompt', required: false } as NodeFieldDescriptor,
];

const OUTPUTS: NodeConnection[] = [
  { name: 'embeddings', kinds: ['data'], firesWhen: { field: 'modality', equals: 'text' } },
  { name: 'job_handle', kinds: ['job'], firesWhen: { not: { field: 'modality', equals: 'text' } } },
  { name: 'failure', kinds: ['error'] },
];

const embedSpec: AddNodeSpec = {
  nodeId: 'generate-embeddings',
  version: '2.0.0',
  title: 'Generate Embeddings',
  category: 'ai',
  inputs: [{ name: 'input', types: ['any'] }],
  outputs: [
    { name: 'embeddings', types: ['data'] },
    { name: 'job_handle', types: ['data'] },
  ],
};

const branchSpec: AddNodeSpec = {
  nodeId: 'conditional-branch',
  version: '1.0.0',
  title: 'Conditional Branch',
  category: 'flow',
  inputs: [{ name: 'input', types: ['any'] }],
  outputs: [{ name: 'default', types: ['any'] }],
  dynamicOutputs: {
    enabled: true,
    mode: 'field_driven',
    source_field: 'branches',
    output_template: { name_prefix: 'branch_', name_from: 'id', types: ['any'] },
    min_outputs: 1,
    max_outputs: 20,
    static_outputs: ['default'],
  },
};

function placeTwoEmbedsAndAReader() {
  const a = actions();
  a.addNode(embedSpec, { x: 0, y: 0 });
  a.addNode(embedSpec, { x: 300, y: 0 });
  a.addNode({ ...embedSpec, nodeId: 'store-embeddings', title: 'Store' }, { x: 600, y: 0 });
  const [first, second, reader] = store().nodes;
  a.updateNodesData([
    {
      id: first.id,
      data: {
        alias: 'embed_a',
        fieldValues: { modality: 'image', join_policy: 'all_done' },
        configuration: { modality: 'image', join_policy: 'all_done', old: 1 },
      },
    },
    {
      id: second.id,
      data: {
        alias: 'embed_b',
        fieldValues: { modality: 'image', gone: true },
        faceOverrides: { gone: true, modality: false },
      },
    },
    {
      id: reader.id,
      data: {
        alias: 'reader',
        fieldValues: { src: '{{nodes.embed_a.output.vectors}}' },
        configuration: { src: '{{nodes.embed_a.output.vectors}}' },
      },
    },
  ]);
  a.setEdges([
    {
      id: 'e-job',
      source: first.id,
      sourceHandle: 'job_handle',
      target: reader.id,
      targetHandle: 'input',
    },
    {
      id: 'e-other',
      source: second.id,
      sourceHandle: 'job_handle',
      target: reader.id,
      targetHandle: 'input',
    },
  ]);
  return { first: store().nodes[0], second: store().nodes[1], reader: store().nodes[2] };
}

function openPanel(id: string): PanelState {
  const node = store().nodes.find((n) => n.id === id)!;
  return initPanelState(node.data as never, PARAMS);
}

describe('planPanelCommit and applyPanelCommit', () => {
  beforeEach(() => actions().resetWorkflow());

  it('a Save with no change is an empty plan', () => {
    const { first } = placeTwoEmbedsAndAReader();
    const s = openPanel(first.id);
    const plan = planPanelCommit({
      id: first.id,
      baseline: s.baseline,
      draft: s.draft,
      graph: store(),
      parameters: PARAMS,
    });
    expect(isEmptyPlan(plan)).toBe(true);
  });

  it('writes both parameter copies, so a default-restored join policy is gone from both', () => {
    const { first } = placeTwoEmbedsAndAReader();
    let s = openPanel(first.id);
    s = panelReducer(s, { type: 'setStep', patch: { joinPolicy: null } });
    s = panelReducer(s, { type: 'setParam', name: 'prompt', value: 'hi' });
    const plan = planPanelCommit({
      id: first.id,
      baseline: s.baseline,
      draft: s.draft,
      graph: store(),
      parameters: PARAMS,
    });
    actions().applyPanelCommit(plan);

    const node = store().nodes.find((n) => n.id === first.id)!;
    expect(node.data.fieldValues).not.toHaveProperty('join_policy');
    expect(node.data.configuration).not.toHaveProperty('join_policy');
    expect(node.data.fieldValues).toEqual(node.data.configuration);
    expect(node.data.fieldValues.prompt).toBe('hi');
  });

  it('saves the pipeline-state slot mapping normalized, and a slot-named entry as no mapping', () => {
    const { first } = placeTwoEmbedsAndAReader();
    let s = openPanel(first.id);
    s = panelReducer(s, {
      type: 'setStep',
      patch: { stateDocuments: { hour: ' shared-hour ', readings: 'readings' } },
    });
    const plan = planPanelCommit({
      id: first.id,
      baseline: s.baseline,
      draft: s.draft,
      graph: store(),
      parameters: PARAMS,
    });
    expect(plan.stateDocuments).toEqual({ hour: 'shared-hour' });
    actions().applyPanelCommit(plan);
    const node = store().nodes.find((n) => n.id === first.id)!;
    expect(node.data.fieldValues.state_documents).toEqual({ hour: 'shared-hour' });
    expect(node.data.configuration).toEqual(node.data.fieldValues);

    // Reopened, the mapping is a step setting, not a parameter; clearing it removes the key.
    let again = openPanel(first.id);
    expect(again.draft.params).not.toHaveProperty('state_documents');
    expect(again.draft.step.stateDocuments).toEqual({ hour: 'shared-hour' });
    again = panelReducer(again, { type: 'setStep', patch: { stateDocuments: { hour: '' } } });
    const cleared = planPanelCommit({
      id: first.id,
      baseline: again.baseline,
      draft: again.draft,
      graph: store(),
      parameters: PARAMS,
    });
    expect(cleared.stateDocuments).toBeNull();
    actions().applyPanelCommit(cleared);
    expect(store().nodes.find((n) => n.id === first.id)!.data.fieldValues).not.toHaveProperty(
      'state_documents'
    );
  });

  it('applies changes, not a snapshot: an edit made elsewhere while the panel was open survives', () => {
    const { first } = placeTwoEmbedsAndAReader();
    let s = openPanel(first.id);
    s = panelReducer(s, { type: 'setParam', name: 'prompt', value: 'from the panel' });
    // The assistant edits another field of the same node meanwhile.
    actions().updateNodeData(first.id, {
      fieldValues: { ...store().nodes[0].data.fieldValues, extra: 'assistant' },
    });
    const plan = planPanelCommit({
      id: first.id,
      baseline: s.baseline,
      draft: s.draft,
      graph: store(),
      parameters: PARAMS,
    });
    actions().applyPanelCommit(plan);
    const values = store().nodes.find((n) => n.id === first.id)!.data.fieldValues;
    expect(values.extra).toBe('assistant');
    expect(values.prompt).toBe('from the panel');
  });

  it('rewrites references to a renamed step in every other node', () => {
    const { first, reader } = placeTwoEmbedsAndAReader();
    let s = openPanel(first.id);
    s = panelReducer(s, { type: 'setStep', patch: { alias: 'embed_main', label: 'Main' } });
    const plan = planPanelCommit({
      id: first.id,
      baseline: s.baseline,
      draft: s.draft,
      graph: store(),
      parameters: PARAMS,
    });
    expect(plan.renames).toEqual({ embed_a: 'embed_main' });
    actions().applyPanelCommit(plan);
    const r = store().nodes.find((n) => n.id === reader.id)!;
    expect(r.data.fieldValues.src).toBe('{{nodes.embed_main.output.vectors}}');
    expect((r.data.configuration as Record<string, unknown>).src).toBe(
      '{{nodes.embed_main.output.vectors}}'
    );
    const self = store().nodes.find((n) => n.id === first.id)!;
    expect(self.data).toMatchObject({ alias: 'embed_main', label: 'Main' });
  });

  it('removes the edge leaving a port that stops firing, and keeps exclusive and error ports', () => {
    const { first } = placeTwoEmbedsAndAReader();
    let s = openPanel(first.id);
    s = panelReducer(s, { type: 'setParam', name: 'modality', value: 'text' });
    const plan = planPanelCommit({
      id: first.id,
      baseline: s.baseline,
      draft: s.draft,
      graph: store(),
      parameters: PARAMS,
      outputs: OUTPUTS,
    });
    expect(plan.removedEdgeIds).toEqual(['e-job']);
    actions().applyPanelCommit(plan);
    expect(store().edges.map((e) => e.id)).toEqual(['e-other']);

    const exclusive = planPanelCommit({
      id: first.id,
      baseline: s.baseline,
      draft: s.draft,
      graph: {
        nodes: store().nodes,
        edges: [{ id: 'x', source: first.id, sourceHandle: 'job_handle' }],
      },
      parameters: PARAMS,
      outputs: OUTPUTS,
      isExclusiveOutput: (port) => port.name === 'job_handle',
    });
    expect(exclusive.removedEdgeIds).toEqual([]);
  });

  it('stages a version on every step of the type, dropping undeclared parameters and pins', () => {
    const { first, second } = placeTwoEmbedsAndAReader();
    let s = openPanel(first.id);
    s = panelReducer(s, { type: 'stageVersion', version: '3.0.0', parameters: [PARAMS[0]] });
    const targetConfig = buildNodeConfig({
      ...embedSpec,
      version: '3.0.0',
      outputs: [{ name: 'embeddings', types: ['data'] }],
    });
    const plan = planPanelCommit({
      id: first.id,
      baseline: s.baseline,
      draft: s.draft,
      graph: store(),
      parameters: s.parameters,
      targetConfig,
    });
    expect(plan.versionUpdates.map((u) => u.id).sort()).toEqual([first.id, second.id].sort());
    expect(plan.versionUpdates.find((u) => u.id === second.id)?.removeParams).toEqual(['gone']);

    actions().applyPanelCommit(plan);
    const b = store().nodes.find((n) => n.id === second.id)!;
    expect(b.data.version).toBe('3.0.0');
    expect(b.data.fieldValues).toEqual({ modality: 'image' });
    expect(b.data.faceOverrides).toEqual({ modality: false });
    expect(b.data.config.outputs.map((h) => h.id)).toEqual(['embeddings']);
    // The rebuilt config has no job_handle, so both edges on it are gone.
    expect(store().edges).toEqual([]);
    // The reader is another node type and is untouched.
    expect(store().nodes[2].data.version).toBe('2.0.0');
  });

  it('is one undo step', () => {
    const { first, reader } = placeTwoEmbedsAndAReader();
    const before = { nodes: store().nodes, edges: store().edges };
    let s = openPanel(first.id);
    s = panelReducer(s, { type: 'setParam', name: 'modality', value: 'text' });
    s = panelReducer(s, { type: 'setStep', patch: { alias: 'embed_main' } });
    actions().applyPanelCommit(
      planPanelCommit({
        id: first.id,
        baseline: s.baseline,
        draft: s.draft,
        graph: store(),
        parameters: PARAMS,
        outputs: OUTPUTS,
      })
    );
    expect(store().edges).toHaveLength(1);
    actions().undo();
    expect(store().edges.map((e) => e.id)).toEqual(before.edges.map((e) => e.id));
    expect(store().nodes.find((n) => n.id === reader.id)!.data.fieldValues.src).toBe(
      '{{nodes.embed_a.output.vectors}}'
    );
    expect(store().nodes.find((n) => n.id === first.id)!.data.fieldValues.modality).toBe('image');
  });

  it('recomputes dynamic outputs and drops the edge on a removed rule handle', () => {
    const a = actions();
    a.addNode(branchSpec, { x: 0, y: 0 });
    a.addNode(embedSpec, { x: 300, y: 0 });
    const [branch, target] = store().nodes;
    a.updateNodeData(branch.id, { fieldValues: { branches: [{ id: 'one' }, { id: 'two' }] } });
    a.setEdges([
      {
        id: 'e1',
        source: branch.id,
        sourceHandle: 'branch_one',
        target: target.id,
        targetHandle: 'input',
      },
      {
        id: 'e2',
        source: branch.id,
        sourceHandle: 'branch_two',
        target: target.id,
        targetHandle: 'input',
      },
    ]);
    const params = [
      { name: 'branches', type: 'json', label: 'Branches', required: false } as NodeFieldDescriptor,
    ];
    let s = initPanelState(store().nodes[0].data as never, params);
    s = panelReducer(s, { type: 'setParam', name: 'branches', value: [{ id: 'one' }] });
    a.applyPanelCommit(
      planPanelCommit({
        id: branch.id,
        baseline: s.baseline,
        draft: s.draft,
        graph: store(),
        parameters: params,
      })
    );
    const b = store().nodes.find((n) => n.id === branch.id)!;
    expect((b.data.dynamicOutputs ?? []).map((o) => o.id)).toContain('branch_one');
    expect((b.data.dynamicOutputs ?? []).map((o) => o.id)).not.toContain('branch_two');
    expect(store().edges.map((e) => e.id)).toEqual(['e1']);
  });

  it('records pins and clears preset lineage', () => {
    const { first } = placeTwoEmbedsAndAReader();
    actions().updateNodeData(first.id, { sourcePresetId: 'p1', sourcePresetOrigin: 'system' });
    let s = openPanel(first.id);
    s = panelReducer(s, { type: 'togglePin', name: 'prompt' });
    s = panelReducer(s, { type: 'resetNodeDefaults' });
    actions().applyPanelCommit(
      planPanelCommit({
        id: first.id,
        baseline: s.baseline,
        draft: s.draft,
        graph: store(),
        parameters: PARAMS,
      })
    );
    const node = store().nodes.find((n) => n.id === first.id)!;
    expect(node.data.faceOverrides).toEqual({ prompt: true });
    expect(node.data.sourcePresetId).toBeNull();
    expect(node.data.sourcePresetOrigin).toBeNull();
  });
});

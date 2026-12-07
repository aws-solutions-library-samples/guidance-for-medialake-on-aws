/**
 * The panel applies the chosen model's capabilities: a fixed
 * dimension is a "Set by" fact, and a step derived to run inline on a model that cannot
 * answer the modality inline is refused at Save with an error on Modality.
 */

import { render, screen, within } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { NodeVersion } from '../../../api/nodeTypes';
import { useWorkflowStore, type AddNodeSpec } from '../../../store/workflowStore';
import { NodePanel } from '../NodePanel';

const models = vi.hoisted(() => ({ current: [] as unknown[] }));

vi.mock('@/features/ai/models/api/aliasHooks', () => ({
  useSelectable: () => ({ data: models.current, isLoading: false, isError: false }),
}));
vi.mock('../../../api/nodeHooks', () => ({
  useNodeVersion: () => ({ data: VERSION, isLoading: false, isError: false, refetch: vi.fn() }),
  useNodeVersions: () => ({ data: [], isLoading: false, isError: false, refetch: vi.fn() }),
}));
vi.mock('../../fields/ModelReferenceField', () => ({ ModelReferenceField: () => null }));
vi.mock('../../presets/PresetPicker', () => ({ PresetPicker: () => null }));
vi.mock('../../presets/PresetProvenanceChip', () => ({ PresetProvenanceChip: () => null }));
vi.mock('../../presets/SaveAsPresetDialog', () => ({ SaveAsPresetDialog: () => null }));
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: () => <textarea />,
  JsonEditor: () => <textarea />,
}));

const PINNED = { kind: 'providerModel', providerId: 'bedrock', providerModelId: 'm-1' };

const model = (syncModalities: string[]) => ({
  kind: 'providerModel',
  providerId: 'bedrock',
  providerModelId: 'm-1',
  displayName: 'Model One',
  status: 'active',
  capabilities: ['embed'],
  embeddingCapabilities: {
    families: ['visual'],
    defaultFamilies: ['visual'],
    scopes: ['clip'],
    segmentationMethods: ['fixed'],
    supportsFused: true,
    fixedDimension: 512,
  },
  syncModalities,
});

const VERSION = {
  nodeId: 'generate-embeddings',
  version: '2.0.0',
  title: 'Generate Embeddings',
  summary: 'Turns an asset into vectors.',
  description: '',
  icon: 'Box',
  connections: { inputs: [], outputs: [] },
  configSchema: {},
  parameters: [
    { name: 'model', type: 'model_reference', label: 'Model', required: true, default: PINNED },
    {
      name: 'modality',
      type: 'select',
      label: 'Modality',
      required: true,
      default: 'text',
      options: [
        { value: 'text', label: 'Text' },
        { value: 'video', label: 'Video' },
      ],
    },
    {
      name: 'execution',
      type: 'select',
      label: 'Execution',
      required: false,
      options: [
        { value: 'sync', label: 'Inline' },
        { value: 'async', label: 'Separate job' },
      ],
      derived: {
        rules: [{ when: { field: 'modality', equals: 'text' }, value: 'sync', reason: 'Text' }],
        otherwise: { value: 'async', reason: 'A job' },
        shownUnder: 'modality',
      },
    },
    {
      name: 'dimension',
      type: 'number',
      label: 'Dimension',
      required: false,
      default: 1024,
      modelCapability: { field: 'model', key: 'fixedDimension' },
    },
  ],
} as unknown as NodeVersion;

const spec: AddNodeSpec = {
  nodeId: 'generate-embeddings',
  version: '2.0.0',
  title: 'Generate Embeddings',
  category: 'content_analysis',
  inputs: [],
  outputs: [],
};

function open() {
  const store = useWorkflowStore.getState();
  store.actions.resetWorkflow();
  store.actions.addNode(spec, { x: 0, y: 0 });
  const id = useWorkflowStore.getState().nodes[0]!.id;
  const onClose = vi.fn();
  render(<NodePanel isOpen onClose={onClose} instanceId={id} />);
  return onClose;
}

beforeEach(() => {
  models.current = [model(['text'])];
});

describe('model capabilities in the panel', () => {
  it('shows a fixed dimension as a fact set by the model', () => {
    open();
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getAllByText(/512/).length).toBeGreaterThan(0);
    expect(within(dialog).getAllByText(/Set by Model One/).length).toBeGreaterThan(0);
    expect(within(dialog).queryByRole('spinbutton', { name: 'Dimension' })).toBeNull();
  });

  it('refuses Save when the model cannot answer the modality inline', async () => {
    models.current = [model([])];
    const onClose = open();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Save' }));
    expect(onClose).not.toHaveBeenCalled();
    expect(
      screen.getAllByText('This model cannot answer Text inline. Choose another model.').length
    ).toBeGreaterThan(0);
  });

  it('saves when the model answers the modality inline', async () => {
    const onClose = open();
    await userEvent.setup().click(screen.getByRole('button', { name: 'Save' }));
    expect(onClose).toHaveBeenCalled();
  });
});

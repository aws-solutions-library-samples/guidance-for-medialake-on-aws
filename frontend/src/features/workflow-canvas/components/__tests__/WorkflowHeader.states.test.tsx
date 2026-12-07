/**
 * The canvas header's version states: unsaved edits show Draft, and one
 * version chip says which version is open and whether it runs: "vN · Not deployed" when
 * the saved version is ahead of the deployed one, "vN · Deployed" when it is the deployed
 * one. An older open version keeps a separate badge naming the running one.
 */

import { screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render } from '@/test/utils';
import { useWorkflowStore, type AddNodeSpec } from '../../store/workflowStore';
import { WorkflowHeader } from '../WorkflowHeader';

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => true }),
  useWorkflowPermissions: () => ({ canUpdate: true, canExecute: true }),
}));
vi.mock('@/shared/components/navigation', () => ({ useNavigateBack: () => vi.fn() }));
vi.mock('@/features/pipelines/api/promotion', () => ({
  usePipelineAliases: () => ({ data: undefined }),
}));
vi.mock('@/features/templates/api/updateAvailability', () => ({
  useTemplateUpdateAvailability: () => ({ data: undefined }),
  updateAvailabilityKeyOf: () => 'k',
}));
vi.mock('@/features/templates/components/TemplateUpdateAvailabilityChip', () => ({
  UpdateAvailableChip: () => null,
}));
vi.mock('@/features/pipelines/components/NodeUpdatesChip', () => ({ NodeUpdatesChip: () => null }));
vi.mock('@/features/pipelines/components/PromotionDiffModal', () => ({
  PromotionDiffModal: () => null,
}));
vi.mock('../PipelineScopeControl', () => ({ PipelineScopeControl: () => null }));
vi.mock('../DeploymentStatusBadge', () => ({ DeploymentStatusBadge: () => null }));

const spec: AddNodeSpec = {
  nodeId: 'n',
  version: '1.0.0',
  title: 'N',
  category: 'utility',
  inputs: [],
  outputs: [],
};
const actions = () => useWorkflowStore.getState().actions;

function hydrate(current: number, deployed: number | null, dirty = false) {
  actions().resetWorkflow();
  actions().hydrateVersion(current, deployed === null ? 'DRAFT' : 'DEPLOYED', deployed);
  actions().markSaved();
  if (dirty) actions().addNode(spec, { x: 0, y: 0 });
}

const state = (name: string) => document.querySelector(`[data-header-state="${name}"]`);

beforeEach(() => actions().resetWorkflow());

describe('WorkflowHeader version states', () => {
  it('shows Draft for unsaved edits, naming the version Save will create', () => {
    hydrate(4, 4, true);
    render(<WorkflowHeader pipelineId="p-1" />);
    expect(state('draft')).toHaveTextContent('Draft');
    expect(state('not-deployed')).toBeNull();
  });

  it('shows "vN · Not deployed" when the saved version is ahead of the deployed one', () => {
    hydrate(5, 4);
    render(<WorkflowHeader pipelineId="p-1" />);
    expect(state('not-deployed')).toHaveTextContent('v5 · Not deployed');
    expect(state('draft')).toBeNull();
    expect(screen.queryByText(/Deployed v/)).not.toBeInTheDocument();
  });

  it('shows "not deployed" for a pipeline never deployed', () => {
    hydrate(2, null);
    render(<WorkflowHeader pipelineId="p-1" />);
    expect(state('not-deployed')).toHaveTextContent('v2 · Not deployed');
  });

  it('shows one "vN · Deployed" chip when the deployed version is current', () => {
    hydrate(4, 4);
    render(<WorkflowHeader pipelineId="p-1" />);
    expect(state('deployed')).toHaveTextContent('v4 · Deployed');
    expect(screen.queryByText('V4')).not.toBeInTheDocument();
    expect(screen.queryByText(/Deployed v/)).not.toBeInTheDocument();
    expect(state('not-deployed')).toBeNull();
    expect(state('draft')).toBeNull();
  });

  it('names the running version apart when an older version is open', () => {
    hydrate(3, 4);
    render(<WorkflowHeader pipelineId="p-1" />);
    expect(screen.getByText('v3')).toBeInTheDocument();
    expect(screen.getByText('Deployed v4')).toBeInTheDocument();
    expect(state('deployed')).toBeNull();
  });

  it('shows only Draft on a new, unsaved pipeline with edits', () => {
    actions().resetWorkflow();
    actions().addNode(spec, { x: 0, y: 0 });
    render(<WorkflowHeader />);
    expect(state('draft')).toHaveTextContent('Draft');
    expect(state('not-deployed')).toBeNull();
  });
});

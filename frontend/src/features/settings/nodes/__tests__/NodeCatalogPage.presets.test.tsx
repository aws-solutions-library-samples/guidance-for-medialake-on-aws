/**
 * `NodeCatalogPage` — the presets entry point. The page had no test.
 *
 * The catalog is where someone is already thinking about a node type, so it is the
 * natural place to ask "what presets exist for this?". Without this action the
 * library has no per-node entry point at all: a user lands on the full cross-node
 * list and filters it back down to the node they came from.
 *
 * What is pinned is the NAVIGATION CONTRACT, because it is a contract with another
 * page: `/workflows/presets` reads `nodeId` as a filter and `nodeId` + `presetId`
 * together as a drawer selection. Sending a `presetId` here would open a drawer on
 * an arbitrary preset; sending the wrong param name would silently filter nothing.
 */
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NodeSummary } from '@/features/workflow-canvas/api/nodeTypes';

const mockT = (key: string, options?: Record<string, unknown>) =>
  key
    .replace(/^.*?:/, '')
    .replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const navigateMock = vi.fn();
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => navigateMock }));

const gridOptions = vi.fn();
vi.mock('@/shared/components/ui/data-grid', () => ({
  DataGrid: () => <div data-testid="data-grid" />,
  useDataGrid: (options: unknown) => {
    gridOptions(options);
    return {};
  },
}));

const nodesQuery = vi.fn();
vi.mock('@/features/workflow-canvas/api/nodeHooks', () => ({
  useNodes: (filters: unknown) => nodesQuery(filters),
  useUpdateNodeLifecycle: () => ({ mutate: vi.fn() }),
}));

vi.mock('@/shared/api', () => ({ useApiError: () => ({ handleError: vi.fn() }) }));

import { NodeCatalogPage } from '../NodeCatalogPage';

function node(over: Partial<NodeSummary> = {}): NodeSummary {
  return {
    nodeId: 'transcribe-audio',
    title: 'Transcribe audio',
    description: 'Speech to text',
    category: 'ai',
    latestVersion: '1.4.1',
    deprecated: false,
    ...over,
  } as NodeSummary;
}

function setup(nodes: NodeSummary[] = [node()]) {
  nodesQuery.mockReturnValue({ data: nodes, isLoading: false, error: null });
  return render(<NodeCatalogPage />);
}

/** The row actions the page handed the grid. */
function rowActions() {
  const calls = gridOptions.mock.calls;
  return (
    calls[calls.length - 1][0] as {
      rowActions: Array<{
        id: string;
        onAction: (row: NodeSummary) => void;
        isHidden?: (row: NodeSummary) => boolean;
      }>;
    }
  ).rowActions;
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('the presets row action', () => {
  it('exists on every row, deprecated ones included', () => {
    setup([node(), node({ nodeId: 'old-node', deprecated: true })]);
    const action = rowActions().find((a) => a.id === 'presets');

    expect(action).toBeDefined();
    // A deprecated node's presets are still worth reading — pipelines already
    // reference them, so hiding the action would hide the evidence.
    expect(action?.isHidden?.(node({ deprecated: true }))).toBeFalsy();
  });

  it('navigates to the library filtered to that node', () => {
    setup();
    rowActions()
      .find((a) => a.id === 'presets')!
      .onAction(node({ nodeId: 'transcribe-audio' }));

    expect(navigateMock).toHaveBeenCalledWith({
      to: '/workflows/presets',
      search: { nodeId: 'transcribe-audio' },
    });
  });

  it('sends no presetId, so the drawer does not open on an arbitrary preset', () => {
    setup();
    rowActions()
      .find((a) => a.id === 'presets')!
      .onAction(node());

    const search = navigateMock.mock.calls[0][0].search as Record<string, unknown>;
    // The library treats nodeId+presetId together as a selection; nodeId alone is
    // only a filter, which is what "show me this node's presets" means.
    expect('presetId' in search).toBe(false);
  });

  it('renders the admin view including deprecated nodes', () => {
    setup();
    // Withheld from builders by default, but this page is where they are managed.
    expect(nodesQuery).toHaveBeenCalledWith({ includeDeprecated: true });
  });

  it('keeps the lifecycle actions alongside it', () => {
    setup();
    const ids = rowActions().map((a) => a.id);
    expect(ids).toEqual(expect.arrayContaining(['presets', 'deprecate', 'undeprecate', 'delete']));
  });

  it('still renders the grid', () => {
    setup();
    expect(screen.getByTestId('data-grid')).toBeInTheDocument();
  });
});

describe('node catalog columns', () => {
  it('carries the __actions column the grid needs to render row actions', async () => {
    const { buildNodeColumns } = await import('../components/node-columns');
    const ids = buildNodeColumns(((k: string) => k) as never).map(
      (c) =>
        (c as { id?: string; accessorKey?: string }).id ??
        (c as { accessorKey?: string }).accessorKey
    );
    expect(ids).toContain('__actions');
  });
});

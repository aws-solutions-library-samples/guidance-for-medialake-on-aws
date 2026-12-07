/**
 * Authored node text in the reader's language on every surface.
 *
 * Under the French UI the panel, the palette, its hover card, Settings › Nodes and the
 * version history show the served translations, while the step a palette drag places
 * keeps the English title and the alias derived from it (display only).
 */

import type { ReactElement } from 'react';
import { act, render, screen, within } from '@/test/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n/i18n';
import type { NodeSummary, NodeVersion } from '../../../api/nodeTypes';
import { useWorkflowStore } from '../../../store/workflowStore';
import { toAddNodeSpec } from '../../../utils/nodeSpec';
import { resetManifestText } from '../../../utils/localizedManifestText';
import { NodePanel } from '../NodePanel';
import { NodePaletteHoverCard } from '../../NodePaletteHoverCard';
import { VersionHistoryList } from '../../VersionHistoryList';
import { buildNodeColumns } from '@/features/settings/nodes/components/node-columns';
import { buildPresetColumns } from '@/features/presets/preset-columns';
import type { NodePreset } from '../../../api/presetTypes';

const versionQuery = vi.hoisted(() => ({
  current: { data: undefined as unknown, isLoading: false, isError: false, refetch: vi.fn() },
}));

vi.mock('../../../api/nodeHooks', () => ({
  useNodeVersion: () => versionQuery.current,
  useNodeVersions: () => ({ data: [], isLoading: false, isError: false, refetch: vi.fn() }),
}));
vi.mock('../../../api/presetHooks', () => ({
  useNodePresets: () => ({ data: [], isLoading: false, isError: false }),
}));
vi.mock('../../presets/PresetPicker', () => ({ PresetPicker: () => null }));
vi.mock('../../presets/PresetProvenanceChip', () => ({ PresetProvenanceChip: () => null }));
vi.mock('../../presets/SaveAsPresetDialog', () => ({ SaveAsPresetDialog: () => null }));
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: () => <textarea />,
  JsonEditor: () => <textarea />,
}));

const FR = {
  title: 'Envoyer un webhook',
  summary: 'Publie un événement JSON vers une URL.',
  'parameters.url.label': 'Adresse',
  'parameters.url.help': 'Le point de terminaison HTTPS visé.',
  'connections.outputs.response.label': 'Réponse',
  'release.notes': 'Première version.',
};

const VERSION = {
  nodeId: 'send-webhook',
  version: '1.0.1',
  title: 'Send Webhook',
  summary: 'Posts a JSON event to a URL.',
  description: 'Posts a JSON event.',
  icon: 'Webhook',
  readmeMarkdown: '# Send Webhook',
  readmeTranslations: { fr: '# Envoyer un webhook' },
  translations: { fr: FR },
  connections: { inputs: [], outputs: [{ name: 'response', kinds: ['data'], label: 'Response' }] },
  configSchema: {},
  parameters: [
    { name: 'url', type: 'text', label: 'URL', required: true, help: 'The HTTPS endpoint.' },
  ],
} as unknown as NodeVersion;

const SUMMARY = {
  nodeId: 'send-webhook',
  category: 'integration',
  title: 'Send Webhook',
  summary: 'Posts a JSON event to a URL.',
  description: 'Posts a JSON event.',
  icon: 'Webhook',
  latestVersion: '1.0.1',
  deprecated: false,
  executionPattern: 'lambda',
  tags: [],
  updatedAt: '',
  connections: { inputs: [], outputs: [{ name: 'response', label: 'Response' }] },
  summaryTranslations: {
    fr: {
      title: FR.title,
      summary: FR.summary,
      'connections.outputs.response.label': 'Réponse',
    },
  },
} as unknown as NodeSummary;

beforeEach(async () => {
  versionQuery.current = { data: VERSION, isLoading: false, isError: false, refetch: vi.fn() };
  await act(async () => {
    await i18n.changeLanguage('fr');
  });
});

afterEach(async () => {
  resetManifestText();
  await act(async () => {
    await i18n.changeLanguage('en');
  });
});

describe('localized node text', () => {
  it('the panel shows the French summary, label and help', () => {
    const store = useWorkflowStore.getState();
    store.actions.resetWorkflow();
    store.actions.addNode(toAddNodeSpec(SUMMARY), { x: 0, y: 0 });
    const id = useWorkflowStore.getState().nodes[0]!.id;
    render(<NodePanel isOpen onClose={vi.fn()} instanceId={id} />);
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText(FR.summary)).toBeInTheDocument();
    expect(within(dialog).getByRole('textbox', { name: 'Adresse' })).toBeInTheDocument();
    expect(within(dialog).getByText(FR['parameters.url.help'])).toBeInTheDocument();
  });

  it('a node placed under the French UI keeps the English title and alias', () => {
    const store = useWorkflowStore.getState();
    store.actions.resetWorkflow();
    store.actions.addNode(toAddNodeSpec(SUMMARY), { x: 0, y: 0 });
    const placed = useWorkflowStore.getState().nodes[0]!.data;
    expect(placed.label).toBe('Send Webhook');
    expect(String(placed.alias ?? '')).not.toMatch(/envoyer/i);
  });

  it('the hover card shows the French title, summary and port label', () => {
    render(<NodePaletteHoverCard node={SUMMARY} />);
    expect(screen.getByText(FR.title)).toBeInTheDocument();
    expect(screen.getByText(FR.summary)).toBeInTheDocument();
    expect(screen.getByText('Réponse')).toBeInTheDocument();
  });

  it('Settings › Nodes shows the French title and summary', () => {
    const column = buildNodeColumns((k) => k).find((c) => c.id === 'title')!;
    const Cell = column.cell as (ctx: { row: { original: NodeSummary } }) => ReactElement;
    render(<Cell row={{ original: SUMMARY }} />);
    expect(screen.getByText(FR.title)).toBeInTheDocument();
    expect(screen.getByText(FR.summary)).toBeInTheDocument();
  });

  it('the version history shows French release notes', () => {
    render(
      <VersionHistoryList
        versions={[{ version: '1.0.1', releaseNotes: 'First release.', translations: { fr: FR } }]}
      />
    );
    expect(screen.getByText('Première version.')).toBeInTheDocument();
  });

  it("the preset library shows a system preset's French name and description", () => {
    const column = buildPresetColumns((k) => k).find((c) => c.id === 'name')!;
    const Cell = column.cell as (ctx: { row: { original: NodePreset } }) => ReactElement;
    const preset = {
      presetId: 'fast',
      nodeId: 'send-webhook',
      name: 'Fast',
      description: 'Quick delivery',
      translations: { fr: { name: 'Rapide', description: 'Livraison rapide' } },
    } as unknown as NodePreset;
    render(<Cell row={{ original: preset }} />);
    expect(screen.getByText('Rapide')).toBeInTheDocument();
    expect(screen.getByText('Livraison rapide')).toBeInTheDocument();
  });
});

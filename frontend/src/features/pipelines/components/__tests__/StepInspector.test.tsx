/**
 * StepInspector — Unit Tests.
 *
 * The central claim under test is that the tab set is DERIVED FROM THE DATA. A
 * hardcoded tab set is what produced the original bug: an "Input" tab existed
 * for every step even though only the entry node writes input.json, so most
 * steps offered a view that resolved to nothing.
 *
 * The other invariants:
 *   - Logs are available for ANY status, not only failures. A succeeded step with
 *     suspicious output is exactly when logs matter.
 *   - Without `pipelines:read_logs` the Logs tab is ABSENT, not present-and-403.
 *   - A running step tails; a finished one does not.
 *   - A deep link to a tab this step does not have lands somewhere real.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

const { useStepArtifactsMock, permissionsMock, logViewerMock } = vi.hoisted(() => ({
  useStepArtifactsMock: vi.fn(),
  permissionsMock: vi.fn(),
  logViewerMock: vi.fn(),
}));

vi.mock('../../api/executions', () => ({
  useStepArtifacts: useStepArtifactsMock,
}));

vi.mock('@/authorization/hooks/usePipelinePermissions', () => ({
  usePipelinePermissions: permissionsMock,
}));

vi.mock('../StepLogViewer', () => ({
  StepLogViewer: (props: Record<string, unknown>) => {
    logViewerMock(props);
    return <div data-testid="log-viewer" />;
  },
}));

import { StepInspector } from '../StepInspector';
import {
  buildTabs,
  documentLabelKey,
  documentTabId,
  resolveActiveTab,
} from '../stepInspectorModel';
import type { StepDocument } from '../../api/executions';

function doc(overrides: Partial<StepDocument> = {}): StepDocument {
  return {
    role: 'output',
    label: 'Output',
    kind: 'structured',
    uri: 's3://b/executions/t/p/e/nodes/n/output.json',
    contentType: 'application/json',
    sizeBytes: 12,
    inline: { ok: true },
    ...overrides,
  };
}

function artifacts(overrides: Record<string, unknown> = {}) {
  return {
    data: {
      executionId: 'e1',
      stepName: 'StepA',
      attempt: 0,
      retained: true,
      reused: false,
      reusedFromExecutionId: null,
      documents: [doc()],
      upstream: [],
      ...overrides,
    },
    isLoading: false,
    error: null,
  };
}

function renderInspector(props: Record<string, unknown> = {}) {
  return render(
    <StepInspector
      pipelineId="p1"
      executionId="e1"
      step={{ stepName: 'StepA', attempt: 0, status: 'succeeded' }}
      {...props}
    />
  );
}

describe('StepInspector', () => {
  beforeEach(() => {
    useStepArtifactsMock.mockReset();
    permissionsMock.mockReset();
    logViewerMock.mockReset();
    useStepArtifactsMock.mockReturnValue(artifacts());
    permissionsMock.mockReturnValue({ canReadLogs: true });
  });

  it('offers logs for a SUCCEEDED step, not only for failures', () => {
    renderInspector({ step: { stepName: 'StepA', attempt: 0, status: 'succeeded' } });
    expect(screen.getByTestId('inspector-tab-logs')).toBeInTheDocument();
  });

  it('omits the Logs tab entirely without read_logs permission', () => {
    // A tab that always 403s teaches an operator to distrust the whole UI.
    permissionsMock.mockReturnValue({ canReadLogs: false });
    renderInspector();
    expect(screen.queryByTestId('inspector-tab-logs')).not.toBeInTheDocument();
  });

  it('grows one tab per document the step actually recorded', () => {
    useStepArtifactsMock.mockReturnValue(
      artifacts({
        documents: [
          doc({ role: 'output' }),
          doc({ role: 'config', label: 'Resolved config' }),
          doc({ role: 'error', label: 'Error' }),
        ],
      })
    );
    renderInspector();

    expect(screen.getByTestId('inspector-tab-doc:output:0')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-tab-doc:config:1')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-tab-doc:error:2')).toBeInTheDocument();
  });

  it('has NO Input tab for a step that never had an input.json', () => {
    // Every node but the entry node assembles its input from upstream output,
    // so an always-present Input tab would resolve to nothing.
    renderInspector();
    expect(screen.queryByTestId('inspector-tab-doc:input:0')).not.toBeInTheDocument();
  });

  it('shows an Input tab when the step DID record one', () => {
    useStepArtifactsMock.mockReturnValue(
      artifacts({ documents: [doc({ role: 'input', label: 'Input' }), doc()] })
    );
    renderInspector();
    expect(screen.getByTestId('inspector-tab-doc:input:0')).toBeInTheDocument();
  });

  it('renders the first document body without a click', () => {
    renderInspector();
    expect(screen.getByTestId('document-renderer')).toBeInTheDocument();
  });

  it('does not mount the log viewer until its tab is selected', async () => {
    renderInspector();
    expect(logViewerMock).not.toHaveBeenCalled();

    await userEvent.click(screen.getByTestId('inspector-tab-logs'));

    expect(logViewerMock).toHaveBeenCalledWith(
      expect.objectContaining({ stepName: 'StepA', attempt: 0, enabled: true })
    );
  });

  it('tails a running step', async () => {
    renderInspector({ step: { stepName: 'StepA', attempt: 0, status: 'running' } });
    await userEvent.click(screen.getByTestId('inspector-tab-logs'));
    expect(logViewerMock).toHaveBeenCalledWith(expect.objectContaining({ live: true }));
  });

  it('does not tail a finished step', async () => {
    renderInspector({ step: { stepName: 'StepA', attempt: 0, status: 'failed' } });
    await userEvent.click(screen.getByTestId('inspector-tab-logs'));
    expect(logViewerMock).toHaveBeenCalledWith(expect.objectContaining({ live: false }));
  });

  it("requests the documents for the step's own attempt", () => {
    renderInspector({ step: { stepName: 'StepA', attempt: 2, status: 'failed' } });
    expect(useStepArtifactsMock).toHaveBeenCalledWith(
      'p1',
      'e1',
      'StepA',
      expect.objectContaining({ attempt: 2 })
    );
  });

  it('opts into discovery so service-produced media is listed', () => {
    // A step's manifest lists only what the NODE reported. Media generated for the
    // step by an AWS service — MediaConvert proxies, extracted frames, WebVTT —
    // lands in the execution prefix and is in no manifest, so without discovery a
    // video step renders its JSON and none of its actual video or frames.
    renderInspector();
    expect(useStepArtifactsMock).toHaveBeenCalledWith(
      'p1',
      'e1',
      expect.any(String),
      expect.objectContaining({ discover: true })
    );
  });

  it('honours a deep-linked tab', () => {
    renderInspector({ defaultTab: 'logs' });
    expect(screen.getByTestId('log-viewer')).toBeInTheDocument();
  });

  it('falls back to a real tab when the deep link names one that is absent', () => {
    permissionsMock.mockReturnValue({ canReadLogs: false });
    renderInspector({ defaultTab: 'logs' });
    // Lands on the first document rather than an empty panel.
    expect(screen.getByTestId('document-renderer')).toBeInTheDocument();
  });

  it('reports tab changes so a container can sync the URL', async () => {
    const onTabChange = vi.fn();
    renderInspector({ onTabChange });

    await userEvent.click(screen.getByTestId('inspector-tab-logs'));
    expect(onTabChange).toHaveBeenCalledWith('logs');
  });

  it('surfaces the upstream steps that fed this one', () => {
    useStepArtifactsMock.mockReturnValue(
      artifacts({ upstream: [{ alias: 'fetch_asset', stepName: 'fetch_asset' }] })
    );
    renderInspector();
    expect(screen.getByTestId('inspector-tab-upstream')).toBeInTheDocument();
  });

  it('has no Upstream tab for an entry node', () => {
    renderInspector();
    expect(screen.queryByTestId('inspector-tab-upstream')).not.toBeInTheDocument();
  });

  it('says the files aged out rather than showing an empty document set', () => {
    useStepArtifactsMock.mockReturnValue(artifacts({ documents: [], retained: false }));
    renderInspector();
    expect(screen.getByTestId('documents-not-retained')).toBeInTheDocument();
  });

  it('reports "nothing recorded" when there is genuinely nothing to show', () => {
    permissionsMock.mockReturnValue({ canReadLogs: false });
    useStepArtifactsMock.mockReturnValue(artifacts({ documents: [] }));
    renderInspector();
    expect(screen.getByTestId('inspector-nothing')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_EMPTY'
    );
  });

  it('distinguishes a load failure from an empty step', () => {
    permissionsMock.mockReturnValue({ canReadLogs: false });
    useStepArtifactsMock.mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('boom'),
    });
    renderInspector();
    expect(screen.getByTestId('inspector-nothing')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.INSPECTOR_ERROR'
    );
  });
});

// Pure tab model

describe('buildTabs', () => {
  it('puts documents before logs — "what happened" before "why"', () => {
    const tabs = buildTabs({ documents: [doc()], upstreamCount: 0, canReadLogs: true });
    expect(tabs.map((tab) => tab.id)).toEqual(['doc:output:0', 'logs']);
  });

  it('gives every artifact its own tab id even when the role repeats', () => {
    const tabs = buildTabs({
      documents: [doc({ role: 'artifact' }), doc({ role: 'artifact' })],
      upstreamCount: 0,
      canReadLogs: false,
    });
    expect(new Set(tabs.map((tab) => tab.id)).size).toBe(2);
  });

  it('appends Upstream only when there is an upstream step', () => {
    expect(
      buildTabs({ documents: [doc()], upstreamCount: 1, canReadLogs: false }).map((tab) => tab.id)
    ).toEqual(['doc:output:0', 'upstream']);
    expect(
      buildTabs({ documents: [doc()], upstreamCount: 0, canReadLogs: false }).map((tab) => tab.id)
    ).toEqual(['doc:output:0']);
  });

  it('returns nothing when the step recorded nothing and logs are denied', () => {
    expect(buildTabs({ documents: [], upstreamCount: 0, canReadLogs: false })).toEqual([]);
  });
});

describe('documentLabelKey', () => {
  it('translates a known role', () => {
    expect(documentLabelKey('config')).toBe('PIPELINES.EXECUTIONS.DETAIL.DOCUMENT_ROLES.CONFIG');
  });

  it('returns null for an unknown role so the server label is used instead', () => {
    // Rendering a raw i18n key at the user is worse than showing the label the
    // API already computed for the document.
    expect(documentLabelKey('thumbnail_sheet')).toBeNull();
  });
});

describe('resolveActiveTab', () => {
  const tabs = buildTabs({ documents: [doc()], upstreamCount: 0, canReadLogs: true });

  it('honours a deep link that names a tab this step has', () => {
    expect(resolveActiveTab(tabs, 'logs')).toBe('logs');
  });

  it('falls back to the first tab when the deep link names an absent one', () => {
    expect(resolveActiveTab(tabs, 'doc:input:0')).toBe('doc:output:0');
  });

  it('is undefined when there are no tabs at all', () => {
    expect(resolveActiveTab([], 'logs')).toBeUndefined();
  });
});

describe('documentTabId', () => {
  it('is stable for the same document at the same position', () => {
    expect(documentTabId(doc(), 3)).toBe('doc:output:3');
  });
});

describe('StepInspector artifact tab labels', () => {
  // A step can produce dozens of artifacts (a proxy, a carrier, every extracted
  // video frame). Labelling them all by their role gave 17 tabs reading "Artifact",
  // which is unusable even though each one resolved correctly. Singular roles keep
  // the role name; artifacts use the server's label, which is the filename.
  beforeEach(() => {
    useStepArtifactsMock.mockReset();
    permissionsMock.mockReset();
    logViewerMock.mockReset();
    permissionsMock.mockReturnValue({ canReadLogs: true });
  });

  it('names each artifact tab by its filename, not its role', () => {
    useStepArtifactsMock.mockReturnValue({
      data: {
        retained: true,
        upstream: [],
        documents: [
          { role: 'output', label: 'Output', kind: 'structured', uri: 's3://b/o.json', inline: {} },
          {
            role: 'artifact',
            label: 'qa-video_proxy.mp4',
            kind: 'video',
            uri: 's3://b/p.mp4',
            url: 'https://signed/p.mp4',
          },
          {
            role: 'artifact',
            label: 'qa-videoframe_.0000003.jpg',
            kind: 'image',
            uri: 's3://b/f3.jpg',
            url: 'https://signed/f3.jpg',
          },
        ],
      },
      isLoading: false,
      error: null,
    });

    renderInspector();
    const labels = screen.getAllByRole('tab').map((t) => t.textContent);
    expect(labels).toContain('qa-video_proxy.mp4');
    expect(labels).toContain('qa-videoframe_.0000003.jpg');
    // Two artifacts must not collapse to one repeated name.
    const artifactLabels = labels.filter((l) => l?.includes('qa-'));
    expect(new Set(artifactLabels).size).toBe(2);
  });

  it('still uses the role name for singular document roles', () => {
    useStepArtifactsMock.mockReturnValue({
      data: {
        retained: true,
        upstream: [],
        documents: [
          {
            role: 'output',
            label: 'some-server-label.json',
            kind: 'structured',
            uri: 's3://b/o.json',
            inline: {},
          },
        ],
      },
      isLoading: false,
      error: null,
    });

    renderInspector();
    const labels = screen.getAllByRole('tab').map((t) => t.textContent);
    // "output" appears once per step, so its role identifies it better than a filename.
    expect(labels).not.toContain('some-server-label.json');
  });

  it('falls back to the label when an artifact has no filename', () => {
    useStepArtifactsMock.mockReturnValue({
      data: {
        retained: true,
        upstream: [],
        documents: [
          { role: 'artifact', label: '', kind: 'other', uri: 's3://b/x.bin', url: 'https://s/x' },
        ],
      },
      isLoading: false,
      error: null,
    });

    renderInspector();
    // Must not crash or render an empty tab with no accessible name at all.
    expect(screen.getAllByRole('tab').length).toBeGreaterThan(0);
  });
});

describe('StepInspector — use in another node', () => {
  beforeEach(() => {
    useStepArtifactsMock.mockReset();
    permissionsMock.mockReturnValue({ canReadLogs: false });
  });

  it('lists the output fields, each copying the exact reference', async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
    useStepArtifactsMock.mockReturnValue(
      artifacts({
        alias: 'transcribe',
        documents: [doc({ inline: { transcript: { text: 'hi' } } })],
      })
    );
    renderInspector();
    expect(screen.getByTestId('referenceable-fields')).toHaveTextContent('"hi"');
    await user.click(screen.getByRole('button', { name: /transcribe\.output\.transcript\.text/ }));
    expect(writeText).toHaveBeenCalledWith('{{nodes.transcribe.output.transcript.text}}');
  });

  it('offers nothing when the alias is unknown — never a guessed reference', () => {
    useStepArtifactsMock.mockReturnValue(artifacts({ alias: null }));
    renderInspector();
    expect(screen.queryByTestId('referenceable-fields')).not.toBeInTheDocument();
  });

  it('offers nothing on documents other than the output', () => {
    useStepArtifactsMock.mockReturnValue(
      artifacts({ alias: 'x', documents: [doc({ role: 'config', label: 'Config' })] })
    );
    renderInspector();
    expect(screen.queryByTestId('referenceable-fields')).not.toBeInTheDocument();
  });
});

describe('StepInspector — calls', () => {
  beforeEach(() => {
    useStepArtifactsMock.mockReset();
    permissionsMock.mockReturnValue({ canReadLogs: false });
  });

  it('gives a calls document its own tab, rendered as a call list', async () => {
    useStepArtifactsMock.mockReturnValue(
      artifacts({
        documents: [
          doc(),
          doc({
            role: 'calls',
            label: 'Calls',
            uri: 's3://b/executions/t/p/e/nodes/n/calls.json',
            inline: { calls: [{ kind: 'aws', target: 's3', operation: 'GetObject', status: 200 }] },
          }),
        ],
      })
    );
    renderInspector();
    const user = userEvent.setup();
    await user.click(screen.getByTestId('inspector-tab-doc:calls:1'));
    expect(screen.getByTestId('calls-renderer')).toHaveTextContent('GetObject');
  });
});

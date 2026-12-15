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
  fileName,
  resolveActiveFile,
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

  it('puts every produced file under one Files tab, each with its own id', () => {
    const tabs = buildTabs({
      documents: [doc(), doc({ role: 'artifact' }), doc({ role: 'artifact' })],
      upstreamCount: 0,
      canReadLogs: true,
    });
    // One tab for the files however many there are, and Logs is not behind them.
    expect(tabs.map((tab) => tab.id)).toEqual(['doc:output:0', 'files', 'logs']);
    const files = tabs.find((tab) => tab.kind === 'files');
    expect(files?.kind === 'files' && files.files.map((file) => file.id)).toEqual([
      'doc:artifact:1',
      'doc:artifact:2',
    ]);
  });

  it("puts the host's overview first, only when the host supplies one", () => {
    const base = { documents: [doc()], upstreamCount: 0, canReadLogs: true };
    expect(buildTabs(base).map((tab) => tab.id)).toEqual(['doc:output:0', 'logs']);
    expect(buildTabs({ ...base, hasOverview: true }).map((tab) => tab.id)).toEqual([
      'overview',
      'doc:output:0',
      'logs',
    ]);
  });

  it('has no Files tab for a step that produced no files', () => {
    const tabs = buildTabs({ documents: [doc()], upstreamCount: 0, canReadLogs: false });
    expect(tabs.some((tab) => tab.kind === 'files')).toBe(false);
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

  it('opens on the evidence, not the overview — which is a tab to go to', () => {
    const withOverview = buildTabs({
      documents: [doc()],
      upstreamCount: 0,
      canReadLogs: true,
      hasOverview: true,
    });
    expect(resolveActiveTab(withOverview, undefined)).toBe('doc:output:0');
    expect(resolveActiveTab(withOverview, 'overview')).toBe('overview');
  });

  it('opens the Files tab for a link that names one file', () => {
    // A link made when each file was its own tab must still land on that file.
    const withFiles = buildTabs({
      documents: [doc(), doc({ role: 'artifact', label: 'a.jpg' })],
      upstreamCount: 0,
      canReadLogs: true,
    });
    expect(resolveActiveTab(withFiles, 'doc:artifact:1')).toBe('files');
    // …and falls back like any other absent tab when the step has no files.
    expect(resolveActiveTab(tabs, 'doc:artifact:1')).toBe('doc:output:0');
  });
});

describe('resolveActiveFile', () => {
  const files = [
    { id: 'doc:artifact:1', document: doc({ role: 'artifact', label: 'a.jpg' }) },
    { id: 'doc:artifact:2', document: doc({ role: 'artifact', label: 'b.jpg' }) },
  ];

  it('shows the file a link named', () => {
    expect(resolveActiveFile(files, 'doc:artifact:2')?.document.label).toBe('b.jpg');
  });

  it('shows the first file when the link names none, or one this step lacks', () => {
    expect(resolveActiveFile(files, undefined)?.document.label).toBe('a.jpg');
    expect(resolveActiveFile(files, 'doc:artifact:9')?.document.label).toBe('a.jpg');
  });
});

describe('fileName', () => {
  it('uses the label, else the last segment of where the file is stored', () => {
    expect(fileName(doc({ label: 'proxy.mp4' }))).toBe('proxy.mp4');
    expect(fileName(doc({ label: '', uri: 's3://b/x/frame_0003.jpg' }))).toBe('frame_0003.jpg');
  });
});

describe('documentTabId', () => {
  it('is stable for the same document at the same position', () => {
    expect(documentTabId(doc(), 3)).toBe('doc:output:3');
  });
});

describe('StepInspector — Files tab', () => {
  // A step can produce dozens of files (a proxy, a carrier, every extracted video
  // frame). A tab each wrapped the strip over several rows and left Logs behind all
  // of them. They are one tab now: a list by filename, and one preview.
  const frame = (n: number) => ({
    role: 'artifact',
    label: `qa-videoframe_.000000${n}.jpg`,
    kind: 'image',
    uri: `s3://b/f${n}.jpg`,
    url: `https://signed/f${n}.jpg`,
    contentType: 'image/jpeg',
    sizeBytes: 2048,
  });

  function withFiles(documents: unknown[]) {
    useStepArtifactsMock.mockReturnValue({
      data: { retained: true, upstream: [], documents },
      isLoading: false,
      error: null,
    });
  }

  beforeEach(() => {
    useStepArtifactsMock.mockReset();
    permissionsMock.mockReset();
    logViewerMock.mockReset();
    permissionsMock.mockReturnValue({ canReadLogs: true });
  });

  it('gives many files one tab, not one tab each', () => {
    withFiles([
      { role: 'output', label: 'Output', kind: 'structured', uri: 's3://b/o.json', inline: {} },
      ...[1, 2, 3, 4, 5].map(frame),
    ]);
    renderInspector();
    // Output, Files, Logs — whatever the number of files.
    expect(screen.getAllByRole('tab')).toHaveLength(3);
    expect(screen.getByTestId('inspector-tab-files')).toHaveTextContent('5');
  });

  it('lists the files by filename and previews the first', async () => {
    withFiles([frame(1), frame(2)]);
    renderInspector();
    await userEvent.click(screen.getByTestId('inspector-tab-files'));

    const rows = screen.getAllByTestId('inspector-file');
    expect(rows.map((row) => row.textContent)).toEqual([
      expect.stringContaining('qa-videoframe_.0000001.jpg'),
      expect.stringContaining('qa-videoframe_.0000002.jpg'),
    ]);
    expect(rows[0]).toHaveAttribute('aria-current', 'true');
    expect(screen.getByTestId('document-image')).toHaveAttribute('src', 'https://signed/f1.jpg');
  });

  it('previews the file the reader picks and reports it for the link', async () => {
    const onTabChange = vi.fn();
    withFiles([frame(1), frame(2)]);
    renderInspector({ onTabChange });
    await userEvent.click(screen.getByTestId('inspector-tab-files'));
    // Opening the tab names the file on show, not just "files".
    expect(onTabChange).toHaveBeenLastCalledWith('doc:artifact:0');

    await userEvent.click(screen.getAllByTestId('inspector-file')[1]);
    expect(screen.getByTestId('document-image')).toHaveAttribute('src', 'https://signed/f2.jpg');
    expect(onTabChange).toHaveBeenLastCalledWith('doc:artifact:1');
  });

  it('opens straight on a linked file', () => {
    withFiles([frame(1), frame(2)]);
    renderInspector({ defaultTab: 'doc:artifact:1' });
    expect(screen.getByTestId('document-image')).toHaveAttribute('src', 'https://signed/f2.jpg');
  });

  it('still uses the role name for singular document roles', () => {
    withFiles([
      {
        role: 'output',
        label: 'some-server-label.json',
        kind: 'structured',
        uri: 's3://b/o.json',
        inline: {},
      },
    ]);
    renderInspector();
    const labels = screen.getAllByRole('tab').map((t) => t.textContent);
    // "output" appears once per step, so its role identifies it better than a filename.
    expect(labels).not.toContain('some-server-label.json');
  });

  it('names a file that has no label by where it is stored', async () => {
    withFiles([
      { role: 'artifact', label: '', kind: 'other', uri: 's3://b/x.bin', url: 'https://s/x' },
    ]);
    renderInspector();
    await userEvent.click(screen.getByTestId('inspector-tab-files'));
    // Must not render a nameless row.
    expect(screen.getByTestId('inspector-file')).toHaveTextContent('x.bin');
  });
});

describe('StepInspector — upstream links', () => {
  beforeEach(() => {
    useStepArtifactsMock.mockReset();
    permissionsMock.mockReset();
    permissionsMock.mockReturnValue({ canReadLogs: false });
    useStepArtifactsMock.mockReturnValue(
      artifacts({ upstream: [{ alias: 'fetch_asset', stepName: 'fetch_asset' }] })
    );
  });

  it('goes to the upstream step when the container can take the reader there', async () => {
    const onSelectStep = vi.fn();
    renderInspector({ onSelectStep });
    await userEvent.click(screen.getByTestId('inspector-tab-upstream'));
    await userEvent.click(screen.getByTestId('upstream-link'));
    expect(onSelectStep).toHaveBeenCalledWith('fetch_asset');
  });

  it('shows a plain label, not a dead link, when it cannot', async () => {
    renderInspector();
    await userEvent.click(screen.getByTestId('inspector-tab-upstream'));
    expect(screen.queryByTestId('upstream-link')).not.toBeInTheDocument();
    expect(screen.getByTestId('inspector-upstream')).toHaveTextContent('fetch_asset');
  });
});

describe('StepInspector — use in another node', () => {
  beforeEach(() => {
    useStepArtifactsMock.mockReset();
    permissionsMock.mockReturnValue({ canReadLogs: false });
  });

  it('shows the output as JSON first, with the field list one switch away', async () => {
    const user = userEvent.setup();
    useStepArtifactsMock.mockReturnValue(
      artifacts({
        alias: 'transcribe',
        documents: [doc({ inline: { transcript: { text: 'hi' } } })],
      })
    );
    renderInspector();
    // The run's output is what the screen is for: the authoring aid is not
    // on screen until it is asked for.
    expect(screen.getByTestId('document-renderer')).toBeInTheDocument();
    expect(screen.queryByTestId('referenceable-fields')).not.toBeInTheDocument();

    await user.click(screen.getByTestId('output-view-fields'));
    // One view of the output at a time — the list replaces the JSON, it does
    // not sit under it.
    expect(screen.getByTestId('referenceable-fields')).toBeInTheDocument();
    expect(screen.queryByTestId('document-renderer')).not.toBeInTheDocument();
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
    await user.click(screen.getByTestId('output-view-fields'));
    expect(screen.getByTestId('referenceable-fields')).toHaveTextContent('"hi"');
    await user.click(screen.getByRole('button', { name: /transcribe\.output\.transcript\.text/ }));
    expect(writeText).toHaveBeenCalledWith('{{nodes.transcribe.output.transcript.text}}');
  });

  it('offers nothing when the alias is unknown — never a guessed reference', () => {
    useStepArtifactsMock.mockReturnValue(artifacts({ alias: null }));
    renderInspector();
    // No switch at all: there is nothing honest to put behind it.
    expect(screen.queryByTestId('output-view-fields')).not.toBeInTheDocument();
    expect(screen.queryByTestId('referenceable-fields')).not.toBeInTheDocument();
  });

  it('offers nothing on documents other than the output', () => {
    useStepArtifactsMock.mockReturnValue(
      artifacts({ alias: 'x', documents: [doc({ role: 'config', label: 'Config' })] })
    );
    renderInspector();
    expect(screen.queryByTestId('output-view-fields')).not.toBeInTheDocument();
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

describe('StepInspector — overview tab', () => {
  beforeEach(() => {
    useStepArtifactsMock.mockReset();
    permissionsMock.mockReset();
    permissionsMock.mockReturnValue({ canReadLogs: false });
    useStepArtifactsMock.mockReturnValue(artifacts());
  });

  it('has no Overview tab unless the host supplies one', () => {
    renderInspector();
    expect(screen.queryByTestId('inspector-tab-overview')).not.toBeInTheDocument();
  });

  it("shows the host's summary as a tab, and opens on the output", async () => {
    renderInspector({ overview: <p data-testid="the-overview">ran at noon</p> });
    expect(screen.getByTestId('inspector-tab-overview')).toBeInTheDocument();
    expect(screen.queryByTestId('the-overview')).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId('inspector-tab-overview'));
    expect(screen.getByTestId('the-overview')).toHaveTextContent('ran at noon');
  });

  it('shows the summary even when the step recorded nothing', () => {
    useStepArtifactsMock.mockReturnValue(artifacts({ documents: [] }));
    renderInspector({ overview: <p data-testid="the-overview">ran at noon</p> });
    expect(screen.getByTestId('the-overview')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-nothing')).toBeInTheDocument();
  });

  it('shows the summary while the documents are still loading', () => {
    useStepArtifactsMock.mockReturnValue({ data: undefined, isLoading: true, error: null });
    renderInspector({ overview: <p data-testid="the-overview">ran at noon</p> });
    expect(screen.getByTestId('the-overview')).toBeInTheDocument();
  });
});

/**
 * Reference picker — values from the last run.
 *
 * A declared field says a value exists; the last run says what it looks like.
 * Three things are pinned here:
 *   - it costs nothing until asked for: no request before the switch is on, and
 *     none at all where there is no saved pipeline to read;
 *   - a value is shown only against the path a reference would resolve;
 *   - a step with no output in that run says so, instead of a silent blank.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, renderHook, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const { lastRunMock, samplesMock } = vi.hoisted(() => ({
  lastRunMock: vi.fn(),
  samplesMock: vi.fn(),
}));

vi.mock('../api/lastRunHooks', () => ({
  useLastRun: lastRunMock,
  useLastRunSamples: samplesMock,
}));

import { ReferencePicker, type UpstreamNode } from '../components/ReferencePicker';
import { LastRunContext } from '../context/lastRunContext';
import { useCanvasPreferencesActions } from '../store/canvasPreferencesStore';
import { lastRunSamples } from '../utils/lastRunValues';

const UPSTREAM: UpstreamNode[] = [
  {
    id: 'n_proxy',
    alias: 'audio_proxy',
    label: 'Audio Proxy',
    nodeType: 'audio-proxy',
    kindColor: '#38bdf8',
    fields: [
      { path: 'asset_id', type: 'string', description: 'The asset this ran on' },
      { path: 'proxy.uri', type: 'string', description: 'Where the proxy landed' },
    ],
    undeclared: false,
  },
];

function renderPicker(pipelineId: string | null = 'p1') {
  return render(
    <LastRunContext.Provider value={pipelineId ? { pipelineId } : null}>
      <ReferencePicker upstream={UPSTREAM} onInsert={vi.fn()} onClose={vi.fn()} />
    </LastRunContext.Provider>
  );
}

function setShow(show: boolean) {
  const { result } = renderHook(() => useCanvasPreferencesActions());
  act(() => result.current.setShowLastRunValues(show));
}

describe('reference picker — values from the last run', () => {
  beforeEach(() => {
    localStorage.clear();
    setShow(false);
    lastRunMock.mockReset();
    samplesMock.mockReset();
    lastRunMock.mockReturnValue({
      run: { executionId: 'e1', status: 'succeeded', startTime: '2026-08-08T10:00:00Z' },
      isLoading: false,
      isError: false,
    });
    samplesMock.mockReturnValue({
      samples: new Map([
        ['asset_id', '"a-123"'],
        ['proxy.uri', '"s3://bucket/proxy.mp3"'],
      ]),
      isLoading: false,
    });
  });

  it('reads nothing until the reader asks for it', () => {
    renderPicker();
    expect(screen.getByTestId('reference-last-run-toggle')).not.toBeChecked();
    expect(lastRunMock).not.toHaveBeenCalled();
    expect(samplesMock).not.toHaveBeenCalled();
    expect(screen.queryByTestId('reference-last-value')).not.toBeInTheDocument();
  });

  it('is not offered where there is no saved pipeline to read', () => {
    setShow(true);
    renderPicker(null);
    expect(screen.queryByTestId('reference-last-run-toggle')).not.toBeInTheDocument();
    expect(lastRunMock).not.toHaveBeenCalled();
  });

  it('shows each field with the value the last run produced, and says which run', async () => {
    renderPicker();
    await userEvent.click(screen.getByTestId('reference-last-run-toggle'));

    expect(screen.getByTestId('reference-last-run-source')).toBeInTheDocument();
    expect(screen.getAllByTestId('reference-last-value').map((el) => el.textContent)).toEqual([
      '"a-123"',
      '"s3://bucket/proxy.mp3"',
    ]);
    // The step is read by the alias a reference uses, in the run that was found.
    expect(samplesMock).toHaveBeenCalledWith('p1', 'e1', 'audio_proxy');
  });

  it('remembers the choice for the next time the picker opens', async () => {
    const first = renderPicker();
    await userEvent.click(screen.getByTestId('reference-last-run-toggle'));
    first.unmount();

    renderPicker();
    expect(screen.getByTestId('reference-last-run-toggle')).toBeChecked();
  });

  it('says so when the step has no output in that run', () => {
    setShow(true);
    samplesMock.mockReturnValue({ samples: null, isLoading: false });
    renderPicker();
    expect(screen.getByTestId('reference-last-run-no-output')).toBeInTheDocument();
    expect(screen.queryByTestId('reference-last-value')).not.toBeInTheDocument();
  });

  it('does not claim a step is missing output while the read is still under way', () => {
    setShow(true);
    samplesMock.mockReturnValue({ samples: null, isLoading: true });
    renderPicker();
    expect(screen.queryByTestId('reference-last-run-no-output')).not.toBeInTheDocument();
  });

  it('still inserts the reference when a field with a value is clicked', async () => {
    setShow(true);
    const onInsert = vi.fn();
    render(
      <LastRunContext.Provider value={{ pipelineId: 'p1' }}>
        <ReferencePicker upstream={UPSTREAM} onInsert={onInsert} onClose={vi.fn()} />
      </LastRunContext.Provider>
    );
    await userEvent.click(screen.getByText('asset_id'));
    expect(onInsert).toHaveBeenCalledWith('{{nodes.audio_proxy.output.asset_id}}');
  });
});

describe('lastRunSamples', () => {
  it('keys each value by the path a reference would resolve', () => {
    const samples = lastRunSamples([
      { role: 'config', inline: { ignored: true } },
      { role: 'output', inline: { asset_id: 'a-1', proxy: { uri: 's3://b/p.mp3', size: 12 } } },
    ]);
    expect(samples?.get('asset_id')).toBe('"a-1"');
    expect(samples?.get('proxy.uri')).toBe('"s3://b/p.mp3"');
    expect(samples?.get('proxy.size')).toBe('12');
  });

  it('reads through the `data` envelope, as the runtime does', () => {
    const samples = lastRunSamples([{ role: 'output', inline: { data: { asset_id: 'a-1' } } }]);
    expect(samples?.get('asset_id')).toBe('"a-1"');
  });

  it('is null — not an empty map — when the step recorded no inline output', () => {
    // "Ran and produced no fields" and "has no output here" are different facts.
    expect(lastRunSamples([{ role: 'config', inline: {} }])).toBeNull();
    expect(lastRunSamples([{ role: 'output' }])).toBeNull();
    expect(lastRunSamples(undefined)).toBeNull();
    expect(lastRunSamples([{ role: 'output', inline: {} }])?.size).toBe(0);
  });
});

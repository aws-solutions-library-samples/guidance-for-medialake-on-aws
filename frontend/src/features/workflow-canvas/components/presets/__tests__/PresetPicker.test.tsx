/**
 * PresetPicker — loading / error / empty are three different answers.
 *
 * The picker used to return `null` for all three, so a failing presets API was
 * indistinguishable from "this node type has no presets": no retry hint, no
 * explanation, and the `PICKER.LOADING` / `PICKER.ERROR` strings were unreachable.
 * Empty stays silent on purpose (absent, not present-and-disabled).
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PresetPicker } from '../PresetPicker';
import type { NodePreset } from '../../../api/presetTypes';

const { mockUseNodePresets } = vi.hoisted(() => ({ mockUseNodePresets: vi.fn() }));
vi.mock('../../../api/presetHooks', () => ({ useNodePresets: mockUseNodePresets }));

function makePreset(overrides: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.0.0',
    name: 'Web Proxy 720p',
    description: '',
    icon: '',
    origin: 'system',
    tags: [],
    partial: false,
    configuration: { codec: 'H264' },
    revision: 0,
    latestVersion: '1.0.0',
    deprecated: false,
    createdBy: '',
    createdAt: '',
    updatedAt: '',
    ...overrides,
  };
}

function renderPicker(onApply = vi.fn()) {
  render(
    <PresetPicker
      nodeId="mediaconvert-submit"
      nodeVersion="2.0.0"
      currentValues={{ codec: 'H265', quality: 3 }}
      onApply={onApply}
    />
  );
  return onApply;
}

describe('PresetPicker states', () => {
  beforeEach(() => vi.clearAllMocks());

  it('says it is loading rather than rendering nothing', () => {
    mockUseNodePresets.mockReturnValue({ data: undefined, isLoading: true, isError: false });
    renderPicker();
    expect(screen.getByTestId('preset-picker-loading')).toBeInTheDocument();
  });

  it('reports a failed fetch instead of looking like "no presets"', () => {
    mockUseNodePresets.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    renderPicker();
    // Announced, because the user needs to know the list they are looking at is not
    // the real one — a silent null told them the node had no presets.
    const error = screen.getByTestId('preset-picker-error');
    expect(error).toBeInTheDocument();
    expect(error).toHaveAttribute('role', 'status');
    expect(screen.queryByTestId('preset-picker')).not.toBeInTheDocument();
  });

  it('stays absent when the node genuinely has no applicable presets', () => {
    mockUseNodePresets.mockReturnValue({ data: [], isLoading: false, isError: false });
    renderPicker();
    expect(screen.queryByTestId('preset-picker')).not.toBeInTheDocument();
    expect(screen.queryByTestId('preset-picker-error')).not.toBeInTheDocument();
    expect(screen.queryByTestId('preset-picker-loading')).not.toBeInTheDocument();
  });

  it('renders the picker once presets exist', () => {
    mockUseNodePresets.mockReturnValue({
      data: [makePreset()],
      isLoading: false,
      isError: false,
    });
    renderPicker();
    expect(screen.getByTestId('preset-picker')).toBeInTheDocument();
  });
});

describe('PresetPicker apply', () => {
  beforeEach(() => vi.clearAllMocks());

  it('overlays a partial preset onto the instance values, keeping nested siblings', async () => {
    mockUseNodePresets.mockReturnValue({
      data: [
        makePreset({
          presetId: 'overlay',
          name: 'Overlay',
          partial: true,
          configuration: { input: { source_mode: 'asset_service' } },
        }),
      ],
      isLoading: false,
      isError: false,
    });
    const onApply = vi.fn();
    render(
      <PresetPicker
        nodeId="mediaconvert-submit"
        nodeVersion="2.0.0"
        currentValues={{ input: { source_mode: 'upstream', asset_rendition: 'original' } }}
        onApply={onApply}
      />
    );

    await userEvent.click(screen.getByRole('button'));
    await userEvent.click(await screen.findByRole('option', { name: /overlay/i }));

    expect(onApply).toHaveBeenCalledTimes(1);
    const [values, provenance] = onApply.mock.calls[0];
    // The sibling the preset never mentioned survives — the shallow spread this
    // replaced dropped `asset_rendition` entirely.
    expect(values.input).toEqual({ source_mode: 'asset_service', asset_rendition: 'original' });
    expect(provenance).toMatchObject({ sourcePresetId: 'overlay', sourcePresetOrigin: 'system' });
  });

  it('records no provenance for the synthesized Default', async () => {
    mockUseNodePresets.mockReturnValue({
      data: [makePreset({ presetId: '__default__', name: 'ignored-in-favour-of-i18n' })],
      isLoading: false,
      isError: false,
    });
    const onApply = renderPicker();

    await userEvent.click(screen.getByRole('button'));
    await userEvent.click(await screen.findByRole('option'));

    // The Default is assembled from the node version's defaultValues and is never
    // persisted, so there is no preset identity to point at.
    expect(onApply.mock.calls[0][1]).toBeNull();
  });
});

describe('PresetPicker sunset notice', () => {
  beforeEach(() => vi.clearAllMocks());

  /** A date comfortably in the future / past, so the test never sits on a boundary. */
  const future = new Date(Date.now() + 90 * 24 * 3600 * 1000).toISOString();
  const past = new Date(Date.now() - 90 * 24 * 3600 * 1000).toISOString();

  it('marks a sunset preset in the option list, before it is chosen', async () => {
    mockUseNodePresets.mockReturnValue({
      data: [makePreset({ sunsetAt: future })],
      isLoading: false,
      isError: false,
    });
    renderPicker();

    await userEvent.click(screen.getByRole('button'));
    const option = await screen.findByRole('option');

    // In the OPTION, because a withdrawal date should change which preset you pick
    // and is useless once you already picked one.
    // This suite renders the REAL i18n bundle, so assert the copy a user sees.
    expect(option).toHaveTextContent('Sunset announced');
  });

  it('does not mark a preset with no announcement', async () => {
    mockUseNodePresets.mockReturnValue({
      data: [makePreset()],
      isLoading: false,
      isError: false,
    });
    renderPicker();

    await userEvent.click(screen.getByRole('button'));
    const option = await screen.findByRole('option');

    expect(option).not.toHaveTextContent('Sunset announced');
  });

  it('warns under the control once a sunset preset is applied, and still applies it', async () => {
    mockUseNodePresets.mockReturnValue({
      data: [makePreset({ sunsetAt: future, sunsetNote: 'Use web-proxy-1080p' })],
      isLoading: false,
      isError: false,
    });
    const onApply = renderPicker();

    await userEvent.click(screen.getByRole('button'));
    await userEvent.click(await screen.findByRole('option'));

    // A notice, not a block: announcing a date deliberately does NOT withdraw the
    // preset, so applying it has to keep working.
    expect(onApply).toHaveBeenCalledTimes(1);
    const notice = await screen.findByTestId('preset-picker-sunset');
    expect(notice).toHaveTextContent('This preset has an announced sunset date.');
    // The note is the actionable half — "what to use instead".
    expect(notice).toHaveTextContent('Use web-proxy-1080p');
  });

  it('reads more urgently once the announced date has passed', async () => {
    mockUseNodePresets.mockReturnValue({
      data: [makePreset({ sunsetAt: past })],
      isLoading: false,
      isError: false,
    });
    renderPicker();

    await userEvent.click(screen.getByRole('button'));
    await userEvent.click(await screen.findByRole('option'));

    // Nothing runs on a schedule to withdraw a preset when its date arrives, so
    // "past its stated support date and still selectable" is a real state.
    expect(await screen.findByTestId('preset-picker-sunset')).toHaveTextContent(
      'This preset is past its announced sunset date.'
    );
  });

  it('shows no notice when the selected preset has no sunset', async () => {
    mockUseNodePresets.mockReturnValue({
      data: [makePreset()],
      isLoading: false,
      isError: false,
    });
    renderPicker();

    await userEvent.click(screen.getByRole('button'));
    await userEvent.click(await screen.findByRole('option'));

    expect(screen.queryByTestId('preset-picker-sunset')).not.toBeInTheDocument();
  });
});

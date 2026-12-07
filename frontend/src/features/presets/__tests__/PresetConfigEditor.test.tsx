/**
 * `PresetConfigEditor` — the schema-driven configuration editor.
 *
 * The behaviour that matters is which schema it edits against and what happens when
 * that schema is not available:
 *
 * - the schema comes from the node VERSION the preset targets, not the node's
 *   latest. A preset pinned to 2.0.0 edited against 3.x's schema would be offered
 *   fields its own applicability range excludes;
 * - unparseable JSON must DISABLE the host's submit, not silently save the last
 *   valid object — which is what a naive `try { JSON.parse } catch { ignore }` does;
 * - a schema that cannot be loaded degrades to the raw editor rather than blocking
 *   the edit. The configuration is still editable, just without field-level help.
 */
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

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

const nodeVersionQuery = vi.fn();
vi.mock('@/features/workflow-canvas/api/nodeHooks', () => ({
  useNodeVersion: (nodeId: string, version: string) => nodeVersionQuery(nodeId, version),
}));

vi.mock('@/shared/components/editor', () => ({
  CodeEditor: () => <textarea />,
  JsonEditor: () => <textarea />,
}));

import { PresetConfigEditor } from '../PresetConfigEditor';

function setup({
  value = { codec: 'H_264' },
  nodeVersion = {
    data: {
      parameters: [{ name: 'codec', label: 'codec', type: 'text', default: 'H_264' }],
      configSchema: {},
    },
    isLoading: false,
    isError: false,
  },
  onChange = vi.fn<(configuration: Record<string, unknown>) => void>(),
  onValidityChange = vi.fn<(isValid: boolean) => void>(),
  targetNodeVersion = '2.0.0',
}: {
  value?: Record<string, unknown>;
  nodeVersion?: unknown;
  onChange?: ReturnType<typeof vi.fn<(configuration: Record<string, unknown>) => void>>;
  onValidityChange?: ReturnType<typeof vi.fn<(isValid: boolean) => void>>;
  targetNodeVersion?: string;
} = {}) {
  nodeVersionQuery.mockReturnValue(nodeVersion);
  const utils = render(
    <PresetConfigEditor
      nodeId="mediaconvert-submit"
      targetNodeVersion={targetNodeVersion}
      value={value}
      onChange={onChange}
      onValidityChange={onValidityChange}
    />
  );
  return { ...utils, onChange, onValidityChange };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('which schema is used', () => {
  it('asks for the node version the preset TARGETS, not the latest', () => {
    setup({ targetNodeVersion: '2.0.0' });
    // Editing a 2.0.0 preset against 3.x's schema would offer fields its own
    // applicability range excludes.
    expect(nodeVersionQuery).toHaveBeenCalledWith('mediaconvert-submit', '2.0.0');
  });

  it('seeds the boxes from the incoming configuration', () => {
    setup({ value: { codec: 'HEVC' } });
    expect(screen.getByRole('textbox', { name: 'codec' })).toHaveValue('HEVC');
  });

  it('has no submit of its own, because the host owns the commit action', () => {
    setup();
    expect(screen.queryByRole('button', { name: /submit|save/i })).not.toBeInTheDocument();
  });

  it('reports live values so the host can save without a form submit', async () => {
    const user = userEvent.setup();
    const { onChange } = setup({ value: { codec: 'HEVC' } });
    await user.type(screen.getByRole('textbox', { name: 'codec' }), 'X');
    expect(onChange).toHaveBeenLastCalledWith({ codec: 'HEVCX' });
  });

  it('reports nothing on mount', () => {
    const { onChange } = setup();
    expect(onChange).not.toHaveBeenCalled();
  });

  it('spins while the schema loads', () => {
    setup({ nodeVersion: { data: undefined, isLoading: true, isError: false } });
    expect(screen.getByTestId('preset-config-schema-loading')).toBeInTheDocument();
  });
});

describe('when the schema cannot be loaded', () => {
  it('degrades to the raw editor instead of blocking the edit', () => {
    setup({ nodeVersion: { data: undefined, isLoading: false, isError: true } });

    expect(screen.getByRole('status')).toHaveTextContent('PRESETS.MANAGEMENT.SCHEMA_UNAVAILABLE');
    expect(screen.getByRole('textbox', { name: /CONFIG_LABEL/ })).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'codec' })).not.toBeInTheDocument();
  });
});

describe('the JSON escape hatch', () => {
  it('switches to raw JSON on request', async () => {
    const user = userEvent.setup();
    setup();

    await user.click(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CONFIG_EDIT_AS_JSON' })
    );

    expect(screen.getByRole('textbox', { name: /CONFIG_LABEL/ })).toBeInTheDocument();
    expect(screen.queryByRole('group', { name: 'codec' })).not.toBeInTheDocument();
  });

  it('carries the current values into the text, not a stale snapshot', async () => {
    const user = userEvent.setup();
    setup({ value: { codec: 'HEVC', bitrate: 8000 } });

    await user.click(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CONFIG_EDIT_AS_JSON' })
    );

    expect(screen.getByRole('textbox', { name: /CONFIG_LABEL/ })).toHaveValue(
      JSON.stringify({ codec: 'HEVC', bitrate: 8000 }, null, 2)
    );
  });

  it('reports a parse failure and marks the value INVALID', async () => {
    const user = userEvent.setup();
    const { onChange, onValidityChange } = setup();
    await user.click(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CONFIG_EDIT_AS_JSON' })
    );
    const box = screen.getByRole('textbox', { name: /CONFIG_LABEL/ });

    await user.clear(box);
    await user.type(box, '{{ not json');

    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent('PRESETS.MANAGEMENT.CONFIG_INVALID_JSON')
    );
    // The host disables submit on this. Without it, saving would send the last
    // VALID object and silently discard what the user typed.
    expect(onValidityChange).toHaveBeenLastCalledWith(false);
    expect(onChange).not.toHaveBeenCalled();
  });

  it('rejects valid JSON that is not an object', async () => {
    const user = userEvent.setup();
    const { onValidityChange } = setup();
    await user.click(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CONFIG_EDIT_AS_JSON' })
    );
    const box = screen.getByRole('textbox', { name: /CONFIG_LABEL/ });

    await user.clear(box);
    // `[[` is userEvent's escape for a literal `[`; a bare `[` opens a key
    // descriptor. Parses fine, but a configuration is an object; the API would
    // reject it with a less specific message.
    await user.type(box, '[[1, 2]');

    await waitFor(() =>
      expect(screen.getByRole('alert')).toHaveTextContent('PRESETS.MANAGEMENT.CONFIG_NOT_AN_OBJECT')
    );
    expect(onValidityChange).toHaveBeenLastCalledWith(false);
  });

  it('accepts a valid object and reports it', async () => {
    const user = userEvent.setup();
    const { onChange, onValidityChange } = setup();
    await user.click(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CONFIG_EDIT_AS_JSON' })
    );
    const box = screen.getByRole('textbox', { name: /CONFIG_LABEL/ });

    await user.clear(box);
    await user.type(box, '{{"a": 1}');

    await waitFor(() => expect(onChange).toHaveBeenCalledWith({ a: 1 }));
    expect(onValidityChange).toHaveBeenLastCalledWith(true);
  });

  it('restores validity on returning to the form, so the host is not stranded', async () => {
    const user = userEvent.setup();
    const { onValidityChange } = setup();
    await user.click(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CONFIG_EDIT_AS_JSON' })
    );
    const box = screen.getByRole('textbox', { name: /CONFIG_LABEL/ });
    await user.clear(box);
    await user.type(box, 'nonsense');
    await waitFor(() => expect(onValidityChange).toHaveBeenLastCalledWith(false));

    await user.click(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CONFIG_EDIT_AS_FORM' })
    );

    // Leaving JSON mode with unparseable text would otherwise leave the submit
    // disabled with no visible cause.
    await waitFor(() => expect(onValidityChange).toHaveBeenLastCalledWith(true));
  });
});

/**
 * A preset's configuration is sparse: it holds only the keys the preset sets, and a
 * partial preset overlays exactly those on a step (ParameterForm).
 */
describe('the sparse configuration of a preset', () => {
  const version = (extra: unknown[] = []) => ({
    data: {
      parameters: [
        { name: 'codec', label: 'codec', type: 'text', default: 'H_264' },
        { name: 'bitrate', label: 'bitrate', type: 'number', default: 5000 },
        ...extra,
      ],
      configSchema: {},
    },
    isLoading: false,
    isError: false,
  });

  it('shows an unset key with its node default, without writing it', async () => {
    const user = userEvent.setup();
    const { onChange } = setup({ value: { codec: 'HEVC' }, nodeVersion: version() });
    expect(screen.getByRole('spinbutton', { name: 'bitrate' })).toHaveValue(5000);
    await user.type(screen.getByRole('textbox', { name: 'codec' }), '2');
    // Only the key the preset sets travels; bitrate stays unset.
    expect(onChange).toHaveBeenLastCalledWith({ codec: 'HEVC2' });
  });

  it('Use default removes the key rather than writing the default', async () => {
    const user = userEvent.setup();
    const { onChange } = setup({ value: { codec: 'HEVC', bitrate: 8000 }, nodeVersion: version() });
    await user.click(
      within(screen.getByRole('group', { name: 'bitrate' })).getByRole('button', {
        name: 'NODE_PANEL.FIELD.USE_DEFAULT_LABEL',
      })
    );
    expect(onChange).toHaveBeenLastCalledWith({ codec: 'HEVC' });
  });

  it('keeps a key the version does not describe, and lists it as a fact', async () => {
    const user = userEvent.setup();
    const { onChange } = setup({ value: { codec: 'HEVC', legacy: 1 }, nodeVersion: version() });
    expect(screen.getByRole('group', { name: 'legacy' })).toBeInTheDocument();
    await user.type(screen.getByRole('textbox', { name: 'codec' }), '2');
    expect(onChange).toHaveBeenLastCalledWith({ codec: 'HEVC2', legacy: 1 });
  });

  it('round-trips a partial preset with one key and an unknown key through JSON', async () => {
    const user = userEvent.setup();
    const { onChange } = setup({ value: { codec: 'HEVC', legacy: 1 }, nodeVersion: version() });
    await user.click(screen.getByRole('button', { name: /CONFIG_EDIT_AS_JSON/ }));
    expect(JSON.parse((screen.getByRole('textbox') as HTMLTextAreaElement).value)).toEqual({
      codec: 'HEVC',
      legacy: 1,
    });
    await user.click(screen.getByRole('button', { name: /CONFIG_EDIT_AS_FORM/ }));
    await user.type(screen.getByRole('textbox', { name: 'codec' }), '2');
    expect(onChange).toHaveBeenLastCalledWith({ codec: 'HEVC2', legacy: 1 });
  });

  it('never writes a derived parameter', async () => {
    const user = userEvent.setup();
    const derived = {
      name: 'execution',
      label: 'execution',
      type: 'select',
      options: [],
      derived: { rules: [], otherwise: { value: 'async', reason: 'r' }, shownUnder: 'codec' },
    };
    const { onChange } = setup({
      value: { codec: 'HEVC', execution: 'sync' },
      nodeVersion: version([derived]),
    });
    await user.type(screen.getByRole('textbox', { name: 'codec' }), '2');
    expect(onChange).toHaveBeenLastCalledWith({ codec: 'HEVC2' });
  });
});

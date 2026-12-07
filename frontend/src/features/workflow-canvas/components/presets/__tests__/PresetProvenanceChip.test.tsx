/**
 * PresetProvenanceChip — "deleted" and "unresolvable" are different answers.
 *
 * Before soft delete they collapsed into one "source no longer available" chip, so a
 * reader could not tell WHICH preset a node had been configured from. A tombstone
 * still resolves by id, so the chip can name it — and must not offer to apply an
 * update from something its owner removed.
 */

import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PresetProvenanceChip } from '../PresetProvenanceChip';
import type { NodePreset, PresetProvenance } from '../../../api/presetTypes';

const { mockUsePreset } = vi.hoisted(() => ({ mockUsePreset: vi.fn() }));
vi.mock('../../../api/presetHooks', () => ({ usePreset: mockUsePreset }));
// The chip deep-links into the presets library; stub the router to an anchor.
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...props }: { children: React.ReactNode }) => <a {...props}>{children}</a>,
}));

function makePreset(overrides: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.0.0',
    name: 'Transcode HD',
    description: '',
    icon: '',
    origin: 'tenant',
    tags: [],
    partial: false,
    configuration: {},
    revision: 3,
    latestVersion: null,
    deprecated: false,
    createdBy: '',
    createdAt: '',
    updatedAt: '',
    ...overrides,
  };
}

const tenantProvenance: PresetProvenance = {
  sourcePresetId: 'web-proxy',
  sourcePresetVersion: null,
  sourcePresetRevision: 3,
  sourcePresetOrigin: 'tenant',
};

function renderChip(
  provenance: PresetProvenance | null = tenantProvenance,
  extra: {
    isImported?: boolean;
    onSaveAsPreset?: () => void;
    currentValues?: Record<string, unknown>;
  } = {}
) {
  const { currentValues = {}, ...rest } = extra;
  render(
    <PresetProvenanceChip
      nodeId="mediaconvert-submit"
      provenance={provenance}
      currentValues={currentValues}
      onApplyUpdate={vi.fn()}
      {...rest}
    />
  );
}

describe('PresetProvenanceChip', () => {
  beforeEach(() => vi.clearAllMocks());

  it('renders nothing without provenance', () => {
    mockUsePreset.mockReturnValue({ data: undefined, isError: false });
    renderChip(null);
    expect(screen.queryByTestId('preset-provenance')).not.toBeInTheDocument();
  });

  it('names the source preset it was configured from', () => {
    mockUsePreset.mockReturnValue({ data: makePreset(), isError: false });
    renderChip();
    // The line shows the version; the name is the select's, and the link's name.
    expect(screen.getByLabelText(/Configured from Transcode HD/)).toBeInTheDocument();
  });

  it('still names a DELETED preset, marked as deleted', () => {
    // The whole point of tombstoning rather than hard-deleting: the instance can
    // still say what it came from.
    mockUsePreset.mockReturnValue({ data: makePreset({ deleted: true }), isError: false });
    renderChip();
    expect(screen.getByLabelText(/Transcode HD \(deleted\)/)).toBeInTheDocument();
    expect(screen.queryByLabelText(/no longer available/i)).not.toBeInTheDocument();
  });

  it('reports an unresolvable source separately, with no name to show', () => {
    mockUsePreset.mockReturnValue({ data: undefined, isError: true });
    renderChip();
    expect(screen.getByLabelText(/no longer available/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/Transcode HD/)).not.toBeInTheDocument();
  });

  it('nudges when the source preset has moved past the recorded revision', () => {
    mockUsePreset.mockReturnValue({ data: makePreset({ revision: 5 }), isError: false });
    renderChip();
    expect(screen.getByRole('button', { name: /review/i })).toBeInTheDocument();
  });

  it('never nudges toward a deleted preset', () => {
    // Revision moved AND the preset is gone: offering "apply update" would push
    // config from something the owner deleted.
    mockUsePreset.mockReturnValue({
      data: makePreset({ revision: 5, deleted: true }),
      isError: false,
    });
    renderChip();
    expect(screen.queryByRole('button', { name: /review/i })).not.toBeInTheDocument();
  });

  it('does not nudge when the recorded revision is current', () => {
    mockUsePreset.mockReturnValue({ data: makePreset({ revision: 3 }), isError: false });
    renderChip();
    expect(screen.queryByRole('button', { name: /review/i })).not.toBeInTheDocument();
  });
});

describe('an imported pipeline cannot vouch for a tenant preset id', () => {
  beforeEach(() => vi.clearAllMocks());

  /**
   * A template's per-node provenance survives import verbatim, but a preset id is unique
   * only within a tenant. So `web-proxy@tenant` recorded by a template's author resolves,
   * here, to whatever THIS tenant's `web-proxy` is — a different preset with the same id.
   * `usePreset` returns it happily, which is what makes the wrong chip so convincing.
   */
  it('does not claim a lineage it cannot verify', () => {
    mockUsePreset.mockReturnValue({
      data: makePreset({ name: "Someone else's preset" }),
      isError: false,
    });
    renderChip(tenantProvenance, { isImported: true });

    const chip = screen.getByTestId('preset-provenance');
    expect(chip).toHaveAttribute('data-unverifiable', 'true');
    // The resolved preset's NAME must not appear — it is the name of a preset this node
    // was probably not configured from.
    expect(screen.queryByText(/Someone else/)).not.toBeInTheDocument();
    // The id is still shown: it is the only fact available, and it is what the
    // template's author actually named.
    expect(screen.getByLabelText(/web-proxy/)).toBeInTheDocument();
    expect(chip).toHaveTextContent('Not in your library');
  });

  it('does not deep-link into this library', () => {
    mockUsePreset.mockReturnValue({ data: makePreset(), isError: false });
    renderChip(tenantProvenance, { isImported: true });

    // The link would open a preset in THIS library that the node did not come from.
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('never offers to apply the same-id preset, however far ahead it looks', () => {
    mockUsePreset.mockReturnValue({ data: makePreset({ revision: 99 }), isError: false });
    renderChip(tenantProvenance, { isImported: true });

    // The single most destructive thing this component could offer: "apply update"
    // would overwrite the node with an unrelated preset's configuration.
    expect(screen.queryByRole('button', { name: /review/i })).not.toBeInTheDocument();
  });

  it('offers to save the instance as a preset instead', () => {
    mockUsePreset.mockReturnValue({ data: makePreset(), isError: false });
    const onSaveAsPreset = vi.fn();
    renderChip(tenantProvenance, { isImported: true, onSaveAsPreset });

    // "Materialize the bundled config as a tenant preset", done by the person looking
    // at the node rather than automatically inside the import state machine. This suite
    // renders the REAL i18n bundle, so assert the copy a user sees.
    expect(screen.getByRole('button', { name: 'Save as preset' })).toBeInTheDocument();
  });

  it('leaves SHARED provenance alone in an imported pipeline', () => {
    // `system`/`platform` ids are cross-tenant by construction, so an import changes
    // nothing about them.
    mockUsePreset.mockReturnValue({
      data: makePreset({ origin: 'system', latestVersion: '2.0.0' }),
      isError: false,
    });
    renderChip(
      {
        sourcePresetId: 'web-proxy',
        sourcePresetVersion: '1.0.0',
        sourcePresetRevision: null,
        sourcePresetOrigin: 'system',
      },
      { isImported: true }
    );

    const chip = screen.getByTestId('preset-provenance');
    expect(chip).not.toHaveAttribute('data-unverifiable');
    expect(screen.getByRole('button', { name: /review/i })).toBeInTheDocument();
  });

  it('leaves a hand-built pipeline alone', () => {
    mockUsePreset.mockReturnValue({ data: makePreset({ revision: 5 }), isError: false });
    renderChip(tenantProvenance, { isImported: false });

    expect(screen.getByTestId('preset-provenance')).not.toHaveAttribute('data-unverifiable');
    expect(screen.getByRole('button', { name: /review/i })).toBeInTheDocument();
  });

  it('fits one line: the version, then Customized once a preset value changed', () => {
    mockUsePreset.mockReturnValue({ data: makePreset(), isError: false });
    renderChip();
    const line = screen.getByTestId('preset-provenance');
    expect(line).not.toHaveTextContent(/Configured from/);
    expect(line).not.toHaveTextContent(/Customized/);
  });

  it('says Customized once a value the preset set differs, and not for "2048" vs 2048', () => {
    mockUsePreset.mockReturnValue({
      data: makePreset({ configuration: { width: '2048' } }),
      isError: false,
    });
    renderChip(tenantProvenance, { currentValues: { width: 2048 } });
    expect(screen.getByTestId('preset-provenance')).not.toHaveTextContent(/Customized/);
  });

  it('says Customized when the node holds another value', () => {
    mockUsePreset.mockReturnValue({
      data: makePreset({ configuration: { width: '2048' } }),
      isError: false,
    });
    renderChip(tenantProvenance, { currentValues: { width: 1024 } });
    expect(screen.getByTestId('preset-provenance')).toHaveTextContent(/Customized/);
  });
});

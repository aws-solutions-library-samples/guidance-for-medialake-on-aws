/**
 * The library grid's `status` column, which now has four possible answers.
 *
 * The column is the only place in the grid where a preset's lifecycle is visible, and
 * a sunset announcement is precisely the thing someone scanning the library needs to
 * notice — a preset that is fully live today and gone next month reads identically to
 * a healthy one otherwise. Before this the cell said "Active" for it.
 *
 * The precedence is the part worth pinning, because it encodes two judgements:
 *
 * - `deprecated` outranks a sunset. Once a preset is withdrawn, WHEN it was going to
 *   be withdrawn stops being the reader's problem.
 * - an ELAPSED sunset is its own state, not the same as an upcoming one. Nothing runs
 *   on a schedule to withdraw a preset when its date arrives (that would be a
 *   behaviour change with no actor and no audit trail), so "past its stated support
 *   date and still selectable" is real and reads more urgently.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';
import { buildPresetColumns } from '../preset-columns';

const t = (key: string) => key;

function preset(over: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.2.0',
    name: 'Web proxy 720p',
    description: '',
    icon: '',
    origin: 'platform',
    ownerTenantId: null,
    tags: [],
    partial: false,
    configuration: {},
    revision: 0,
    latestVersion: '2.0.0',
    copiedFrom: null,
    deprecated: false,
    createdBy: 'user-1',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-02-01T00:00:00Z',
    ...over,
  };
}

const future = new Date(Date.now() + 90 * 24 * 3600 * 1000).toISOString();
const past = new Date(Date.now() - 90 * 24 * 3600 * 1000).toISOString();

function renderColumn(id: string, row: NodePreset) {
  const column = buildPresetColumns(t).find((candidate) => candidate.id === id);
  if (!column) throw new Error(`no ${id} column`);
  const cell = column.cell;
  if (typeof cell !== 'function') throw new Error(`${id} cell is not a renderer`);
  return render(<>{cell({ row: { original: row } } as never) as React.ReactNode}</>);
}

describe('the status column', () => {
  it('says active for a healthy tenant preset', () => {
    renderColumn('status', preset({ origin: 'tenant', latestVersion: null }));
    expect(screen.getByText('PRESETS.MANAGEMENT.STATUS_ACTIVE')).toBeInTheDocument();
  });

  it('marks an upcoming sunset instead of reporting the preset as active', () => {
    renderColumn('status', preset({ sunsetAt: future }));
    expect(screen.getByText('PRESETS.MANAGEMENT.SUNSET_BADGE')).toBeInTheDocument();
    expect(screen.queryByText('PRESETS.MANAGEMENT.STATUS_ACTIVE')).not.toBeInTheDocument();
  });

  it('distinguishes an elapsed sunset from an upcoming one', () => {
    renderColumn('status', preset({ sunsetAt: past }));
    expect(screen.getByText('PRESETS.MANAGEMENT.SUNSET_ELAPSED_BADGE')).toBeInTheDocument();
  });

  it('prefers deprecated over a sunset', () => {
    renderColumn('status', preset({ deprecated: true, sunsetAt: future }));
    expect(screen.getByText('PRESETS.MANAGEMENT.DEPRECATED_BADGE')).toBeInTheDocument();
    expect(screen.queryByText('PRESETS.MANAGEMENT.SUNSET_BADGE')).not.toBeInTheDocument();
  });

  it('prefers a sunset over the read-only marker on a system preset', () => {
    // "Read-only" describes how the preset may be edited; a sunset says it is going
    // away. The second is the one that should change what the reader does next.
    renderColumn('status', preset({ origin: 'system', sunsetAt: future }));
    expect(screen.getByText('PRESETS.MANAGEMENT.SUNSET_BADGE')).toBeInTheDocument();
    expect(screen.queryByText('PRESETS.MANAGEMENT.READ_ONLY_BADGE')).not.toBeInTheDocument();
  });

  it('still marks an untouched system preset read-only', () => {
    renderColumn('status', preset({ origin: 'system' }));
    expect(screen.getByText('PRESETS.MANAGEMENT.READ_ONLY_BADGE')).toBeInTheDocument();
  });

  it('offers no sort affordance — neither flag is an indexed sort key', () => {
    const column = buildPresetColumns(t).find((candidate) => candidate.id === 'status');
    expect(column?.meta).not.toHaveProperty('sortField');
  });
});

describe('the sunset column', () => {
  it('renders a dash when there is no announcement', () => {
    renderColumn('sunsetAt', preset());
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('renders the date when there is one', () => {
    renderColumn('sunsetAt', preset({ sunsetAt: '2026-12-01T00:00:00.000Z' }));
    // Rendered through the shared date cell, so it is localised rather than the raw
    // ISO string — asserted loosely for that reason, since the exact formatting is
    // the date helper's contract and its own tests'.
    expect(screen.queryByText('—')).not.toBeInTheDocument();
    expect(screen.getByText(/2026/)).toBeInTheDocument();
  });

  it('is unsortable, because the gateway allowlist has no entry for it', () => {
    // A declared `sortField` the server does not accept renders an affordance that
    // silently falls back to the default order.
    const column = buildPresetColumns(t).find((candidate) => candidate.id === 'sunsetAt');
    expect(column?.meta).not.toHaveProperty('sortField');
    expect(column?.enableHiding).toBe(true);
  });
});

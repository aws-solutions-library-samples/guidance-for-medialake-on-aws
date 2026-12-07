/**
 * NodeIoInspector — Unit Tests.
 */

import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));

import { NodeIoInspector, maskSecrets } from '../NodeIoInspector';
import type { StepExecution } from '../../types';

const STEP: StepExecution = { executionId: 'e1', stepName: 's1', attempt: 0, status: 'succeeded' };

describe('maskSecrets', () => {
  it('masks secret-looking keys recursively', () => {
    const out = maskSecrets({
      asset_id: 'a1',
      api_key: 'sk-live',
      nested: { password: 'x', keep: 1 },
    }) as Record<string, unknown>;
    expect(out.asset_id).toBe('a1');
    expect(out.api_key).toBe('***');
    expect((out.nested as Record<string, unknown>).password).toBe('***');
    expect((out.nested as Record<string, unknown>).keep).toBe(1);
  });
});

describe('NodeIoInspector', () => {
  it('does not load the manifest until expanded (lazy)', () => {
    const loader = vi.fn().mockResolvedValue({ input: {}, output: {} });
    render(<NodeIoInspector step={STEP} loadManifest={loader} />);
    expect(loader).not.toHaveBeenCalled(); // not eagerly loaded
  });

  it('loads + renders I/O JSON on expand, masking secrets', async () => {
    const loader = vi.fn().mockResolvedValue({
      input: { api_key: 'sk-secret', asset: 'a1' },
      output: { ok: true },
    });
    render(<NodeIoInspector step={STEP} loadManifest={loader} />);

    fireEvent.click(screen.getByText('PIPELINES.EXECUTIONS.DETAIL.INSPECT_IO'));
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
    const body = await screen.findByTestId('io-body');
    expect(body.textContent).toContain('***'); // secret masked
    expect(body.textContent).not.toContain('sk-secret');
    expect(body.textContent).toContain('a1'); // non-secret preserved
  });

  it('only loads once across expand/collapse toggles', async () => {
    const loader = vi.fn().mockResolvedValue({ input: {}, output: {} });
    render(<NodeIoInspector step={STEP} loadManifest={loader} />);
    const btn = screen.getByRole('button');
    fireEvent.click(btn); // expand → load
    await waitFor(() => expect(loader).toHaveBeenCalledTimes(1));
    fireEvent.click(btn); // collapse
    fireEvent.click(btn); // expand again → NO refetch
    expect(loader).toHaveBeenCalledTimes(1);
  });

  it('locks the preview button when media access is denied (ACL gate)', async () => {
    const loader = vi.fn().mockResolvedValue({
      media: [{ kind: 'video', representationId: 'r1' }],
    });
    const onPreview = vi.fn();
    render(
      <NodeIoInspector
        step={STEP}
        loadManifest={loader}
        canPreviewMedia={false}
        onPreview={onPreview}
      />
    );
    fireEvent.click(screen.getByText('PIPELINES.EXECUTIONS.DETAIL.INSPECT_IO'));
    const lockedBtn = await screen.findByText('PIPELINES.EXECUTIONS.DETAIL.PREVIEW_LOCKED');
    fireEvent.click(lockedBtn.closest('button')!);
    expect(onPreview).not.toHaveBeenCalled(); // disabled → no preview
  });
});

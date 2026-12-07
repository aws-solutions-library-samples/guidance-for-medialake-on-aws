/**
 * RedeployBanner — Unit Tests
 *
 * Covers: banner visibility gates (status=DEPLOYED + has_changes), redeploy
 * action calls api.post('pipelines/{id}/deploy'), pure hash-divergence logic
 * in useRedeployDetection.
 *
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { renderHook } from '@testing-library/react';
import { RedeployBanner } from '../components/RedeployBanner';
import { __resetDeploymentStore, useDeploymentActions } from '../store/deploymentSlice';
import {
  detectRedeployNeeded,
  computeGraphHash,
  computeConfigHash,
  stableStringify,
} from '../hooks/useRedeployDetection';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const mockApiPost = vi.fn();
vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return {
    ...actual,
    api: { post: (...args: unknown[]) => mockApiPost(...args) },
  };
});

// Pure helpers tests

describe('useRedeployDetection helpers', () => {
  it('stableStringify is insensitive to object key insertion order', () => {
    const a = { a: 1, b: { c: 2, d: [3, 4] } };
    const b = { b: { d: [3, 4], c: 2 }, a: 1 };
    expect(stableStringify(a)).toBe(stableStringify(b));
  });

  it('computeGraphHash returns the same hash for the same graph regardless of node order', () => {
    const nodes = [
      { id: 'n1', type: 'aiNode', data: { nodeId: 'x', version: '1.0.0' } },
      { id: 'n2', type: 'aiNode', data: { nodeId: 'y', version: '1.0.0' } },
    ];
    const edges = [{ id: 'n1-n2', source: 'n1', target: 'n2' }];
    const reversed = [...nodes].reverse();
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(computeGraphHash(nodes as any, edges as any)).toBe(
      // eslint-disable-next-line @typescript-eslint/no-explicit-any
      computeGraphHash(reversed as any, edges as any)
    );
  });

  it('computeGraphHash ignores position changes (moving a node does not flag redeploy)', () => {
    const before = [
      {
        id: 'n1',
        type: 'aiNode',
        position: { x: 0, y: 0 },
        data: { nodeId: 'x', version: '1.0.0' },
      },
    ];
    const after = [
      {
        id: 'n1',
        type: 'aiNode',
        position: { x: 500, y: 300 },
        data: { nodeId: 'x', version: '1.0.0' },
      },
    ];
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(computeGraphHash(before as any, [])).toBe(computeGraphHash(after as any, []));
  });

  it('computeConfigHash differs when a node field value changes', () => {
    const a = [{ id: 'n1', data: { nodeId: 'x', version: '1.0.0', fieldValues: { a: 1 } } }];
    const b = [{ id: 'n1', data: { nodeId: 'x', version: '1.0.0', fieldValues: { a: 2 } } }];
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    expect(computeConfigHash(a as any)).not.toBe(computeConfigHash(b as any));
  });

  it('detectRedeployNeeded returns false when never deployed', () => {
    const result = detectRedeployNeeded([], [], null, null);
    expect(result.needsRedeploy).toBe(false);
  });

  it('detectRedeployNeeded returns false when hashes match', () => {
    const nodes = [
      {
        id: 'n1',
        type: 'aiNode',
        data: { nodeId: 'x', version: '1.0.0', fieldValues: { k: 'v' } },
      },
    ];
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const g = computeGraphHash(nodes as any, []);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const c = computeConfigHash(nodes as any);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const result = detectRedeployNeeded(nodes as any, [], g, c);
    expect(result.needsRedeploy).toBe(false);
  });

  it('detectRedeployNeeded returns true when graph hash diverges', () => {
    const nodes = [{ id: 'n1', data: { nodeId: 'x', version: '1.0.0' } }];
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const c = computeConfigHash(nodes as any);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const result = detectRedeployNeeded(nodes as any, [], 'stale-graph', c);
    expect(result.needsRedeploy).toBe(true);
  });

  it('detectRedeployNeeded returns true when config hash diverges', () => {
    const nodes = [{ id: 'n1', data: { nodeId: 'x', version: '1.0.0' } }];
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const g = computeGraphHash(nodes as any, []);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const result = detectRedeployNeeded(nodes as any, [], g, 'stale-config');
    expect(result.needsRedeploy).toBe(true);
  });
});

// Component tests

describe('RedeployBanner', () => {
  beforeEach(() => {
    __resetDeploymentStore();
    mockApiPost.mockReset();
  });

  it('does not render when pipeline status is not DEPLOYED', () => {
    render(<RedeployBanner pipelineId="pipe-1" />);
    expect(screen.queryByTestId('redeploy-banner')).not.toBeInTheDocument();
  });

  it('does not render when status is DEPLOYED but has_changes=false', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'DEPLOYED');
    });

    render(<RedeployBanner pipelineId="pipe-1" hasChangesOverride={false} />);
    expect(screen.queryByTestId('redeploy-banner')).not.toBeInTheDocument();
  });

  it('renders when status is DEPLOYED and hasChangesOverride=true', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'DEPLOYED');
    });

    render(<RedeployBanner pipelineId="pipe-1" hasChangesOverride={true} />);
    expect(screen.getByTestId('redeploy-banner')).toBeInTheDocument();
    expect(screen.getByText('DEPLOYMENT.REDEPLOY_NEEDED_BANNER')).toBeInTheDocument();
  });

  it('renders via forceShow override', () => {
    render(<RedeployBanner pipelineId="pipe-1" forceShow />);
    expect(screen.getByTestId('redeploy-banner')).toBeInTheDocument();
  });

  it('calls api.post("pipelines/{id}/deploy") when Redeploy is pressed', async () => {
    mockApiPost.mockResolvedValue({ data: { id: 'pipe-1', version_token: 'v-2' } });

    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'DEPLOYED');
    });

    render(<RedeployBanner pipelineId="pipe-1" hasChangesOverride={true} />);

    fireEvent.click(screen.getByTestId('redeploy-banner-button'));

    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('pipelines/pipe-1/deploy');
    });
  });

  it('disables the button while a redeploy is in flight', async () => {
    let resolveFn: (v: unknown) => void = () => undefined;
    mockApiPost.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveFn = resolve;
        })
    );

    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'DEPLOYED');
    });

    render(<RedeployBanner pipelineId="pipe-1" hasChangesOverride={true} />);

    const btn = screen.getByTestId('redeploy-banner-button') as HTMLButtonElement;
    fireEvent.click(btn);

    await waitFor(() => {
      expect(btn).toBeDisabled();
    });

    act(() => {
      resolveFn({ data: {} });
    });
  });
});

/**
 * DeploymentProgressPanel — Unit Tests
 *
 * Covers: sub-stage rendering, progress percentage math, localized error
 * message for stable error codes, retry and dismiss actions.
 *
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import {
  DeploymentProgressPanel,
  computeProgressPercent,
  errorCodeToI18nKey,
  SUB_STAGE_PERCENT,
} from '../components/DeploymentProgressPanel';
import { __resetDeploymentStore, useDeploymentActions } from '../store/deploymentSlice';
import { renderHook } from '@testing-library/react';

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

// Pure helper tests

describe('DeploymentProgressPanel helpers', () => {
  it('computeProgressPercent maps sub-stages to ascending percentages', () => {
    expect(computeProgressPercent('PROVISIONING', 'CREATING_RESOURCES')).toBe(
      SUB_STAGE_PERCENT.CREATING_RESOURCES
    );
    expect(computeProgressPercent('PROVISIONING', 'FINALIZING')).toBe(SUB_STAGE_PERCENT.FINALIZING);
    expect(computeProgressPercent('DEPLOYED', null)).toBe(100);
    expect(computeProgressPercent('DRAFT', null)).toBe(0);
    expect(computeProgressPercent('INITIALIZING', null)).toBeGreaterThan(0);
    expect(computeProgressPercent('FAILED', null)).toBe(0);
  });

  it('errorCodeToI18nKey maps known codes and falls back to UNKNOWN', () => {
    expect(errorCodeToI18nKey('PIPE_VALIDATION_INVALID_GRAPH')).toBe(
      'ERRORS.PIPE_VALIDATION_INVALID_GRAPH'
    );
    expect(errorCodeToI18nKey('PIPE_LOCK_CONFLICT')).toBe('ERRORS.PIPE_LOCK_CONFLICT');
    expect(errorCodeToI18nKey('PIPE_TIMEOUT')).toBe('ERRORS.PIPE_TIMEOUT');
    expect(errorCodeToI18nKey('SOME_UNKNOWN')).toBe('ERRORS.UNKNOWN');
    expect(errorCodeToI18nKey(undefined)).toBe('ERRORS.UNKNOWN');
    expect(errorCodeToI18nKey(null)).toBe('ERRORS.UNKNOWN');
  });
});

// Component tests

describe('DeploymentProgressPanel', () => {
  beforeEach(() => {
    __resetDeploymentStore();
    mockApiPost.mockReset();
  });

  it('renders panel title and default status', () => {
    render(<DeploymentProgressPanel pipelineId="pipe-1" />);
    expect(screen.getByText('DEPLOYMENT.PANEL_TITLE')).toBeInTheDocument();
  });

  it('renders current sub-stage when provisioning', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'PROVISIONING', 'BUILDING_ASL');
    });

    render(<DeploymentProgressPanel pipelineId="pipe-1" />);
    // Badge shows the sub-stage label key
    expect(screen.getByTestId('deployment-stage-badge').textContent).toContain(
      'DEPLOYMENT.SUB_STAGE.BUILDING_ASL'
    );
  });

  it('shows localized error message and retry button on FAILED', async () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'FAILED');
      actions.current.setLastError('pipe-1', {
        code: 'PIPE_LOCK_CONFLICT',
        stage: 'PROVISIONING',
        message: 'internal',
      });
    });

    render(<DeploymentProgressPanel pipelineId="pipe-1" />);

    expect(screen.getByTestId('deployment-error-code').textContent).toBe('PIPE_LOCK_CONFLICT');
    expect(screen.getByTestId('deployment-error-stage').textContent).toBe('PROVISIONING');
    // Localized message key (mocked t returns the key)
    expect(screen.getByTestId('deployment-error-message').textContent).toBe(
      'ERRORS.PIPE_LOCK_CONFLICT'
    );
    expect(screen.getByText('DEPLOYMENT.REDEPLOY_BUTTON')).toBeInTheDocument();
    // Dismiss lives in the `common` namespace, so the call site qualifies it and
    // the mocked t returns the prefixed key verbatim.
    expect(screen.getByText('common:ACTIONS.DISMISS')).toBeInTheDocument();
  });

  it('falls back to ERRORS.UNKNOWN for an unrecognized error code', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'FAILED');
      actions.current.setLastError('pipe-1', {
        code: 'NEW_UNRECOGNIZED_CODE',
        stage: 'FINALIZING',
        message: 'boom',
      });
    });

    render(<DeploymentProgressPanel pipelineId="pipe-1" />);

    expect(screen.getByTestId('deployment-error-message').textContent).toBe('ERRORS.UNKNOWN');
  });

  it('calls api.post("pipelines/{id}/deploy") when Redeploy is pressed', async () => {
    mockApiPost.mockResolvedValue({ data: { id: 'pipe-1', version_token: 'v-2' } });

    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'FAILED');
      actions.current.setLastError('pipe-1', {
        code: 'PIPE_TIMEOUT',
        stage: 'PROVISIONING',
        message: 'timed out',
      });
    });

    render(<DeploymentProgressPanel pipelineId="pipe-1" />);

    fireEvent.click(screen.getByText('DEPLOYMENT.REDEPLOY_BUTTON'));

    await waitFor(() => {
      expect(mockApiPost).toHaveBeenCalledWith('pipelines/pipe-1/deploy');
    });
  });

  it('clears the error when Dismiss is pressed', async () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'FAILED');
      actions.current.setLastError('pipe-1', {
        code: 'PIPE_TIMEOUT',
        stage: 'PROVISIONING',
        message: 'boom',
      });
    });

    render(<DeploymentProgressPanel pipelineId="pipe-1" />);
    fireEvent.click(screen.getByText('common:ACTIONS.DISMISS'));

    await waitFor(() => {
      expect(screen.queryByTestId('deployment-error-block')).not.toBeInTheDocument();
    });
  });

  it('shows DEPLOYED badge and 100% progress when deployed', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    act(() => {
      actions.current.setDeploymentStatus('pipe-1', 'DEPLOYED');
    });

    render(<DeploymentProgressPanel pipelineId="pipe-1" />);
    const bar = screen.getByTestId('deployment-progress-bar');
    expect(bar.getAttribute('aria-valuenow')).toBe('100');
  });
});

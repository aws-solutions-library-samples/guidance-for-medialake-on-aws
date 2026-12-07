/**
 * Deployment Slice — Unit Tests
 *
 * Covers actions, atomic selector correctness, and state transitions.
 *
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import {
  useDeploymentStatus,
  useDeploymentSubStage,
  useDeploymentError,
  useTestExecutionArn,
  useResourceManifest,
  useDeploymentVersionToken,
  usePipelineDeploymentState,
  useDeploymentActions,
  DEFAULT_DEPLOYMENT_STATE,
  __resetDeploymentStore,
  __getDeploymentStoreSnapshot,
} from '../store/deploymentSlice';

const PIPELINE_ID = 'pipe-abc';

describe('deploymentSlice', () => {
  beforeEach(() => {
    __resetDeploymentStore();
  });

  it('returns default state for an unknown pipeline', () => {
    const { result: status } = renderHook(() => useDeploymentStatus(PIPELINE_ID));
    const { result: subStage } = renderHook(() => useDeploymentSubStage(PIPELINE_ID));
    const { result: error } = renderHook(() => useDeploymentError(PIPELINE_ID));
    const { result: arn } = renderHook(() => useTestExecutionArn(PIPELINE_ID));
    const { result: manifest } = renderHook(() => useResourceManifest(PIPELINE_ID));
    const { result: token } = renderHook(() => useDeploymentVersionToken(PIPELINE_ID));

    expect(status.current).toBe('DRAFT');
    expect(subStage.current).toBeNull();
    expect(error.current).toBeNull();
    expect(arn.current).toBeNull();
    expect(manifest.current).toBeNull();
    expect(token.current).toBeNull();
  });

  it('setDeploymentStatus updates status and sub-stage', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    const { result: status } = renderHook(() => useDeploymentStatus(PIPELINE_ID));
    const { result: subStage } = renderHook(() => useDeploymentSubStage(PIPELINE_ID));

    act(() => {
      actions.current.setDeploymentStatus(PIPELINE_ID, 'PROVISIONING', 'BUILDING_ASL');
    });

    expect(status.current).toBe('PROVISIONING');
    expect(subStage.current).toBe('BUILDING_ASL');
  });

  it('setDeploymentStatus defaults sub-stage to null when omitted', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    const { result: subStage } = renderHook(() => useDeploymentSubStage(PIPELINE_ID));

    act(() => {
      actions.current.setDeploymentStatus(PIPELINE_ID, 'INITIALIZING');
    });

    expect(subStage.current).toBeNull();
  });

  it('setVersionToken and setLastError update their slices', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    const { result: token } = renderHook(() => useDeploymentVersionToken(PIPELINE_ID));
    const { result: error } = renderHook(() => useDeploymentError(PIPELINE_ID));

    act(() => {
      actions.current.setVersionToken(PIPELINE_ID, 'v-123');
      actions.current.setLastError(PIPELINE_ID, {
        code: 'PIPE_TIMEOUT',
        stage: 'PROVISIONING',
        message: 'boom',
      });
    });

    expect(token.current).toBe('v-123');
    expect(error.current).toEqual({
      code: 'PIPE_TIMEOUT',
      stage: 'PROVISIONING',
      message: 'boom',
    });
  });

  it('setTestExecutionArn stores the ARN separately from status', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    const { result: arn } = renderHook(() => useTestExecutionArn(PIPELINE_ID));
    const { result: status } = renderHook(() => useDeploymentStatus(PIPELINE_ID));

    act(() => {
      actions.current.setTestExecutionArn(
        PIPELINE_ID,
        'arn:aws:states:us-east-1:123:execution:t:x'
      );
    });

    expect(arn.current).toBe('arn:aws:states:us-east-1:123:execution:t:x');
    // Status stays at default
    expect(status.current).toBe('DRAFT');
  });

  it('setResourceManifest stores the hashes for redeploy detection', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    const { result: manifest } = renderHook(() => useResourceManifest(PIPELINE_ID));

    act(() => {
      actions.current.setResourceManifest(PIPELINE_ID, {
        graph_hash: 'g1',
        config_hash: 'c1',
        sfn_definition_hash: 's1',
        pattern_hash: 'p1',
      });
    });

    expect(manifest.current).toEqual({
      graph_hash: 'g1',
      config_hash: 'c1',
      sfn_definition_hash: 's1',
      pattern_hash: 'p1',
    });
  });

  it('clearDeploymentState removes the pipeline entry', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    const { result: snapshot } = renderHook(() => usePipelineDeploymentState(PIPELINE_ID));

    act(() => {
      actions.current.setDeploymentStatus(PIPELINE_ID, 'DEPLOYED');
      actions.current.setVersionToken(PIPELINE_ID, 'v-1');
    });
    expect(snapshot.current.status).toBe('DEPLOYED');

    act(() => {
      actions.current.clearDeploymentState(PIPELINE_ID);
    });
    expect(snapshot.current).toEqual(DEFAULT_DEPLOYMENT_STATE);
    expect(__getDeploymentStoreSnapshot().pipelines[PIPELINE_ID]).toBeUndefined();
  });

  it('tracks state per pipeline independently', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    const pipeA = 'pipe-a';
    const pipeB = 'pipe-b';

    act(() => {
      actions.current.setDeploymentStatus(pipeA, 'DEPLOYED');
      actions.current.setDeploymentStatus(pipeB, 'FAILED');
    });

    const { result: statusA } = renderHook(() => useDeploymentStatus(pipeA));
    const { result: statusB } = renderHook(() => useDeploymentStatus(pipeB));

    expect(statusA.current).toBe('DEPLOYED');
    expect(statusB.current).toBe('FAILED');
  });

  it('actions hook reference is stable across renders', () => {
    const { result, rerender } = renderHook(() => useDeploymentActions());
    const first = result.current;
    rerender();
    const second = result.current;
    expect(first).toBe(second);
  });

  it('transitions through the full status lifecycle', () => {
    const { result: actions } = renderHook(() => useDeploymentActions());
    const { result: status } = renderHook(() => useDeploymentStatus(PIPELINE_ID));

    const transitions: Array<Parameters<typeof actions.current.setDeploymentStatus>> = [
      [PIPELINE_ID, 'INITIALIZING'],
      [PIPELINE_ID, 'PROVISIONING', 'CREATING_RESOURCES'],
      [PIPELINE_ID, 'PROVISIONING', 'PROCESSING_NODES'],
      [PIPELINE_ID, 'PROVISIONING', 'BUILDING_ASL'],
      [PIPELINE_ID, 'PROVISIONING', 'CREATING_STATE_MACHINE'],
      [PIPELINE_ID, 'PROVISIONING', 'CREATING_EVENT_RULES'],
      [PIPELINE_ID, 'PROVISIONING', 'FINALIZING'],
      [PIPELINE_ID, 'DEPLOYED'],
    ];

    const seen: string[] = [];
    for (const args of transitions) {
      act(() => {
        actions.current.setDeploymentStatus(...args);
      });
      seen.push(status.current);
    }

    expect(seen).toEqual([
      'INITIALIZING',
      'PROVISIONING',
      'PROVISIONING',
      'PROVISIONING',
      'PROVISIONING',
      'PROVISIONING',
      'PROVISIONING',
      'DEPLOYED',
    ]);
  });
});

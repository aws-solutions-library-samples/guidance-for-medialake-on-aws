/**
 * useWorkflowWriter — two ids on a version become one canvas link.
 */
import { describe, it, expect, vi } from 'vitest';
import { renderHook } from '@testing-library/react';

let execution: { pipelineId?: string; pipelineName?: string } | undefined;
let timeline: { stepName: string; nodeRunId?: string }[] | undefined;
vi.mock('@/features/pipelines/api/executions', () => ({
  useExecution: () => ({ data: execution }),
  useExecutionTimeline: () => ({ data: timeline }),
}));

import { useWorkflowWriter } from '../writer-label';

describe('useWorkflowWriter', () => {
  it('resolves name, pipeline and the writing step from the node run id', () => {
    execution = { pipelineId: 'pipe-1', pipelineName: 'Agent-Topic-Extraction' };
    timeline = [
      { stepName: 'analyze_image', nodeRunId: 'run-a' },
      { stepName: 'update_asset_metadata', nodeRunId: 'run-b' },
    ];
    const { result } = renderHook(() =>
      useWorkflowWriter({ executionId: 'exec-1', createdByRunId: 'run-b' })
    );
    expect(result.current).toEqual({
      pipelineName: 'Agent-Topic-Extraction',
      stepName: 'update_asset_metadata',
      link: { pipelineId: 'pipe-1', executionId: 'exec-1', step: 'update_asset_metadata' },
    });
  });

  it('still links the run when the node run matches no step', () => {
    execution = { pipelineId: 'pipe-1', pipelineName: 'P' };
    timeline = [{ stepName: 'analyze_image', nodeRunId: 'run-a' }];
    const { result } = renderHook(() =>
      useWorkflowWriter({ executionId: 'exec-1', createdByRunId: 'run-zzz' })
    );
    expect(result.current.link).toEqual({
      pipelineId: 'pipe-1',
      executionId: 'exec-1',
      step: undefined,
    });
  });

  it('offers no link until the execution has resolved — never a link to nowhere', () => {
    execution = undefined;
    timeline = undefined;
    const { result } = renderHook(() =>
      useWorkflowWriter({ executionId: 'exec-1', createdByRunId: 'run-b' })
    );
    expect(result.current.link).toBeUndefined();
    expect(result.current.pipelineName).toBeUndefined();
  });

  it('resolves nothing for a user-written version', () => {
    execution = { pipelineId: 'pipe-1', pipelineName: 'P' };
    const { result } = renderHook(() => useWorkflowWriter({ executionId: null }));
    expect(result.current.link).toBeUndefined();
  });

  it('takes the pipeline id from the execution, never from the execution id string', () => {
    // A manual run's id does not embed its pipeline id.
    execution = { pipelineId: 'pipe-real', pipelineName: 'P' };
    timeline = [];
    const { result } = renderHook(() =>
      useWorkflowWriter({ executionId: 'manual-01ABC', createdByRunId: null })
    );
    expect(result.current.link?.pipelineId).toBe('pipe-real');
  });
});

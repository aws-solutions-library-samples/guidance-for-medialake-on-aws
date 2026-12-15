import { describe, it, expect } from 'vitest';
import {
  branchLabelFor,
  countInternalSteps,
  isInternalStep,
  rootFailedStep,
  stepMetaFromConfiguration,
  takenHandleFromOutput,
  visibleSteps,
} from '../runStepModel';

const step = (stepName: string, status = 'succeeded', extra: Record<string, unknown> = {}) => ({
  stepName,
  status,
  ...extra,
});

describe('isInternalStep', () => {
  it.each([
    'needs_mezzanine__choice',
    'transcode_media_info__join',
    'transcode_media_info__join_0',
    'transcode_media_info__join_unmet',
    'wait__timed_out_route',
    'Handle_n_wait_Error',
    'Handle_n_wait_Heartbeat',
  ])('treats the compiler state %s as internal', (name) => {
    expect(isInternalStep(name)).toBe(true);
  });

  it.each(['stem_proxy', 'wait_for_job', 'Wave_1', 'my_step_2'])(
    'leaves the authored step %s alone',
    (name) => {
      expect(isInternalStep(name)).toBe(false);
    }
  );

  it('keeps a map processor row: it is the only record of the per-chunk work', () => {
    expect(isInternalStep('fan_out__chunk')).toBe(false);
  });
});

describe('visibleSteps', () => {
  const steps = [
    step('a'),
    step('a__choice'),
    step('b', 'failed'),
    step('Handle_n_b_Error', 'failed'),
  ];

  it('hides internal steps, including the handler that repeats an authored failure', () => {
    expect(visibleSteps(steps, false).map((s) => s.stepName)).toEqual(['a', 'b']);
    expect(countInternalSteps(steps)).toBe(2);
  });

  it('shows everything when asked', () => {
    expect(visibleSteps(steps, true)).toHaveLength(4);
  });

  it('keeps a failed internal step when it is the only record of the failure', () => {
    const run = [step('a'), step('gate__join_unmet', 'failed'), step('a__choice')];
    expect(visibleSteps(run, false).map((s) => s.stepName)).toEqual(['a', 'gate__join_unmet']);
  });
});

describe('rootFailedStep', () => {
  it('names the authored step that failed, not its error handler', () => {
    const steps = [
      step('wait_for_job', 'failed', { endTime: '2026-01-01T00:00:02Z', errorMessage: 'dirac' }),
      step('Handle_n_wait_Error', 'failed', { endTime: '2026-01-01T00:00:01Z' }),
    ];
    expect(rootFailedStep(steps)?.stepName).toBe('wait_for_job');
  });

  it('takes the earliest failure: later ones failed in a run already going down', () => {
    const steps = [
      step('late', 'failed', { endTime: '2026-01-01T00:00:09Z' }),
      step('first', 'timed_out', { endTime: '2026-01-01T00:00:03Z' }),
    ];
    expect(rootFailedStep(steps)?.stepName).toBe('first');
  });

  it('prefers the state the run itself named, and ignores wave containers', () => {
    const steps = [
      step('Wave_1', 'failed', { isWave: true, endTime: '2026-01-01T00:00:01Z' }),
      step('x', 'failed', { endTime: '2026-01-01T00:00:02Z' }),
      step('y', 'failed', { endTime: '2026-01-01T00:00:05Z' }),
    ];
    expect(rootFailedStep(steps, 'y')?.stepName).toBe('y');
    expect(rootFailedStep(steps)?.stepName).toBe('x');
  });

  it('is undefined for a run with no failed step', () => {
    expect(rootFailedStep([step('a')])).toBeUndefined();
  });
});

describe('stepMetaFromConfiguration', () => {
  const meta = stepMetaFromConfiguration({
    nodes: [
      {
        instanceId: 'n_stem',
        alias: 'stem_proxy',
        label: 'Audio Proxy (ffmpeg)',
        nodeType: 'audio-proxy',
        version: '1.0.0',
        configuration: {},
      },
      {
        instanceId: 'n_route',
        alias: 'needs_mezzanine',
        label: 'Needs a Mezzanine?',
        nodeType: 'conditional-branch',
        configuration: {
          branches: [
            { id: 'mezzanine', label: 'MediaConvert cannot read the video codec' },
            { id: 'Mezz Audio!' },
          ],
        },
      },
      { instanceId: 'n_bare' },
    ],
  });

  it('names a step by its node label and type, keyed by the recorded step name', () => {
    expect(meta.get('stem_proxy')).toMatchObject({
      label: 'Audio Proxy (ffmpeg)',
      nodeType: 'audio-proxy',
      version: '1.0.0',
      branches: [],
    });
    // No alias: the instance id is what the timeline records.
    expect(meta.has('n_bare')).toBe(true);
  });

  it('lists a conditional step branches by the handle the canvas gives them', () => {
    expect(meta.get('needs_mezzanine')?.branches).toEqual([
      { handle: 'branch_mezzanine', label: 'MediaConvert cannot read the video codec' },
      // Sanitised like the canvas handle; an unlabelled rule reads as its id.
      { handle: 'branch_mezz_audio', label: 'Mezz Audio!' },
    ]);
  });

  it('is empty for a missing or malformed definition', () => {
    expect(stepMetaFromConfiguration(undefined).size).toBe(0);
    expect(stepMetaFromConfiguration({ nodes: 'nope' }).size).toBe(0);
  });
});

describe('branch taken', () => {
  it('reads the handle off the step output, in either key spelling', () => {
    expect(takenHandleFromOutput({ data: {}, source_handle: 'branch_mezzanine' })).toBe(
      'branch_mezzanine'
    );
    expect(takenHandleFromOutput({ sourceHandle: 'default' })).toBe('default');
    expect(takenHandleFromOutput({ data: {} })).toBeUndefined();
    expect(takenHandleFromOutput('text')).toBeUndefined();
    expect(takenHandleFromOutput(null)).toBeUndefined();
  });

  it('labels a taken handle the way the author named it', () => {
    const meta = { branches: [{ handle: 'branch_a', label: 'Rule A' }] };
    expect(branchLabelFor(meta, 'branch_a')).toBe('Rule A');
    expect(branchLabelFor(meta, 'default')).toBe('default');
    expect(branchLabelFor(undefined, 'branch_a')).toBe('branch_a');
  });
});

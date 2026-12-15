/**
 * StepInspectorPanel — Unit Tests.
 *
 * The disclosure is a cost control, not decoration: a timeline renders every
 * step's row body eagerly, so an inline inspector would fire one document
 * request per step (each doing S3 HEADs server-side) the moment a run is opened.
 * The tests below pin that nothing mounts until a step is actually expanded.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

const { inspectorMock } = vi.hoisted(() => ({ inspectorMock: vi.fn() }));

vi.mock('../StepInspector', () => ({
  StepInspector: (props: Record<string, unknown>) => {
    inspectorMock(props);
    return <div data-testid="inspector" />;
  },
}));

// The real picker is a select; here it is one button that picks the FIRST attempt.
vi.mock('../AttemptPicker', () => ({
  AttemptPicker: (props: {
    attempts?: Array<{ attempt: number }>;
    onChange: (attempt: number) => void;
  }) =>
    props.attempts && props.attempts.length > 1 ? (
      <button
        type="button"
        data-testid="pick-first-attempt"
        onClick={() => props.onChange(props.attempts![0].attempt)}
      />
    ) : null,
}));

import { StepInspectorPanel } from '../StepInspectorPanel';

const STEP = { stepName: 'StepA', attempt: 0, status: 'succeeded' as const };

function renderPanel(props: Record<string, unknown> = {}) {
  return render(<StepInspectorPanel pipelineId="p1" executionId="e1" step={STEP} {...props} />);
}

describe('StepInspectorPanel', () => {
  beforeEach(() => {
    inspectorMock.mockReset();
  });

  it('mounts nothing until the step is expanded', async () => {
    renderPanel();
    expect(inspectorMock).not.toHaveBeenCalled();

    await userEvent.click(screen.getByTestId('inspect-step-button'));

    expect(screen.getByTestId('inspector')).toBeInTheDocument();
    expect(inspectorMock).toHaveBeenCalledWith(
      expect.objectContaining({ pipelineId: 'p1', executionId: 'e1', step: STEP })
    );
  });

  it('unmounts the inspector when collapsed again', async () => {
    renderPanel();
    const button = screen.getByTestId('inspect-step-button');

    await userEvent.click(button);
    expect(screen.getByTestId('inspector')).toBeInTheDocument();

    await userEvent.click(button);
    expect(screen.queryByTestId('inspector')).not.toBeInTheDocument();
  });

  it('opens on mount for a deep-linked step, on the requested tab', () => {
    renderPanel({ defaultOpen: true, defaultTab: 'logs' });

    expect(screen.getByTestId('inspector')).toBeInTheDocument();
    expect(inspectorMock).toHaveBeenCalledWith(expect.objectContaining({ defaultTab: 'logs' }));
  });

  it('reports open/close so a container can sync the URL', async () => {
    const onOpenChange = vi.fn();
    renderPanel({ onOpenChange });

    await userEvent.click(screen.getByTestId('inspect-step-button'));
    expect(onOpenChange).toHaveBeenLastCalledWith(true);

    await userEvent.click(screen.getByTestId('inspect-step-button'));
    expect(onOpenChange).toHaveBeenLastCalledWith(false);
  });

  it('inspects the latest attempt until the reader picks an earlier one', async () => {
    const step = {
      ...STEP,
      attempt: 1,
      attempts: [
        { attempt: 0, status: 'failed' as const },
        { attempt: 1, status: 'succeeded' as const },
      ],
    };
    renderPanel({ step, defaultOpen: true });
    expect(inspectorMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ step: expect.objectContaining({ attempt: 1 }) })
    );

    await userEvent.click(screen.getByTestId('pick-first-attempt'));
    // The earlier attempt's own status goes with it: its logs are tailed or not
    // by what THAT attempt was doing.
    expect(inspectorMock).toHaveBeenLastCalledWith(
      expect.objectContaining({
        step: expect.objectContaining({ attempt: 0, status: 'failed' }),
      })
    );
  });

  it('passes the way to another step through to the inspector', () => {
    const onSelectStep = vi.fn();
    renderPanel({ defaultOpen: true, onSelectStep });
    expect(inspectorMock).toHaveBeenCalledWith(expect.objectContaining({ onSelectStep }));
  });

  it('exposes the expanded state for assistive tech', async () => {
    renderPanel();
    const button = screen.getByTestId('inspect-step-button');

    expect(button).toHaveAttribute('aria-expanded', 'false');
    await userEvent.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
  });
});

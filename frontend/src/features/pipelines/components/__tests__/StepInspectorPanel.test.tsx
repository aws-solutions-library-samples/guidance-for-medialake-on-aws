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

  it('exposes the expanded state for assistive tech', async () => {
    renderPanel();
    const button = screen.getByTestId('inspect-step-button');

    expect(button).toHaveAttribute('aria-expanded', 'false');
    await userEvent.click(button);
    expect(button).toHaveAttribute('aria-expanded', 'true');
  });
});

/**
 * SampleDataControl — loading asks first, with pipelines off by default.
 *
 * Load-bearing behaviours:
 *  - nothing is created until the user confirms in the dialog;
 *  - by default the load asks for no pipelines (`runPipelines: false`);
 *  - ticking the box lets pipelines run;
 *  - a user without `assets:suppress_triggers` gets no switch (the API would
 *    refuse the opt-out) and is told matching pipelines will run;
 *  - pipeline authority alone does not offer the switch.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mutate = vi.fn();
let canSuppress = true;
let canUpdatePipeline = true;

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/authorization', () => ({
  usePermission: () => ({
    can: (action: string, subject: string) => {
      if (action === 'suppress_triggers') return subject === 'Asset' && canSuppress;
      if (subject === 'Pipeline') return canUpdatePipeline && action === 'update';
      return true;
    },
  }),
}));
vi.mock('../../api/sampleData', () => ({
  SampleDataAlreadyLoadedError: class extends Error {},
  useIsSampleDataBusy: () => false,
  useLoadSampleData: () => ({ mutate, isPending: false }),
  useRemoveSampleData: () => ({ mutate: vi.fn(), isPending: false }),
  useSampleData: () => null,
}));

import { SampleDataControl } from '../SampleDataControl';

beforeEach(() => {
  mutate.mockClear();
  canSuppress = true;
  canUpdatePipeline = true;
});

const open = () => fireEvent.click(screen.getByText('SAMPLE.LOAD'));
const confirm = () => fireEvent.click(screen.getByText('SAMPLE.LOAD_CONFIRM'));

describe('SampleDataControl', () => {
  it('creates nothing until the user confirms', () => {
    render(<SampleDataControl />);
    open();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(mutate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText('ACTIONS.CANCEL'));
    expect(mutate).not.toHaveBeenCalled();
  });

  it('loads with pipelines off by default', () => {
    render(<SampleDataControl />);
    open();
    expect(screen.getByRole('checkbox')).not.toBeChecked();
    confirm();
    expect(mutate.mock.calls[0][0]).toMatchObject({ runPipelines: false });
  });

  it('lets pipelines run when the box is ticked', () => {
    render(<SampleDataControl />);
    open();
    fireEvent.click(screen.getByRole('checkbox'));
    expect(screen.getByRole('checkbox')).toBeChecked();
    confirm();
    expect(mutate.mock.calls[0][0]).toMatchObject({ runPipelines: true });
  });

  it('without the capability: no switch, a plain warning, and pipelines run', () => {
    canSuppress = false;
    render(<SampleDataControl />);
    open();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.getByText('SAMPLE.PIPELINES_WILL_RUN')).toBeInTheDocument();
    confirm();
    expect(mutate.mock.calls[0][0]).toMatchObject({ runPipelines: true });
  });

  it('pipeline authority alone does not offer the switch', () => {
    canSuppress = false;
    canUpdatePipeline = true;
    render(<SampleDataControl />);
    open();
    expect(screen.queryByRole('checkbox')).toBeNull();
    confirm();
    expect(mutate.mock.calls[0][0]).toMatchObject({ runPipelines: true });
  });
});

/**
 * RuntimePlacement — Unit Tests.
 *
 * Pins what an admin relies on:
 *   - every live Deployment is listed with its location, role and status;
 *   - a ready passive member of an active-passive model can be made active, and the change is
 *     a preview first, confirmed by one call naming that preview;
 *   - a refused preview cannot be confirmed, and a soft budget breach needs the box ticked;
 *   - an open Rollout shows its wave with abort (running) or retry (rollback_failed), and
 *     placement changes wait for it;
 *   - a pending plan can be applied or rejected;
 *   - the policy editor starts from the policy the model has and proposes a placement-change
 *     preview, never a direct write;
 *   - an open Rollout lists each member's outcome and whether it may still bill.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { RuntimePlacement } from '../components/RuntimePlacement';
import type { PlacementPreview, RuntimeInstallation, RuntimeRollout } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@/utils/logger');
vi.mock('@/shared/toast', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const state = { preview: undefined as PlacementPreview | undefined };
const requestPreview = vi.fn();
const confirm = vi.fn();
const rolloutAction = vi.fn();
const planAction = vi.fn();

vi.mock('../api', () => ({
  useRuntimeLocations: () => ({
    data: [
      { locationId: 'home', status: 'enabled', region: 'eu-west-1' },
      { locationId: 'loc-a', status: 'enabled', region: 'eu-central-1' },
      { locationId: 'loc-b', status: 'enabled', region: 'eu-north-1' },
      { locationId: 'loc-off', status: 'disabled' },
    ],
  }),
  usePlacementPreview: () => ({
    mutate: (body: unknown, opts: { onSuccess: (p: PlacementPreview) => void }) => {
      requestPreview(body);
      if (state.preview) opts.onSuccess(state.preview);
    },
  }),
  useConfirmPlacement: () => ({ mutate: confirm, isPending: false }),
  useRolloutAction: () => ({ mutate: rolloutAction, isPending: false }),
  usePlanAction: () => ({ mutate: planAction }),
}));

const member = (locationId: string, role: string, priority = 0) => ({
  locationId,
  profile: 'diffusers-async',
  driver: 'sagemaker-async',
  imageKey: 'sagemaker-serving-v1#amd64',
  role,
  priority,
  weight: 1,
});

function installation(over: Partial<RuntimeInstallation> = {}): RuntimeInstallation {
  return {
    installationId: 'iid-1',
    sourceKey: 'hf:org/model#default',
    providerModelId: 'hf-org-model',
    modelId: 'org/model',
    variant: 'default',
    displaySlug: 'model',
    desiredVersion: 'v1',
    status: 'ready',
    versions: [],
    placement: {
      policyVersion: 3,
      strategy: 'active-passive',
      minReady: 1,
      planDeadline: 'PT8H',
      failoverMode: 'none',
      members: [member('home', 'active'), member('loc-a', 'passive', 1)],
    },
    deployments: [
      {
        deploymentId: 'd-home',
        locationId: 'home',
        status: 'ready',
        role: 'active',
        driverId: 'sagemaker-async',
        currentVersion: 'v1',
      },
      {
        deploymentId: 'd-a',
        locationId: 'loc-a',
        status: 'ready',
        role: 'passive',
        priority: 1,
        driverId: 'sagemaker-async',
        currentVersion: 'v1',
      },
      { deploymentId: 'd-old', locationId: 'loc-x', status: 'removed', role: 'active' },
    ],
    rollouts: [],
    pendingPlans: [],
    ...over,
  };
}

const applicable = (over: Partial<PlacementPreview> = {}): PlacementPreview => ({
  previewId: 'p-1',
  status: 'applicable',
  warnings: [],
  estimates: { projectedPerMonthUsd: 100 } as never,
  ...over,
});

beforeEach(() => {
  vi.clearAllMocks();
  state.preview = applicable();
});

describe('RuntimePlacement', () => {
  it('lists the live Deployments with role and status', () => {
    render(<RuntimePlacement installation={installation()} />);
    const rows = screen.getAllByTestId('placement-deployment');
    expect(rows).toHaveLength(2);
    expect(within(rows[1]!).getByText('loc-a')).toBeInTheDocument();
    expect(within(rows[1]!).getByText(/passive \(1\)/)).toBeInTheDocument();
  });

  it('makes a passive member active through a preview and one confirming call', async () => {
    render(<RuntimePlacement installation={installation()} />);
    await userEvent.click(screen.getByText('AI_MODELS.PLACEMENT.MAKE_ACTIVE'));
    expect(requestPreview).toHaveBeenCalledWith({
      operation: 'failover',
      installationId: 'iid-1',
      promoteLocationId: 'loc-a',
    });
    expect(confirm).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('placement-confirm'));
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(confirm.mock.calls[0]![0]).toMatchObject({
      preview: { previewId: 'p-1' },
      acknowledgeBudgetBreach: false,
    });
  });

  it('a refused preview cannot be confirmed and shows its refusal', async () => {
    state.preview = applicable({
      status: 'refused',
      refusal: { code: 'LOCATION_NOT_READY', message: 'the Deployment in loc-a is updating' },
    });
    render(<RuntimePlacement installation={installation()} />);
    await userEvent.click(screen.getByText('AI_MODELS.PLACEMENT.MAKE_ACTIVE'));
    expect(screen.getByTestId('placement-refusal')).toHaveTextContent('LOCATION_NOT_READY');
    expect(screen.getByTestId('placement-confirm')).toBeDisabled();
  });

  it('a soft budget breach needs the acknowledgement', async () => {
    state.preview = applicable({ warnings: ['BUDGET_SOFT_BREACH'] });
    render(<RuntimePlacement installation={installation()} />);
    await userEvent.click(screen.getAllByText('AI_MODELS.PLACEMENT.REMOVE')[1]!);
    expect(requestPreview).toHaveBeenCalledWith({
      operation: 'remove-deployment',
      installationId: 'iid-1',
      deploymentId: 'd-a',
    });
    expect(screen.getByTestId('placement-confirm')).toBeDisabled();
    await userEvent.click(screen.getByTestId('placement-budget-ack'));
    await userEvent.click(screen.getByTestId('placement-confirm'));
    expect(confirm.mock.calls[0]![0]).toMatchObject({ acknowledgeBudgetBreach: true });
  });

  it('adds an enabled location that is not a member with the first member as template', async () => {
    render(<RuntimePlacement installation={installation()} />);
    const select = screen.getByTestId('placement-add-select');
    const options = within(select)
      .getAllByRole('option')
      .map((o) => (o as HTMLOptionElement).value);
    expect(options).toEqual(['', 'loc-b']); // home and loc-a are members, loc-off is disabled
    await userEvent.selectOptions(select, 'loc-b');
    await userEvent.click(screen.getByText('AI_MODELS.PLACEMENT.ADD'));
    expect(requestPreview).toHaveBeenCalledWith({
      operation: 'add-deployment',
      installationId: 'iid-1',
      member: { ...member('loc-b', 'passive', 2) },
    });
  });

  it('an open Rollout offers abort, blocks changes, and a failed rollback offers retry', async () => {
    const rollout: RuntimeRollout = {
      rolloutId: 'r-1',
      operation: 'upgrade',
      status: 'baking',
      currentWave: 0,
      waves: [{ name: 'canary', members: ['loc-a'], state: 'baking', deadline: 'PT2H' }],
      planDeadline: 'PT8H',
      startedAt: '2026-11-16T00:00:00Z',
    };
    const { rerender } = render(
      <RuntimePlacement installation={installation({ rollouts: [rollout] })} />
    );
    expect(screen.getByTestId('placement-rollout')).toHaveTextContent('canary');
    expect(screen.getByText('AI_MODELS.PLACEMENT.MAKE_ACTIVE').closest('button')).toBeDisabled();
    await userEvent.click(screen.getByText('AI_MODELS.PLACEMENT.ABORT'));
    expect(rolloutAction.mock.calls[0]![0]).toEqual({
      installationId: 'iid-1',
      rolloutId: 'r-1',
      action: 'abort',
    });
    rerender(
      <RuntimePlacement
        installation={installation({ rollouts: [{ ...rollout, status: 'rollback_failed' }] })}
      />
    );
    expect(screen.queryByText('AI_MODELS.PLACEMENT.ABORT')).toBeNull();
    await userEvent.click(screen.getByText('AI_MODELS.PLACEMENT.RETRY_ROLLBACK'));
    expect(rolloutAction.mock.calls[1]![0]).toMatchObject({ action: 'retry' });
  });

  it('applies or rejects a pending plan', async () => {
    const plan = {
      installationId: 'iid-1',
      planId: 'plan-1',
      status: 'pending',
      reason: 'ModelLocationEnabled (loc-b)',
      add: [member('loc-b', 'active')],
      remove: [],
      createdAt: '2026-11-16T00:00:00Z',
      expiresAt: '2026-11-23T00:00:00Z',
    };
    render(<RuntimePlacement installation={installation({ pendingPlans: [plan] })} />);
    await userEvent.click(screen.getByText('AI_MODELS.PLACEMENT.PLAN_CONFIRM'));
    await userEvent.click(screen.getByText('AI_MODELS.PLACEMENT.PLAN_REJECT'));
    expect(planAction.mock.calls.map((c) => c[0].action)).toEqual(['confirm', 'reject']);
  });

  it('edits the policy and previews a placement-change from the current policy', async () => {
    const base = installation();
    const placement = {
      ...base.placement!,
      waves: [{ name: 'all', members: '*' as const, deadline: 'PT8H' }],
      abort: { maxFailedDeployments: 1, maxErrorRatePct: 5, window: 'PT15M' },
      constraints: { allowedJurisdictions: ['EU'] },
    };
    render(<RuntimePlacement installation={{ ...base, placement }} />);
    await userEvent.click(screen.getByTestId('placement-edit-policy'));
    const editor = screen.getByTestId('placement-policy-editor');
    expect(within(editor).getByTestId('policy-jurisdictions')).toHaveValue('EU');
    await userEvent.selectOptions(within(editor).getByTestId('policy-strategy'), 'active-active');
    await userEvent.click(within(editor).getByTestId('policy-add-wave'));
    await userEvent.type(within(editor).getByTestId('policy-monthly-usd'), '500');
    await userEvent.click(within(editor).getByTestId('policy-preview'));
    expect(screen.queryByTestId('placement-policy-editor')).toBeNull();
    expect(confirm).not.toHaveBeenCalled();
    const body = requestPreview.mock.calls[0]![0];
    expect(body.operation).toBe('placement-change');
    expect(body.installationId).toBe('iid-1');
    expect(body.placement.strategy).toBe('active-active');
    expect(body.placement.members.map((m: { role: string }) => m.role)).toEqual([
      'active',
      'active',
    ]);
    expect(body.placement.rollout.waves).toEqual([
      { name: 'all', members: '*', deadline: 'PT8H' },
      { name: 'wave-2', members: '*', deadline: 'PT8H' },
    ]);
    expect(body.placement.rollout.abort).toEqual({
      maxFailedDeployments: 1,
      maxErrorRatePct: 5,
      window: 'PT15M',
    });
    expect(body.placement.constraints).toEqual({
      allowedJurisdictions: ['EU'],
      maxMonthlyCostUsd: 500,
    });
    await userEvent.click(screen.getByTestId('placement-confirm'));
    expect(confirm.mock.calls[0]![0].body.operation).toBe('placement-change');
  });

  it('the policy cannot be edited while a Rollout is open', () => {
    const rollout: RuntimeRollout = {
      rolloutId: 'r-1',
      operation: 'upgrade',
      status: 'running',
      currentWave: 0,
      waves: [],
      planDeadline: 'PT8H',
      startedAt: '2026-11-16T00:00:00Z',
    };
    render(<RuntimePlacement installation={installation({ rollouts: [rollout] })} />);
    expect(screen.getByTestId('placement-edit-policy')).toBeDisabled();
  });

  it("lists each Rollout member's outcome and whether it may still bill", () => {
    const rollout: RuntimeRollout = {
      rolloutId: 'r-1',
      operation: 'placement',
      status: 'running',
      currentWave: 0,
      waves: [],
      planDeadline: 'PT8H',
      startedAt: '2026-11-16T00:00:00Z',
      members: [
        {
          deploymentId: 'd-home',
          locationId: 'home',
          driverId: 'sagemaker-async',
          status: 'ready',
          resources: ['endpoint', 'model'],
          billing: true,
        },
        {
          deploymentId: 'd-b',
          locationId: 'loc-b',
          driverId: 'sagemaker-async',
          status: 'failed',
          errorCode: 'INSUFFICIENT_CAPACITY',
          resources: [],
          billing: false,
        },
      ],
    };
    render(<RuntimePlacement installation={installation({ rollouts: [rollout] })} />);
    const rows = screen.getAllByTestId('placement-rollout-member');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('AI_MODELS.PLACEMENT.MEMBER_BILLING');
    expect(rows[0]).toHaveTextContent('endpoint, model');
    expect(rows[1]).toHaveTextContent('INSUFFICIENT_CAPACITY');
    expect(rows[1]).toHaveTextContent('AI_MODELS.PLACEMENT.MEMBER_NOT_BILLING');
  });
});

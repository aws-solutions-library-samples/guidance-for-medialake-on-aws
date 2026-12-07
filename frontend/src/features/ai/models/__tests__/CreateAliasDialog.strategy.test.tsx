/**
 * CreateAliasDialog — routing strategy.
 *
 * Pins the wire contract the dialog produces: a routed alias carries its
 * `routingStrategy`; weights are sent ONLY under `weighted`; and a weighted
 * alias with no positive weight cannot be submitted (the backend would refuse
 * it with 422, so the UI must not offer a Create that is guaranteed to fail).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { CreateAliasDialog } from '../components/CreateAliasDialog';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@/utils/logger');

const mockMutate = vi.fn();
const mockUseSelectable = vi.fn();
vi.mock('../api', () => ({
  useCreateAlias: () => ({ mutate: mockMutate, isPending: false }),
  useSelectable: (...a: unknown[]) => mockUseSelectable(...a),
}));

const MODELS = [
  {
    kind: 'providerModel',
    providerId: 'bedrock',
    providerModelId: 'a',
    displayName: 'Model A',
    status: 'active',
    capabilities: ['chat'],
  },
  {
    kind: 'providerModel',
    providerId: 'bedrock',
    providerModelId: 'b',
    displayName: 'Model B',
    status: 'active',
    capabilities: ['chat'],
  },
];

async function pickOption(triggerName: string | RegExp, optionText: string) {
  const trigger = screen.getByRole('button', { name: triggerName });
  await userEvent.click(trigger);
  await userEvent.click(screen.getByRole('option', { name: new RegExp(optionText) }));
}

async function fillBasics() {
  await userEvent.type(screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/), 'A/B test');
  await pickOption(/AI_MODELS.ALIASES.MODE/, 'AI_MODELS.ALIASES.MODE_ROUTED');
}

describe('CreateAliasDialog — routing strategy', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseSelectable.mockReturnValue({ data: MODELS, isLoading: false });
  });

  it('shows the strategy selector only in routed mode, defaulting to rule_based', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    expect(screen.queryByText('AI_MODELS.ALIASES.STRATEGY.LABEL')).toBeNull();

    await pickOption(/AI_MODELS.ALIASES.MODE/, 'AI_MODELS.ALIASES.MODE_ROUTED');

    expect(screen.getByText('AI_MODELS.ALIASES.STRATEGY.LABEL')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.ALIASES.STRATEGY.RULE_BASED_HELP')).toBeInTheDocument();
    // No weight column under rule_based.
    expect(screen.queryByLabelText('AI_MODELS.ALIASES.WEIGHT')).toBeNull();
  });

  it('sends routingStrategy and per-route weights for a weighted alias', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    await fillBasics();
    await pickOption(/AI_MODELS.ALIASES.STRATEGY.LABEL/, 'AI_MODELS.ALIASES.STRATEGY.WEIGHTED');

    // Two routes; pick a model for each and set weights 70 / 30.
    await userEvent.click(screen.getByRole('button', { name: /ADD_ROUTE/ }));
    const targets = screen.getAllByRole('button', { name: /AI_MODELS.ALIASES.TARGET_MODEL/ });
    await userEvent.click(targets[0]);
    await userEvent.click(screen.getByRole('option', { name: /Model A/ }));
    await userEvent.click(targets[1]);
    await userEvent.click(screen.getByRole('option', { name: /Model B/ }));

    const weights = screen.getAllByLabelText('AI_MODELS.ALIASES.WEIGHT');
    await userEvent.clear(weights[0]);
    await userEvent.type(weights[0], '70');
    await userEvent.clear(weights[1]);
    await userEvent.type(weights[1], '30');

    // Live share captions.
    expect(screen.getByText('AI_MODELS.ALIASES.WEIGHT_SHARE:{"pct":70}')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.ALIASES.WEIGHT_SHARE:{"pct":30}')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.CREATE' }));

    expect(mockMutate).toHaveBeenCalledTimes(1);
    const [payload] = mockMutate.mock.calls[0];
    expect(payload.routingStrategy).toBe('weighted');
    expect(payload.routes.map((r: { conditions: unknown }) => r.conditions)).toEqual([
      { priority: 100, weight: 70 },
      { priority: 90, weight: 30 },
    ]);
  });

  it('does not send weights under a non-weighted strategy', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    await fillBasics();
    await pickOption(
      /AI_MODELS.ALIASES.STRATEGY.LABEL/,
      'AI_MODELS.ALIASES.STRATEGY.COST_OPTIMIZED'
    );
    await userEvent.click(screen.getByRole('button', { name: /ADD_ROUTE/ }));
    const targets = screen.getAllByRole('button', { name: /AI_MODELS.ALIASES.TARGET_MODEL/ });
    await userEvent.click(targets[0]);
    await userEvent.click(screen.getByRole('option', { name: /Model A/ }));
    await userEvent.click(targets[1]);
    await userEvent.click(screen.getByRole('option', { name: /Model B/ }));

    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.CREATE' }));

    const [payload] = mockMutate.mock.calls[0];
    expect(payload.routingStrategy).toBe('cost_optimized');
    for (const r of payload.routes) expect(r.conditions).not.toHaveProperty('weight');
  });

  it('blocks Create for a weighted alias with all-zero weights', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    await fillBasics();
    await pickOption(/AI_MODELS.ALIASES.STRATEGY.LABEL/, 'AI_MODELS.ALIASES.STRATEGY.WEIGHTED');
    await userEvent.click(screen.getByRole('button', { name: /ADD_ROUTE/ }));
    const targets = screen.getAllByRole('button', { name: /AI_MODELS.ALIASES.TARGET_MODEL/ });
    await userEvent.click(targets[0]);
    await userEvent.click(screen.getByRole('option', { name: /Model A/ }));
    await userEvent.click(targets[1]);
    await userEvent.click(screen.getByRole('option', { name: /Model B/ }));

    for (const w of screen.getAllByLabelText('AI_MODELS.ALIASES.WEIGHT')) {
      await userEvent.clear(w);
      await userEvent.type(w, '0');
    }

    const alert = screen.getByRole('alert');
    expect(
      within(alert).getByText('AI_MODELS.ALIASES.STRATEGY.WEIGHTED_NEEDS_WEIGHT')
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'common:ACTIONS.CREATE' })).toBeDisabled();
    expect(mockMutate).not.toHaveBeenCalled();
  });
});

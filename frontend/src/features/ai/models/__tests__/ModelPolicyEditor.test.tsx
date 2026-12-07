/**
 * ModelPolicyEditor — Unit Tests
 *
 * The editor is the admin surface for the tenant model policy. These tests pin
 * the behaviours that decide what users can reach:
 *   - it renders the LIVE mode from the server, not a hardcoded one;
 *   - "no policy yet" is a form with defaults, not an error;
 *   - allowlist patterns can be added (by catalog pick or typed glob) and removed;
 *   - saving sends the whole `UpdatePolicyInput` and chooses create vs update;
 *   - an empty allowlist cannot be saved (it would refuse every model);
 *   - the training-eligible toggle defaults OFF;
 *   - the global cross-Region inference toggle defaults OFF (absent ⇒ OFF).
 *
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { ModelPolicyEditor } from '../components/ModelPolicyEditor';
import { isValidModelPattern } from '../utils/policyPatterns';
import type { ModelPolicy } from '../types';

const permission = vi.hoisted(() => ({ allow: true }));
vi.mock('@/authorization', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/authorization')>()),
  usePermission: () => ({ can: () => permission.allow }),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@/utils/logger');

const mockUseModelPolicy = vi.fn();
const mockMutate = vi.fn();
const mockUseSaveModelPolicy = vi.fn();
const mockUseSelectable = vi.fn();
vi.mock('../api', () => ({
  useModelPolicy: () => mockUseModelPolicy(),
  useSaveModelPolicy: () => mockUseSaveModelPolicy(),
  useSelectable: () => mockUseSelectable(),
}));

const toastSuccess = vi.fn();
const toastError = vi.fn();
vi.mock('@/shared/components/ui/primitives', async (importActual) => {
  const actual = await importActual<typeof import('@/shared/components/ui/primitives')>();
  return {
    ...actual,
    toast: {
      success: (...a: unknown[]) => toastSuccess(...a),
      error: (...a: unknown[]) => toastError(...a),
    },
  };
});

const CATALOG = [
  {
    kind: 'providerModel',
    providerId: 'bedrock',
    providerModelId: 'anthropic.claude-3-haiku-20240307-v1:0',
    displayName: 'Claude 3 Haiku',
    status: 'active',
    capabilities: ['chat'],
  },
  {
    kind: 'alias',
    aliasId: 'default-chat',
    displayName: 'Default chat',
    capability: 'chat',
    status: 'active',
  },
];

const ALLOWLIST_POLICY: ModelPolicy = {
  tenantId: 't-1',
  mode: 'allowlist',
  allowedModels: ['bedrock/anthropic.claude-*'],
  blockedModels: [],
  allowCustomModels: true,
  allowTrainingEligibleModels: false,
  updatedBy: 'admin@example.com',
  updatedAt: '2026-09-01T00:00:00.000Z',
};

function setPolicy(policy: ModelPolicy | null, extra: Record<string, unknown> = {}) {
  mockUseModelPolicy.mockReturnValue({
    data: policy,
    isLoading: false,
    isError: false,
    ...extra,
  });
}

describe('isValidModelPattern', () => {
  it('accepts provider/model and provider/glob', () => {
    expect(isValidModelPattern('bedrock/anthropic.claude-*')).toBe(true);
    expect(isValidModelPattern('fireworks/accounts/fireworks/models/llama-*')).toBe(true);
    expect(isValidModelPattern('bedrock/*')).toBe(true);
  });

  it('rejects patterns with no provider segment or empty halves', () => {
    expect(isValidModelPattern('claude')).toBe(false);
    expect(isValidModelPattern('bedrock/')).toBe(false);
    expect(isValidModelPattern('/foo')).toBe(false);
    expect(isValidModelPattern('')).toBe(false);
  });
});

describe('ModelPolicyEditor', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseSaveModelPolicy.mockReturnValue({ mutate: mockMutate, isPending: false });
    mockUseSelectable.mockReturnValue({ data: CATALOG });
  });

  it('shows a spinner while the policy loads', () => {
    mockUseModelPolicy.mockReturnValue({ data: undefined, isLoading: true, isError: false });
    render(<ModelPolicyEditor />);
    expect(screen.getByTestId('policy-loading')).toBeInTheDocument();
  });

  it('renders the LIVE mode from the server rather than a hardcoded one', () => {
    setPolicy(ALLOWLIST_POLICY);
    render(<ModelPolicyEditor />);

    // Badge + the allowlist description, and no open-mode description.
    expect(screen.getAllByText('AI_MODELS.POLICY.MODE_ALLOWLIST').length).toBeGreaterThan(0);
    expect(screen.getByText('AI_MODELS.POLICY.ALLOWLIST_DESCRIPTION')).toBeInTheDocument();
    expect(screen.queryByText('AI_MODELS.POLICY.OPEN_DESCRIPTION')).not.toBeInTheDocument();
  });

  it('treats "no policy yet" as an open-mode form with defaults, not an error', () => {
    setPolicy(null);
    render(<ModelPolicyEditor />);

    expect(screen.getByText('AI_MODELS.POLICY.OPEN_DESCRIPTION')).toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.POLICY.NOT_CONFIGURED')).toBeInTheDocument();
    // Open mode has no pattern list.
    expect(screen.queryByTestId('policy-pattern-list')).not.toBeInTheDocument();
  });

  it('lists existing allowlist patterns as removable chips', async () => {
    setPolicy(ALLOWLIST_POLICY);
    render(<ModelPolicyEditor />);

    const list = screen.getByTestId('policy-pattern-list');
    expect(within(list).getByText('bedrock/anthropic.claude-*')).toBeInTheDocument();

    await userEvent.click(
      within(list).getByRole('button', {
        name: 'AI_MODELS.POLICY.REMOVE_PATTERN:{"pattern":"bedrock/anthropic.claude-*"}',
      })
    );
    expect(within(list).queryByText('bedrock/anthropic.claude-*')).not.toBeInTheDocument();
    expect(screen.getByText('AI_MODELS.POLICY.NO_PATTERNS')).toBeInTheDocument();
  });

  it('adds a typed glob pattern and saves the full input with PATCH semantics', async () => {
    setPolicy(ALLOWLIST_POLICY);
    render(<ModelPolicyEditor />);

    const input = screen.getByLabelText('AI_MODELS.POLICY.PATTERN_LABEL');
    await userEvent.type(input, 'bedrock/amazon.nova-*');
    await userEvent.click(screen.getByRole('button', { name: 'AI_MODELS.POLICY.ADD_PATTERN' }));

    const list = screen.getByTestId('policy-pattern-list');
    expect(within(list).getByText('bedrock/amazon.nova-*')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));

    expect(mockMutate).toHaveBeenCalledTimes(1);
    const [args] = mockMutate.mock.calls[0];
    expect(args).toEqual({
      exists: true,
      input: {
        mode: 'allowlist',
        allowedModels: ['bedrock/anthropic.claude-*', 'bedrock/amazon.nova-*'],
        blockedModels: [],
        allowCustomModels: true,
        allowTrainingEligibleModels: false,
        allowGlobalCrossRegionInference: false,
        requireNamedAlias: false,
        allowedLocations: [],
        allowedJurisdictions: [],
      },
    });
  });

  it('refuses to add an invalid pattern', async () => {
    setPolicy(ALLOWLIST_POLICY);
    render(<ModelPolicyEditor />);

    await userEvent.type(screen.getByLabelText('AI_MODELS.POLICY.PATTERN_LABEL'), 'no-slash');
    const add = screen.getByRole('button', { name: 'AI_MODELS.POLICY.ADD_PATTERN' });
    expect(add).toBeDisabled();
  });

  it('blocks saving an empty allowlist and warns', async () => {
    setPolicy({ ...ALLOWLIST_POLICY, allowedModels: ['bedrock/*'] });
    render(<ModelPolicyEditor />);

    const list = screen.getByTestId('policy-pattern-list');
    await userEvent.click(
      within(list).getByRole('button', {
        name: 'AI_MODELS.POLICY.REMOVE_PATTERN:{"pattern":"bedrock/*"}',
      })
    );

    expect(screen.getByRole('alert')).toHaveTextContent('AI_MODELS.POLICY.EMPTY_ALLOWLIST_WARNING');
    expect(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' })).toBeDisabled();
    expect(mockMutate).not.toHaveBeenCalled();
  });

  it('uses create semantics when no policy exists yet', async () => {
    setPolicy(null);
    render(<ModelPolicyEditor />);

    // Flip the training toggle so the form is dirty; the default must be OFF.
    const toggle = screen.getByRole('switch', {
      name: 'AI_MODELS.POLICY.ALLOW_TRAINING_ELIGIBLE',
    });
    expect(toggle).not.toBeChecked();
    await userEvent.click(toggle);

    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));

    expect(mockMutate).toHaveBeenCalledTimes(1);
    const [args] = mockMutate.mock.calls[0];
    expect(args.exists).toBe(false);
    expect(args.input.allowTrainingEligibleModels).toBe(true);
    expect(args.input.mode).toBe('open');
  });

  it('exposes the global cross-Region inference toggle, off when the policy predates it', async () => {
    // ALLOWLIST_POLICY carries no `allowGlobalCrossRegionInference`; absence must
    // read as OFF, matching the backend's deny-by-default.
    setPolicy(ALLOWLIST_POLICY);
    render(<ModelPolicyEditor />);

    const toggle = screen.getByRole('switch', { name: 'AI_MODELS.POLICY.ALLOW_GLOBAL_INFERENCE' });
    expect(toggle).not.toBeChecked();
    expect(
      screen.getByText('AI_MODELS.POLICY.GLOBAL_INFERENCE_DEFAULT_DENIED')
    ).toBeInTheDocument();
    await userEvent.click(toggle);
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));

    expect(mockMutate).toHaveBeenCalledTimes(1);
    const [args] = mockMutate.mock.calls[0];
    expect(args.input.allowGlobalCrossRegionInference).toBe(true);
    // A separate axis: flipping it must not touch the training-eligible opt-in.
    expect(args.input.allowTrainingEligibleModels).toBe(false);
  });

  it('reflects a saved global cross-Region inference opt-in', () => {
    setPolicy({ ...ALLOWLIST_POLICY, allowGlobalCrossRegionInference: true });
    render(<ModelPolicyEditor />);

    expect(
      screen.getByRole('switch', { name: 'AI_MODELS.POLICY.ALLOW_GLOBAL_INFERENCE' })
    ).toBeChecked();
  });

  it('exposes the requireNamedAlias governance toggle, off by default', async () => {
    setPolicy(ALLOWLIST_POLICY);
    render(<ModelPolicyEditor />);

    const toggle = screen.getByRole('switch', { name: 'AI_MODELS.POLICY.REQUIRE_NAMED_ALIAS' });
    expect(toggle).not.toBeChecked();
    await userEvent.click(toggle);
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));

    const [args] = mockMutate.mock.calls[0];
    expect(args.input.requireNamedAlias).toBe(true);
  });

  it('keeps Save disabled until something changes', () => {
    setPolicy(ALLOWLIST_POLICY);
    render(<ModelPolicyEditor />);
    expect(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' })).toBeDisabled();
  });
});

describe('ModelPolicyEditor for a reader', () => {
  it('cannot save or reset a change without models:update', async () => {
    permission.allow = false;
    try {
      setPolicy(ALLOWLIST_POLICY);
      render(<ModelPolicyEditor />);
      await userEvent.type(
        screen.getByLabelText('AI_MODELS.POLICY.PATTERN_LABEL'),
        'bedrock/amazon.nova-*'
      );
      await userEvent.click(screen.getByRole('button', { name: 'AI_MODELS.POLICY.ADD_PATTERN' }));
      expect(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' })).toBeDisabled();
      expect(screen.getByRole('button', { name: 'common:ACTIONS.RESET' })).toBeDisabled();
      expect(mockMutate).not.toHaveBeenCalled();
    } finally {
      permission.allow = true;
    }
  });
});

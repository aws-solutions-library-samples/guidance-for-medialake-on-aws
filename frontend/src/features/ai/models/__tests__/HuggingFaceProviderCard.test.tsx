/**
 * HuggingFaceProviderCard — Unit Tests (runtime-models-huggingface tasks 2.3 and 2.7).
 *
 * Pins the behaviours that decide where a tenant's data goes and who pays:
 *   - billing in effect is shown, and switching to an organization needs its name;
 *   - each downstream shows its company and posture;
 *   - allowing a downstream with an unstated or training posture asks first, and the
 *     acceptance is sent with the allow; a "does not train" one is allowed directly;
 *   - "Use recommended" names the companies and sends the current version;
 *   - RECOMMENDATION_CHANGED tells the admin to review again;
 *   - added models are validated as `owner/name` and marked unreviewed;
 *   - trust badges render for each trust level.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  HuggingFaceProviderCard,
  HuggingFaceTrustBadge,
} from '../components/HuggingFaceProviderCard';
import type { HuggingFaceSettingsView } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@/utils/logger');

const mockUseSettings = vi.fn();
const mockMutate = vi.fn();
vi.mock('../api', () => ({
  useHuggingFaceSettings: () => mockUseSettings(),
  useUpdateHuggingFaceSettings: () => ({ mutate: mockMutate, isPending: false }),
}));

const toastSuccess = vi.fn();
const toastError = vi.fn();
vi.mock('@/shared/toast', () => ({
  toast: {
    success: (...a: unknown[]) => toastSuccess(...a),
    error: (...a: unknown[]) => toastError(...a),
  },
}));

function view(over: Partial<HuggingFaceSettingsView> = {}): HuggingFaceSettingsView {
  return {
    providerId: 'huggingface',
    billingMode: 'personal',
    billTo: null,
    billingByDownstream: 'unknown',
    tokenCheck: null,
    allowedDownstream: [],
    allowedModels: [],
    downstreams: [
      {
        id: 'fal-ai',
        company: 'fal',
        trainsOnInput: 'false',
        retention: 'Deleted after 30 days',
        sources: ['https://fal.ai/terms'],
        reviewedAt: '2026-11-01',
        allowed: false,
        needsAcceptance: false,
        acceptance: null,
      },
      {
        id: 'replicate',
        company: 'Replicate',
        trainsOnInput: 'unknown',
        retention: null,
        sources: ['https://replicate.com/terms'],
        reviewedAt: '2026-11-01',
        allowed: false,
        needsAcceptance: true,
        acceptance: null,
      },
    ],
    recommendation: {
      version: 1,
      byTaskGroup: { images: ['fal-ai'], video: ['fal-ai', 'replicate'], speech: ['fal-ai'] },
      downstreams: [
        { id: 'fal-ai', company: 'fal', trainsOnInput: 'false', needsAcceptance: false },
        { id: 'replicate', company: 'Replicate', trainsOnInput: 'unknown', needsAcceptance: true },
      ],
      appliedVersion: null,
      changedSinceApplied: false,
    },
    remoteModels: [
      {
        repo: 'black-forest-labs/FLUX.1-schnell',
        task: 'text-to-image',
        trust: 'reviewed',
        license: 'Apache-2.0',
      },
    ],
    ...over,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseSettings.mockReturnValue({ data: view(), isLoading: false, error: null });
});

describe('HuggingFaceProviderCard', () => {
  it('shows the billing in effect', () => {
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    expect(screen.getByText(/BILLING_IN_EFFECT_PERSONAL/)).toBeInTheDocument();
    mockUseSettings.mockReturnValue({
      data: view({ billingMode: 'organization', billTo: 'acme' }),
      isLoading: false,
      error: null,
    });
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    expect(screen.getByText(/BILLING_IN_EFFECT_ORG:\{"org":"acme"\}/)).toBeInTheDocument();
  });

  it('asks for the organization name before switching billing to it', async () => {
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    await userEvent.click(
      screen.getByRole('radio', { name: 'AI_MODELS.HUGGINGFACE.BILLING_ORGANIZATION' })
    );
    expect(mockMutate).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText('AI_MODELS.HUGGINGFACE.BILL_TO'), 'acme');
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.SAVE' }));
    expect(mockMutate.mock.calls[0][0]).toEqual({ billingMode: 'organization', billTo: 'acme' });
  });

  it('shows each downstream with its company and posture', () => {
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    const fal = screen.getByTestId('hf-downstream-fal-ai');
    expect(within(fal).getByText('AI_MODELS.HUGGINGFACE.POSTURE_FALSE')).toBeInTheDocument();
    const rep = screen.getByTestId('hf-downstream-replicate');
    expect(within(rep).getByText('AI_MODELS.HUGGINGFACE.POSTURE_UNKNOWN')).toBeInTheDocument();
    expect(within(rep).getByText('AI_MODELS.HUGGINGFACE.NEEDS_ACCEPTANCE')).toBeInTheDocument();
  });

  it('allows a "does not train" downstream directly', async () => {
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    await userEvent.click(within(screen.getByTestId('hf-downstream-fal-ai')).getByRole('switch'));
    expect(mockMutate.mock.calls[0][0]).toEqual({ allowedDownstream: ['fal-ai'] });
  });

  it('asks before allowing an unstated posture, then sends the acceptance with it', async () => {
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    await userEvent.click(
      within(screen.getByTestId('hf-downstream-replicate')).getByRole('switch')
    );
    expect(mockMutate).not.toHaveBeenCalled();
    const dialog = await screen.findByTestId('hf-accept-posture');
    expect(within(dialog).getByText(/ACCEPT_DESC_UNKNOWN/)).toBeInTheDocument();
    expect(
      within(dialog).getByRole('link', { name: 'https://replicate.com/terms' })
    ).toBeInTheDocument();
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'AI_MODELS.HUGGINGFACE.ACCEPT_AND_ALLOW' })
    );
    expect(mockMutate.mock.calls[0][0]).toEqual({
      allowedDownstream: ['replicate'],
      acceptPosture: ['replicate'],
    });
  });

  it('offers revoking an acceptance', async () => {
    const v = view();
    v.downstreams[1] = {
      ...v.downstreams[1],
      allowed: true,
      acceptance: { acceptedBy: 'admin@x', acceptedAt: '', trainsOnInput: 'unknown' },
    };
    mockUseSettings.mockReturnValue({ data: v, isLoading: false, error: null });
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    const rep = screen.getByTestId('hf-downstream-replicate');
    expect(within(rep).getByText(/ACCEPTED_BY:\{"who":"admin@x"\}/)).toBeInTheDocument();
    await userEvent.click(
      within(rep).getByRole('button', { name: 'AI_MODELS.HUGGINGFACE.REVOKE' })
    );
    expect(mockMutate.mock.calls[0][0]).toEqual({ revokePosture: ['replicate'] });
  });

  it('"Use recommended" names the companies and sends the current version', async () => {
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    expect(screen.getAllByText('Replicate').length).toBeGreaterThan(0);
    await userEvent.click(
      screen.getByRole('button', { name: 'AI_MODELS.HUGGINGFACE.USE_RECOMMENDED' })
    );
    expect(mockMutate.mock.calls[0][0]).toEqual({
      useRecommended: 1,
      acceptPosture: ['replicate'],
    });
  });

  it('tells the admin to review when the recommendation changed underneath them', async () => {
    mockMutate.mockImplementation((_patch, opts) =>
      opts.onError({ code: 'RECOMMENDATION_CHANGED' })
    );
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    await userEvent.click(
      screen.getByRole('button', { name: 'AI_MODELS.HUGGINGFACE.USE_RECOMMENDED' })
    );
    expect(toastError).toHaveBeenCalledWith('AI_MODELS.HUGGINGFACE.RECOMMENDATION_CHANGED');
  });

  it('flags a recommendation that changed since it was applied', () => {
    const v = view();
    v.recommendation = {
      ...v.recommendation,
      version: 2,
      appliedVersion: 1,
      changedSinceApplied: true,
    };
    mockUseSettings.mockReturnValue({ data: v, isLoading: false, error: null });
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    expect(screen.getByText(/RECOMMENDATION_UPDATED:\{"from":1,"to":2\}/)).toBeInTheDocument();
  });

  it('adds only well-formed, new repositories to the allowlist', async () => {
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    const input = screen.getByLabelText('AI_MODELS.HUGGINGFACE.ADD_MODEL');
    const add = screen.getByRole('button', { name: 'common:ACTIONS.ADD' });
    await userEvent.type(input, 'not a repo');
    expect(add).toBeDisabled();
    await userEvent.clear(input);
    await userEvent.type(input, 'black-forest-labs/FLUX.1-schnell');
    expect(add).toBeDisabled(); // already reviewed
    await userEvent.clear(input);
    await userEvent.type(input, 'acme/whisper-tuned');
    await userEvent.click(add);
    expect(mockMutate.mock.calls[0][0]).toEqual({ allowedModels: ['acme/whisper-tuned'] });
  });

  it('shows a failed token check', () => {
    mockUseSettings.mockReturnValue({
      data: view({
        tokenCheck: {
          checkedAt: '',
          ok: false,
          tokenRole: 'fineGrained',
          inferencePermission: false,
          orgMember: null,
          reason: 'missing inference permission',
        },
      }),
      isLoading: false,
      error: null,
    });
    render(<HuggingFaceProviderCard providerId="huggingface" />);
    expect(screen.getByRole('alert')).toHaveTextContent('missing inference permission');
  });
});

describe('HuggingFaceTrustBadge', () => {
  it.each(['tested', 'reviewed', 'unreviewed'] as const)('labels %s', (trust) => {
    render(<HuggingFaceTrustBadge trust={trust} />);
    expect(
      screen.getByText(`AI_MODELS.HUGGINGFACE.TRUST_${trust.toUpperCase()}`)
    ).toBeInTheDocument();
  });

  it('renders nothing for a non-Hugging Face row', () => {
    const { container } = render(<HuggingFaceTrustBadge />);
    expect(container).toBeEmptyDOMElement();
  });
});

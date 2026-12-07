/**
 * OnboardProviderDialog — one label, placeholders follow the selected type.
 *
 * Found on a test deployment: with Higgsfield selected the fields still suggested
 * "my-fireworks" / "Fireworks AI", which reads as the expected values.
 *
 * The "Provider ID" field is gone: the id IS the type (adapters, model references
 * and shipped templates all address `bedrock`, `twelvelabs`, …), so a typed id —
 * the old placeholder suggested `my-bedrock` — produced a provider nothing could
 * invoke. The server sets the id from the type and the form never asks.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { OnboardProviderDialog } from '../components/OnboardProviderDialog';
import { ApiError } from '@/shared/api';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/utils/logger');

const mockMutate = vi.fn();
const mockReset = vi.fn();
const createState = { isError: false, error: null as unknown };
const providersState = { data: [] as Array<{ providerId: string }> };
vi.mock('../api', () => ({
  useCreateProvider: () => ({
    mutate: mockMutate,
    reset: mockReset,
    isPending: false,
    get isError() {
      return createState.isError;
    },
    get error() {
      return createState.error;
    },
  }),
  useProviders: () => ({ data: providersState.data, isLoading: false }),
}));
vi.mock('@/features/integrations/api', () => ({
  useIntegrations: () => ({ data: [], isLoading: false }),
}));

describe('OnboardProviderDialog', () => {
  beforeEach(() => {
    mockMutate.mockReset();
    createState.isError = false;
    createState.error = null;
    providersState.data = [];
  });

  it('asks for no provider id', () => {
    render(<OnboardProviderDialog isOpen onClose={() => {}} />);
    expect(screen.getByRole('dialog', { name: 'AI_MODELS.PROVIDERS.ONBOARD' })).toBeInTheDocument();
    expect(screen.queryByLabelText(/PROVIDER_ID/)).toBeNull();
    expect(screen.queryByPlaceholderText(/^my-/)).toBeNull();
  });

  it('display-name placeholder tracks the selected provider type', async () => {
    render(<OnboardProviderDialog isOpen onClose={() => {}} />);
    const name = screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/);
    expect(name).toHaveAttribute('placeholder', 'AI_MODELS.PROVIDER_TYPES.BEDROCK');

    await userEvent.click(screen.getByRole('button', { name: /AI_MODELS.FIELDS.PROVIDER_TYPE/ }));
    await userEvent.click(
      screen.getByRole('option', { name: 'AI_MODELS.PROVIDER_TYPES.HIGGSFIELD' })
    );
    expect(name).toHaveAttribute('placeholder', 'AI_MODELS.PROVIDER_TYPES.HIGGSFIELD');
    expect(screen.queryByPlaceholderText(/fireworks/i)).toBeNull();
  });

  it('offers AudioShake as a provider type, onboarded with an API-key credential', async () => {
    render(<OnboardProviderDialog isOpen onClose={() => {}} />);

    await userEvent.click(screen.getByRole('button', { name: /AI_MODELS.FIELDS.PROVIDER_TYPE/ }));
    await userEvent.click(
      screen.getByRole('option', { name: 'AI_MODELS.PROVIDER_TYPES.AUDIOSHAKE' })
    );

    expect(screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/)).toHaveAttribute(
      'placeholder',
      'AI_MODELS.PROVIDER_TYPES.AUDIOSHAKE'
    );
    // A keyed SaaS provider: onboarding needs an API-key credential, as for ElevenLabs.
    // Its id is its type (`audioshake`), which every AudioShake path addresses it by.
    expect(screen.getByText('AI_MODELS.PROVIDERS.NO_INTEGRATIONS')).toBeInTheDocument();
    expect(screen.queryByLabelText(/PROVIDER_ID/)).toBeNull();
  });

  it('submits type and display name only; the id is the server’s to set', async () => {
    render(<OnboardProviderDialog isOpen onClose={() => {}} />);
    await userEvent.type(screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/), 'Bedrock (prod)');
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.CREATE' }));

    expect(mockMutate).toHaveBeenCalledTimes(1);
    const [payload] = mockMutate.mock.calls[0];
    expect(payload).toMatchObject({ type: 'bedrock', displayName: 'Bedrock (prod)' });
    expect(payload).not.toHaveProperty('providerId');
  });

  // The id IS the type, so a type can be onboarded once per tenant. Saying so
  // up front beats a 409 the person cannot act on from a form with no id field.
  it('refuses to submit a type that is already onboarded, and says why', async () => {
    providersState.data = [{ providerId: 'bedrock' }];
    render(<OnboardProviderDialog isOpen onClose={() => {}} />);
    await userEvent.type(screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/), 'Bedrock');

    expect(screen.getByRole('status')).toHaveTextContent('AI_MODELS.PROVIDERS.ALREADY_ONBOARDED');
    expect(screen.getByRole('button', { name: 'common:ACTIONS.CREATE' })).toBeDisabled();

    await userEvent.click(screen.getByRole('button', { name: /AI_MODELS.FIELDS.PROVIDER_TYPE/ }));
    await userEvent.click(screen.getByRole('option', { name: 'AI_MODELS.PROVIDER_TYPES.FAL' }));
    expect(screen.queryByRole('status')).toBeNull();
  });

  // A rejected create used to leave the dialog open with no visible change.
  it('shows the server message when the create is rejected', () => {
    createState.isError = true;
    createState.error = new ApiError({
      status: 409,
      error: {
        code: 'PROVIDER_ID_CONFLICT',
        message: "Provider 'fal' already exists",
        correlationId: 'qa-correlation-id',
        timestamp: '2026-10-14T00:00:00.000Z',
      },
    });
    render(<OnboardProviderDialog isOpen onClose={() => {}} />);
    expect(screen.getByRole('alert')).toHaveTextContent(/already exists/);
  });
});

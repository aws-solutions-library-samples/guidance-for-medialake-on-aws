/**
 * CreateAliasDialog — required fields and target availability.
 *
 * Display Name was silently required: Create stayed disabled with no marker
 * and no message. And the target picker ignored the selectable metadata, so a
 * model the integration cannot invoke — or the tenant policy refuses — looked
 * as selectable as any other.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { CreateAliasDialog } from '../components/CreateAliasDialog';
import { ApiError } from '@/shared/api';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@/utils/logger');

const mockMutate = vi.fn();
const mockUseSelectable = vi.fn();
const createState = { isError: false, error: null as unknown };
vi.mock('../api', () => ({
  useCreateAlias: () => ({
    mutate: mockMutate,
    reset: vi.fn(),
    isPending: false,
    get isError() {
      return createState.isError;
    },
    get error() {
      return createState.error;
    },
  }),
  useSelectable: (...a: unknown[]) => mockUseSelectable(...a),
}));

const MODELS = [
  {
    kind: 'providerModel',
    providerId: 'elevenlabs',
    providerModelId: 'eleven_flash_v2_5',
    displayName: 'Flash',
    status: 'active',
    capabilities: ['audio'],
  },
  {
    kind: 'providerModel',
    providerId: 'elevenlabs',
    providerModelId: 'eleven_ttv_v3',
    displayName: 'Voice Design',
    status: 'active',
    capabilities: ['audio'],
    unsupportedReason: 'voice design is not supported yet',
  },
  {
    kind: 'providerModel',
    providerId: 'elevenlabs',
    providerModelId: 'eleven_v3',
    displayName: 'Refused',
    status: 'active',
    capabilities: ['audio'],
    allowedByPolicy: false,
  },
  {
    kind: 'providerModel',
    providerId: 'audioshake',
    providerModelId: 'music',
    displayName: 'Gated',
    status: 'active',
    capabilities: ['audio'],
    accessRequired: true,
  },
];

const createButton = () => screen.getByRole('button', { name: 'common:ACTIONS.CREATE' });

async function openTargetPicker() {
  await userEvent.click(screen.getByRole('button', { name: /AI_MODELS.ALIASES.TARGET_MODEL/ }));
}

describe('CreateAliasDialog — required fields', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    createState.isError = false;
    createState.error = null;
    mockUseSelectable.mockReturnValue({ data: MODELS, isLoading: false });
  });

  it('marks Display Name as required and asks for no alias id', () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    expect(screen.getByText('AI_MODELS.ALIASES.REQUIRED_HINT')).toBeInTheDocument();
    expect(screen.getByLabelText('AI_MODELS.FIELDS.DISPLAY_NAME *')).toBeRequired();
    // The id is derived server-side; a second identifier field is exactly what
    // this form must not have.
    expect(screen.queryByLabelText(/ALIAS_ID/)).toBeNull();
    expect(screen.getByText('AI_MODELS.ALIASES.ID_HELP')).toBeInTheDocument();
    // No errors on an untouched dialog.
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('previews the stable id a template would reference as the name is typed', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    const name = screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/);
    await userEvent.type(name, 'Fast Chat (EU)');

    expect(
      screen.getByText('AI_MODELS.ALIASES.ID_WILL_BE:{"id":"fast-chat-eu"}')
    ).toBeInTheDocument();
    expect(name).toHaveAttribute('aria-describedby', 'create-alias-id-preview');
  });

  it('explains a missing Display Name instead of silently disabling Create', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    await openTargetPicker();
    await userEvent.click(screen.getByRole('option', { name: /Flash/ }));

    expect(createButton()).toBeDisabled();
    expect(
      screen.getByText('AI_MODELS.ALIASES.FIELD_REQUIRED:{"field":"AI_MODELS.FIELDS.DISPLAY_NAME"}')
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/)).toHaveAttribute(
      'aria-describedby',
      'create-alias-display-name-error'
    );

    await userEvent.type(screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/), 'TTS');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(createButton()).toBeEnabled();
  });

  it('flags a required field once it has been left empty', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    await userEvent.click(screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/));
    await userEvent.tab();
    expect(
      screen.getByText('AI_MODELS.ALIASES.FIELD_REQUIRED:{"field":"AI_MODELS.FIELDS.DISPLAY_NAME"}')
    ).toBeInTheDocument();
  });

  it('has an accessible name', () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    expect(screen.getByRole('dialog', { name: 'AI_MODELS.ALIASES.CREATE' })).toBeInTheDocument();
  });

  // A rejected create (route target gone from the catalog, policy refusal) used to
  // leave the dialog open with no visible change.
  it('shows the server message when the create is rejected', () => {
    createState.isError = true;
    createState.error = new ApiError({
      status: 400,
      error: {
        code: 'PROVIDER_MODEL_NOT_FOUND',
        message: 'Referenced provider model(s) not found in catalog: fal/x',
        correlationId: 'qa-correlation-id',
        timestamp: '2026-10-14T00:00:00.000Z',
      },
    });
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    expect(screen.getByRole('alert')).toHaveTextContent(/not found in catalog/);
  });
});

describe('CreateAliasDialog — target availability', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseSelectable.mockReturnValue({ data: MODELS, isLoading: false });
  });

  it('labels and disables non-invocable and policy-refused models', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    await openTargetPicker();

    const ok = screen.getByRole('option', { name: /Flash/ });
    const notInvocable = screen.getByRole('option', { name: /Voice Design/ });
    const refused = screen.getByRole('option', { name: /Refused/ });

    expect(ok).not.toHaveAttribute('aria-disabled', 'true');
    expect(notInvocable).toHaveAttribute('aria-disabled', 'true');
    expect(notInvocable).toHaveTextContent('FORM.MODEL_NOT_INVOCABLE');
    expect(refused).toHaveAttribute('aria-disabled', 'true');
    expect(refused).toHaveTextContent('FORM.MODEL_NOT_ALLOWED_BY_POLICY');
  });

  it('labels and disables a model the provider account is not entitled to', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    await openTargetPicker();

    const gated = screen.getByRole('option', { name: /Gated/ });
    expect(gated).toHaveAttribute('aria-disabled', 'true');
    expect(gated).toHaveTextContent('FORM.MODEL_ACCESS_REQUIRED');
    expect(gated).not.toHaveTextContent('FORM.MODEL_NOT_INVOCABLE');
    expect(gated).not.toHaveTextContent('FORM.MODEL_NOT_ALLOWED_BY_POLICY');
  });

  it('a disabled model cannot become the alias target', async () => {
    render(<CreateAliasDialog isOpen onClose={() => {}} />);
    await userEvent.type(screen.getByLabelText(/AI_MODELS.FIELDS.DISPLAY_NAME/), 'VD');
    await openTargetPicker();
    await userEvent.click(screen.getByRole('option', { name: /Voice Design/ }));
    // A disabled option does not select, so the listbox is still open.
    await userEvent.keyboard('{Escape}');

    expect(
      screen.getByRole('button', { name: /AI_MODELS.ALIASES.TARGET_MODEL/ })
    ).not.toHaveTextContent('Voice Design');
    expect(createButton()).toBeDisabled();
    expect(mockMutate).not.toHaveBeenCalled();
  });
});

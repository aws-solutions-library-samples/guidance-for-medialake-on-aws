/**
 * CreateIntegrationDialog — Unit Tests
 *
 * Tests form rendering, validation, dynamic credential fields based on auth method,
 * and submission flow.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger');

const mockMutate = vi.fn();
vi.mock('@/features/integrations/api', () => ({
  useCreateIntegration: () => ({
    mutate: mockMutate,
    isPending: false,
  }),
}));

// PARTIAL mock, deliberately. A bare object replaces the whole module, so every
// icon it omits becomes undefined for the entire graph — and the graph is shared.
// `ToastCard` joining it via `Toaster` broke both integrations suites on
// `CheckCircle`, which this feature never references. That is the tripwire this
// file's own note above warns about, so unlisted icons now resolve to the real
// ones and only `Plus` is overridden for its testid.
vi.mock('lucide-react', async (importOriginal) => ({
  ...(await importOriginal<typeof import('lucide-react')>()),
  Plus: (props: Record<string, unknown>) => <span data-testid="icon-plus" {...props} />,
}));

// Subject under test — STATIC imports, deliberately
//
// These were `await import(...)` inside each test body. `vi.mock` is hoisted above
// every import by vitest, so the dynamic form bought nothing: the mocks above apply
// either way.
//
// What it cost was real. Resolving this module graph inside a test body spends the
// per-test 5000ms budget on module loading — `CreateIntegrationDialog` measured
// 3833ms in isolation, 77% of it — so ANY change that adds weight to the shared
// graph tipped this suite over. It was demonstrated: enabling two DataGrid features
// on the cost panels, which this feature never touches, failed both integrations
// suites consistently. A test that fails because of an unrelated module is a
// tripwire, not a gate.
//
// Hoisted rather than given a longer timeout: a bigger budget still charges module
// loading to the tests, and the next module to join the graph moves the tripwire
// instead of removing it. Setup time is not counted against the per-test timeout.

import { CreateIntegrationDialog } from '@/shared/components/integrations/CreateIntegrationDialog';
import { authMethodsForType } from '@/shared/components/integrations/integrationAuthMethods';
import { ApiError } from '@/shared/api';

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

async function renderDialog(isOpen = true) {
  const onClose = vi.fn();
  const onCreated = vi.fn();
  const result = render(
    <CreateIntegrationDialog isOpen={isOpen} onClose={onClose} onCreated={onCreated} />,
    { wrapper: createWrapper() }
  );
  return { ...result, onClose, onCreated };
}

// Tests

describe('CreateIntegrationDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders nothing when closed', async () => {
    const { container } = await renderDialog(false);
    expect(container.querySelector('[role="dialog"]')).not.toBeInTheDocument();
  });

  it('renders dialog title when open', async () => {
    await renderDialog();
    expect(screen.getByText('DIALOGS.CREATE_TITLE')).toBeInTheDocument();
  });

  it('renders basic form fields', async () => {
    await renderDialog();

    expect(screen.getByText('FORM.NAME')).toBeInTheDocument();
    expect(screen.getByText('FORM.DESCRIPTION')).toBeInTheDocument();
    expect(screen.getByText('FORM.TYPE')).toBeInTheDocument();
    expect(screen.getByText('FORM.AUTH_METHOD')).toBeInTheDocument();
  });

  // The technical `name` is derived server-side from the friendly name. A second
  // "Display Name" field next to it read as a request for an identifier, so the
  // form asks for exactly one label.
  it('asks for a single name and no separate identifier', async () => {
    await renderDialog();

    expect(screen.queryByText('FORM.DISPLAY_NAME')).not.toBeInTheDocument();
    expect(screen.getAllByPlaceholderText('FORM.NAME_PLACEHOLDER')).toHaveLength(1);
  });

  it('renders cancel and create buttons', async () => {
    await renderDialog();

    expect(screen.getByText('common:ACTIONS.CANCEL')).toBeInTheDocument();
    expect(screen.getByText('ACTIONS.CREATE')).toBeInTheDocument();
  });

  it('renders rotation config toggle', async () => {
    await renderDialog();

    expect(screen.getByText('FORM.ROTATION_ENABLED')).toBeInTheDocument();
  });

  it('renders tags input', async () => {
    await renderDialog();

    expect(screen.getByText('FORM.TAGS')).toBeInTheDocument();
  });

  it('shows validation errors when submitting empty form', async () => {
    const user = userEvent.setup();
    await renderDialog();

    const createBtn = screen.getByText('ACTIONS.CREATE');
    await user.click(createBtn);

    // Should show validation errors for required fields
    expect(screen.getByText('VALIDATION.NAME_REQUIRED')).toBeInTheDocument();
    expect(screen.getByText('VALIDATION.TYPE_REQUIRED')).toBeInTheDocument();
    expect(screen.getByText('VALIDATION.AUTH_METHOD_REQUIRED')).toBeInTheDocument();
  });

  // Type/auth-method pairing
  //
  // The API rejects `secure_value` with anything but `opaque`, and `opaque` with
  // any other type. Offering the unfiltered list let the form submit a request
  // that could only ever come back as a 400.

  it('offers only the opaque auth method for secure_value', async () => {
    expect(authMethodsForType('secure_value').map((m) => m.id)).toEqual(['opaque']);
  });

  it('keeps opaque out of the list for every other type', async () => {
    for (const type of [
      'inference_provider',
      'search_provider',
      'pipeline_node',
      'notification_channel',
      'custom',
      '',
    ] as const) {
      const ids = authMethodsForType(type).map((m) => m.id);
      expect(ids).not.toContain('opaque');
      expect(ids).toContain('api_key');
    }
  });

  it('preselects opaque when opened with defaultType secure_value', async () => {
    render(
      <CreateIntegrationDialog
        isOpen
        onClose={vi.fn()}
        onCreated={vi.fn()}
        defaultType="secure_value"
      />,
      { wrapper: createWrapper() }
    );

    // The single valid method is settled up front rather than left to a choice
    // of one, and the opaque value field is the one shown.
    expect(screen.getAllByText('AUTH_METHODS.OPAQUE').length).toBeGreaterThan(0);
    expect(screen.getByPlaceholderText('FORM.SECURE_VALUE_PLACEHOLDER')).toBeInTheDocument();
  });

  // Server-side rejection feedback
  //
  // The mutation previously passed only onSuccess, so a rejected create left the
  // dialog open and unchanged — the reason reached the console and nothing else.

  it('shows the server message when the create is rejected', async () => {
    const user = userEvent.setup();
    mockMutate.mockImplementation((_input: unknown, opts: { onError?: (e: unknown) => void }) => {
      opts.onError?.(
        new ApiError({
          status: 400,
          error: {
            code: 'VALIDATION_ERROR',
            message: "type 'secure_value' requires auth_method 'opaque'",
            correlationId: 'qa-correlation-id',
            timestamp: '2026-08-17T00:00:00.000Z',
          },
        })
      );
    });

    render(
      <CreateIntegrationDialog
        isOpen
        onClose={vi.fn()}
        onCreated={vi.fn()}
        defaultType="secure_value"
      />,
      { wrapper: createWrapper() }
    );

    await user.type(screen.getByPlaceholderText('FORM.NAME_PLACEHOLDER'), 'qa-name');
    await user.type(screen.getByPlaceholderText('FORM.SECURE_VALUE_PLACEHOLDER'), 'synthetic');
    await user.click(screen.getByText('ACTIONS.CREATE'));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent("requires auth_method 'opaque'");
  });

  // Prefill from a node field
  //
  // "Create new" from a node's integration picker passes the field's type,
  // provider and first accepted auth method. The provider is shown read-only and
  // submitted as-is, because the deploy refuses an integration for any other.

  it('prefills type, provider and auth method and submits them', async () => {
    const user = userEvent.setup();
    mockMutate.mockImplementation(() => {});
    render(
      <CreateIntegrationDialog
        isOpen
        onClose={vi.fn()}
        onCreated={vi.fn()}
        defaultType="pipeline_node"
        defaultProvider="europeana"
        defaultAuthMethod="api_key"
      />,
      { wrapper: createWrapper() }
    );

    const providerInput = screen.getByDisplayValue('europeana');
    expect(providerInput).toHaveAttribute('readonly');
    expect(screen.getByText('FORM.PROVIDER_LOCKED_HINT')).toBeInTheDocument();
    // api_key is preselected, so its credential input is already on screen.
    expect(screen.getByPlaceholderText('FORM.API_KEY_PLACEHOLDER')).toBeInTheDocument();

    // Short values: every typed character is a render, and this suite runs close
    // to the per-test budget on a loaded machine.
    await user.type(screen.getByPlaceholderText('FORM.NAME_PLACEHOLDER'), 'eu');
    await user.type(screen.getByPlaceholderText('FORM.API_KEY_PLACEHOLDER'), 'k1');
    await user.click(screen.getByText('ACTIONS.CREATE'));

    expect(mockMutate).toHaveBeenCalledTimes(1);
    const submitted = mockMutate.mock.calls[0]![0];
    expect(submitted).toMatchObject({
      displayName: 'eu',
      type: 'pipeline_node',
      provider: 'europeana',
      authMethod: 'api_key',
      credentials: { apiKey: 'k1' },
    });
    // The key is the server's to derive; the client never invents one.
    expect(submitted).not.toHaveProperty('name');
  });

  it('ignores a suggested auth method the type does not offer', async () => {
    const user = userEvent.setup();
    render(
      <CreateIntegrationDialog
        isOpen
        onClose={vi.fn()}
        defaultType="pipeline_node"
        defaultAuthMethod="opaque"
      />,
      { wrapper: createWrapper() }
    );

    await user.click(screen.getByText('ACTIONS.CREATE'));
    expect(screen.getByText('VALIDATION.AUTH_METHOD_REQUIRED')).toBeInTheDocument();
  });

  it('asks a Box integration only for the client id, secret and webhook keys', () => {
    render(
      <CreateIntegrationDialog
        isOpen
        onClose={vi.fn()}
        defaultType="storage_connector"
        defaultProvider="box"
        defaultAuthMethod="oauth2_authorization_code"
      />,
      { wrapper: createWrapper() }
    );

    expect(screen.getByText('FORM.CLIENT_ID')).toBeInTheDocument();
    expect(screen.getByText('FORM.CLIENT_SECRET')).toBeInTheDocument();
    expect(screen.getByText('FORM.WEBHOOK_KEY_PRIMARY')).toBeInTheDocument();
    expect(screen.getByText('FORM.WEBHOOK_KEY_SECONDARY')).toBeInTheDocument();
    expect(screen.getByDisplayValue(/\/integrations\/oauth\/callback$/)).toBeInTheDocument();
    // Box's addresses and scopes are fixed by the service, not typed.
    expect(screen.queryByText('FORM.TOKEN_URL')).not.toBeInTheDocument();
    expect(screen.queryByText('FORM.AUTHORIZATION_URL')).not.toBeInTheDocument();
    expect(screen.queryByText('FORM.SCOPES')).not.toBeInTheDocument();
  });

  it('links to the provider key page in a new tab with a safe rel', async () => {
    render(
      <CreateIntegrationDialog
        isOpen
        onClose={vi.fn()}
        defaultType="pipeline_node"
        helpUrl="https://pro.europeana.eu/pages/get-api"
      />,
      { wrapper: createWrapper() }
    );

    const link = screen.getByRole('link', { name: 'HELP_LINK.ARIA_LABEL' });
    expect(link).toHaveAttribute('href', 'https://pro.europeana.eu/pages/get-api');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link).toHaveTextContent('HELP_LINK.LABEL');
  });

  it('renders no link for a non-https help URL', async () => {
    render(
      <CreateIntegrationDialog
        isOpen
        onClose={vi.fn()}
        defaultType="pipeline_node"
        helpUrl="javascript:alert(1)"
      />,
      { wrapper: createWrapper() }
    );

    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });
});

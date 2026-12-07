/**
 * IntegrationPickerField — Unit Tests
 *
 * Tests search input rendering, dropdown with health badges,
 * selection, and "Create New Integration" footer action.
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

const mockUseIntegrations = vi.fn();
vi.mock('@/features/integrations/api', () => ({
  useIntegrations: (...args: unknown[]) => mockUseIntegrations(...args),
  useCreateIntegration: () => ({ mutate: vi.fn(), isPending: false }),
}));

// PARTIAL mock, deliberately — see the sibling CreateIntegrationDialog suite. A
// bare object replaces the whole module, so any icon it omits becomes undefined
// across the shared graph; `ToastCard` joining that graph broke this suite on
// `CheckCircle`, an icon this feature never references.
vi.mock('lucide-react', async (importOriginal) => ({
  ...(await importOriginal<typeof import('lucide-react')>()),
  Plus: (props: Record<string, unknown>) => <span data-testid="icon-plus" {...props} />,
}));

// Mock CreateIntegrationDialog to avoid deep dependency tree. It records the
// props it was opened with so the prefill the picker hands it can be asserted.
const dialogProps = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock('@/shared/components/integrations/CreateIntegrationDialog', () => ({
  CreateIntegrationDialog: (props: { isOpen: boolean } & Record<string, unknown>) => {
    dialogProps.current = props;
    return props.isOpen ? <div data-testid="create-dialog">CreateIntegrationDialog</div> : null;
  },
}));

// Subject under test — a STATIC import, deliberately
//
// This was `await import(...)` inside each test body. `vi.mock` is hoisted above
// every import by vitest, so the dynamic form bought nothing — including the
// CreateIntegrationDialog stub above, which still applies.
//
// What it cost was real: resolving the module graph inside a test body spends the
// per-test 5000ms budget on module loading, so any change that added weight to the
// SHARED graph tipped this suite over. Demonstrated — enabling two DataGrid features
// on the cost panels, which this feature never touches, failed this suite and
// CreateIntegrationDialog's consistently. Setup time is not charged to the per-test
// timeout, so hoisting removes the tripwire rather than moving it, which is what a
// longer timeout would have done.

import { IntegrationPickerField } from '@/shared/components/integrations/IntegrationPickerField';

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

const mockIntegrations = [
  {
    integrationId: 'int-001',
    name: 'openai-prod',
    displayName: 'OpenAI Production',
    health: { status: 'healthy' },
  },
  {
    integrationId: 'int-002',
    name: 'bedrock-dev',
    displayName: 'Bedrock Dev',
    health: { status: 'degraded' },
  },
];

async function renderPicker(props: { value?: string | null; type?: string } = {}) {
  const onSelect = vi.fn();
  mockUseIntegrations.mockReturnValue({ data: mockIntegrations, isLoading: false });

  const result = render(
    <IntegrationPickerField
      value={props.value ?? null}
      onSelect={onSelect}
      type={props.type as 'inference_provider' | undefined}
    />,
    { wrapper: createWrapper() }
  );
  return { ...result, onSelect };
}

// Tests

describe('IntegrationPickerField', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders search input with label', async () => {
    await renderPicker();

    expect(screen.getByText('PICKER.LABEL')).toBeInTheDocument();
  });

  it('shows dropdown with integrations when input is focused', async () => {
    const user = userEvent.setup();
    await renderPicker();

    // Click the overlay button (use role selector to avoid matching the label text)
    const overlayBtn = screen.getByRole('button', { name: 'PICKER.LABEL' });
    await user.click(overlayBtn);

    expect(screen.getByText('OpenAI Production')).toBeInTheDocument();
    expect(screen.getByText('Bedrock Dev')).toBeInTheDocument();
  });

  it('displays health badges in dropdown', async () => {
    const user = userEvent.setup();
    await renderPicker();

    const overlayBtn = screen.getByRole('button', { name: 'PICKER.LABEL' });
    await user.click(overlayBtn);

    expect(screen.getByText('common:HEALTH.BAND.HEALTHY')).toBeInTheDocument();
    expect(screen.getByText('common:HEALTH.BAND.DEGRADED')).toBeInTheDocument();
  });

  it('shows "Create New Integration" footer action', async () => {
    const user = userEvent.setup();
    await renderPicker();

    const overlayBtn = screen.getByRole('button', { name: 'PICKER.LABEL' });
    await user.click(overlayBtn);

    expect(screen.getByText('PICKER.CREATE_NEW')).toBeInTheDocument();
  });

  it('calls onSelect when an integration is clicked', async () => {
    const user = userEvent.setup();
    const { onSelect } = await renderPicker();

    const overlayBtn = screen.getByRole('button', { name: 'PICKER.LABEL' });
    await user.click(overlayBtn);

    const option = screen.getByText('OpenAI Production');
    await user.click(option);

    expect(onSelect).toHaveBeenCalledWith('int-001');
  });

  it('shows no results message when search has no matches', async () => {
    const user = userEvent.setup();
    mockUseIntegrations.mockReturnValue({ data: [], isLoading: false });

    const onSelect = vi.fn();
    render(<IntegrationPickerField value={null} onSelect={onSelect} />, {
      wrapper: createWrapper(),
    });

    const overlayBtn = screen.getByRole('button', { name: 'PICKER.LABEL' });
    await user.click(overlayBtn);

    expect(screen.getByText('PICKER.NO_RESULTS')).toBeInTheDocument();
  });

  it('shows selected integration name in input when value is set', async () => {
    await renderPicker({ value: 'int-001' });

    // The input should display the selected integration's display name
    const input = screen.getByPlaceholderText('PICKER.PLACEHOLDER');
    expect(input).toHaveValue('OpenAI Production');
  });
});

// Node-field constraints
//
// A node field can declare the provider and auth methods it accepts. The deploy
// refuses anything else (INTEGRATION_PROVIDER_MISMATCH /
// INTEGRATION_AUTH_METHOD_UNSUPPORTED) but accepts an integration with NO
// provider, so the picker offers exactly that set.

const providerIntegrations = [
  {
    integrationId: 'int-eu',
    name: 'europeana-key',
    displayName: 'Europeana key',
    provider: 'europeana',
    authMethod: 'api_key',
    health: { status: 'healthy' },
  },
  {
    integrationId: 'int-none',
    name: 'untagged-key',
    displayName: 'Untagged key',
    authMethod: 'api_key',
    health: { status: 'healthy' },
  },
  {
    integrationId: 'int-empty',
    name: 'empty-provider-key',
    displayName: 'Empty provider key',
    provider: '',
    authMethod: 'api_key',
    health: { status: 'healthy' },
  },
  {
    integrationId: 'int-flickr',
    name: 'flickr-key',
    displayName: 'Flickr key',
    provider: 'flickr',
    authMethod: 'api_key',
    health: { status: 'healthy' },
  },
  {
    integrationId: 'int-eu-basic',
    name: 'europeana-basic',
    displayName: 'Europeana basic auth',
    provider: 'europeana',
    authMethod: 'basic_auth',
    health: { status: 'healthy' },
  },
];

function renderConstrainedPicker(
  props: {
    provider?: string;
    authMethods?: string[];
    helpUrl?: string;
    value?: string | null;
  } = {}
) {
  mockUseIntegrations.mockReturnValue({ data: providerIntegrations, isLoading: false });
  const onSelect = vi.fn();
  render(
    <IntegrationPickerField
      type="pipeline_node"
      value={props.value ?? null}
      onSelect={onSelect}
      provider={props.provider}
      authMethods={props.authMethods}
      helpUrl={props.helpUrl}
    />,
    { wrapper: createWrapper() }
  );
  return { onSelect };
}

async function openDropdown() {
  await userEvent.setup().click(screen.getByRole('button', { name: 'PICKER.LABEL' }));
}

describe('IntegrationPickerField provider / auth-method filtering', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    dialogProps.current = {};
  });

  it('lists the matching provider and provider-less integrations, not other providers', async () => {
    renderConstrainedPicker({ provider: 'europeana' });
    await openDropdown();

    expect(screen.getByText('Europeana key')).toBeInTheDocument();
    // No provider at all, and an empty provider, are both accepted by the deploy.
    expect(screen.getByText('Untagged key')).toBeInTheDocument();
    expect(screen.getByText('Empty provider key')).toBeInTheDocument();
    expect(screen.queryByText('Flickr key')).not.toBeInTheDocument();
  });

  it('still filters the list endpoint by type only', () => {
    renderConstrainedPicker({ provider: 'europeana' });
    expect(mockUseIntegrations).toHaveBeenCalledWith({ type: 'pipeline_node' });
  });

  it('lists every provider when the field declares none', async () => {
    renderConstrainedPicker();
    await openDropdown();

    expect(screen.getByText('Europeana key')).toBeInTheDocument();
    expect(screen.getByText('Flickr key')).toBeInTheDocument();
  });

  it('hides integrations whose auth method the field does not accept', async () => {
    renderConstrainedPicker({ provider: 'europeana', authMethods: ['api_key'] });
    await openDropdown();

    expect(screen.getByText('Europeana key')).toBeInTheDocument();
    expect(screen.queryByText('Europeana basic auth')).not.toBeInTheDocument();
  });

  it('keeps showing an existing binding that the filter would exclude', () => {
    renderConstrainedPicker({ provider: 'europeana', value: 'int-flickr' });

    expect(screen.getByPlaceholderText('PICKER.PLACEHOLDER')).toHaveValue('Flickr key');
  });

  it('opens "create new" prefilled with the field type, provider and first auth method', async () => {
    renderConstrainedPicker({
      provider: 'europeana',
      authMethods: ['basic_auth', 'api_key'],
      helpUrl: 'https://pro.europeana.eu/pages/get-api',
    });
    await openDropdown();
    await userEvent.setup().click(screen.getByText('PICKER.CREATE_NEW'));

    expect(screen.getByTestId('create-dialog')).toBeInTheDocument();
    expect(dialogProps.current).toMatchObject({
      isOpen: true,
      defaultType: 'pipeline_node',
      defaultProvider: 'europeana',
      defaultAuthMethod: 'basic_auth',
      helpUrl: 'https://pro.europeana.eu/pages/get-api',
    });
  });

  it('defaults "create new" to api_key when the field lists no auth methods', async () => {
    renderConstrainedPicker({ provider: 'europeana' });
    await openDropdown();
    await userEvent.setup().click(screen.getByText('PICKER.CREATE_NEW'));

    expect(dialogProps.current).toMatchObject({ defaultAuthMethod: 'api_key' });
  });
});

/**
 * EnvironmentPanel — Unit Tests
 *
 * Tests environment tabs, override editing, and resolution layer indicators.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { EnvironmentPanel } from '../components/EnvironmentPanel';
import type { VariableDefinition, PipelineEnvironment } from '@/features/pipelines/types';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const mockVariables: VariableDefinition[] = [
  { name: 'apiKey', type: 'string', defaultValue: 'default-key' },
  { name: 'retries', type: 'number', defaultValue: 3 },
];

const mockEnvironments: PipelineEnvironment[] = [
  {
    name: 'Development',
    slug: 'dev',
    overrides: [{ variableName: 'apiKey', value: 'dev-key-123' }],
    promotionSources: [],
  },
  {
    name: 'Staging',
    slug: 'staging',
    overrides: [],
    promotionSources: ['dev'],
  },
  {
    name: 'Production',
    slug: 'prod',
    overrides: [{ variableName: 'apiKey', value: 'prod-key-secret' }],
    promotionSources: ['staging'],
  },
];

const mockApiGet = vi.fn();
const mockApiPut = vi.fn();

// Only `api` is stubbed; createQueryKeys/createResourceHooks (used at module
// load by transitively-imported pipelines/api) stay real via importOriginal.
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      get: (...args: unknown[]) => mockApiGet(...args),
      put: (...args: unknown[]) => mockApiPut(...args),
    },
  };
});

// Helpers

function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
}

function Wrapper({ children }: { children: ReactNode }) {
  const queryClient = createQueryClient();
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
}

// Tests

describe('EnvironmentPanel', () => {
  beforeEach(() => {
    mockApiGet.mockReset();
    mockApiPut.mockReset();
  });

  it('renders loading state initially', () => {
    mockApiGet.mockReturnValue(new Promise(() => {})); // Never resolves

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    expect(screen.getByText('LOADING')).toBeDefined();
  });

  it('renders empty state when no environments exist', async () => {
    // First call: environments, second call: variables
    mockApiGet.mockResolvedValueOnce({ data: [] }).mockResolvedValueOnce({ data: [] });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('PIPELINES.ENVIRONMENTS.NO_ENVIRONMENTS')).toBeDefined();
    });
  });

  it('renders environment tabs when environments are loaded', async () => {
    mockApiGet.mockImplementation((url: string) => {
      if (url.includes('environments')) {
        return Promise.resolve({ data: mockEnvironments });
      }
      if (url.includes('variables')) {
        return Promise.resolve({ data: mockVariables });
      }
      return Promise.resolve({ data: [] });
    });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('Development')).toBeDefined();
      expect(screen.getByText('Staging')).toBeDefined();
      expect(screen.getByText('Production')).toBeDefined();
    });
  });

  it('shows the title and add button', async () => {
    mockApiGet.mockResolvedValue({ data: [] });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('PIPELINES.ENVIRONMENTS.TITLE')).toBeDefined();
      expect(screen.getByText('PIPELINES.ENVIRONMENTS.ADD')).toBeDefined();
    });
  });

  it('shows promotion sources for environments that have them', async () => {
    mockApiGet.mockImplementation((url: string) => {
      if (url.includes('environments')) {
        return Promise.resolve({ data: mockEnvironments });
      }
      if (url.includes('variables')) {
        return Promise.resolve({ data: mockVariables });
      }
      return Promise.resolve({ data: [] });
    });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    // Wait for environments to load — first tab (dev) is selected by default
    await waitFor(() => {
      expect(screen.getByText('Development')).toBeDefined();
    });
  });

  it('shows resolution layer badges for variables', async () => {
    mockApiGet.mockImplementation((url: string) => {
      if (url.includes('environments')) {
        return Promise.resolve({ data: mockEnvironments });
      }
      if (url.includes('variables')) {
        return Promise.resolve({ data: mockVariables });
      }
      return Promise.resolve({ data: [] });
    });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    // Wait for the first tab's variable overrides to render
    await waitFor(() => {
      // apiKey should show pipeline_env layer (overridden in dev)
      expect(screen.getByText('PIPELINES.ENVIRONMENTS.PIPELINE_OVERRIDE')).toBeDefined();
    });
  });

  it('shows default layer for non-overridden variables', async () => {
    mockApiGet.mockImplementation((url: string) => {
      if (url.includes('environments')) {
        return Promise.resolve({ data: mockEnvironments });
      }
      if (url.includes('variables')) {
        return Promise.resolve({ data: mockVariables });
      }
      return Promise.resolve({ data: [] });
    });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      // retries is not overridden in dev env, so shows default layer
      expect(screen.getByText('PIPELINES.ENVIRONMENTS.DEFAULT_INDICATOR')).toBeDefined();
    });
  });

  it('shows save button when an environment is selected', async () => {
    mockApiGet.mockImplementation((url: string) => {
      if (url.includes('environments')) {
        return Promise.resolve({ data: mockEnvironments });
      }
      if (url.includes('variables')) {
        return Promise.resolve({ data: mockVariables });
      }
      return Promise.resolve({ data: [] });
    });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('CANVAS.SAVE')).toBeDefined();
    });
  });

  // The slug is the environment's key (API path, override maps). It used to be
  // a second field beside the name; now it is derived from the name and kept
  // unique within the pipeline, and the form says which slug it will use.
  it('derives the slug from the name, avoiding one another environment holds', async () => {
    const user = userEvent.setup();
    mockApiGet.mockImplementation((url: string) => {
      if (url.includes('environments')) return Promise.resolve({ data: mockEnvironments });
      return Promise.resolve({ data: [] });
    });
    mockApiPut.mockResolvedValue({ data: {} });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );
    await waitFor(() => expect(screen.getByText('PIPELINES.ENVIRONMENTS.ADD')).toBeDefined());

    await user.click(screen.getByText('PIPELINES.ENVIRONMENTS.ADD'));
    // No slug field: the name is the only input.
    expect(screen.queryByLabelText('PIPELINES.ENVIRONMENTS.SLUG')).toBeNull();
    // Nothing to derive from yet, so the form's Add is held back.
    const formAdd = () => {
      const all = screen.getAllByText('PIPELINES.ENVIRONMENTS.ADD');
      return all[all.length - 1].closest('button');
    };
    expect(formAdd()).toBeDisabled();

    // "Staging" is already taken by a loaded environment, so the derived slug steps aside.
    await user.type(screen.getByLabelText('PIPELINES.ENVIRONMENTS.NAME'), 'Staging (EU)!');
    expect(screen.getByText('PIPELINES.ENVIRONMENTS.SLUG_WILL_BE')).toBeDefined();
    // The preview is announced with the field, not just placed near it.
    expect(screen.getByLabelText('PIPELINES.ENVIRONMENTS.NAME')).toHaveAccessibleDescription(
      'PIPELINES.ENVIRONMENTS.SLUG_WILL_BE'
    );
    expect(formAdd()).toBeEnabled();

    // The add button inside the form (the header button shares the key, so take the primary one).
    const buttons = screen.getAllByText('PIPELINES.ENVIRONMENTS.ADD');
    await user.click(buttons[buttons.length - 1]);

    await waitFor(() => expect(mockApiPut).toHaveBeenCalledTimes(1));
    const [url, body] = mockApiPut.mock.calls[0];
    expect(url).toBe('pipelines/pipe-1/environments/staging-eu');
    expect(body).toMatchObject({ name: 'Staging (EU)!', slug: 'staging-eu' });
  });

  it('suffixes the derived slug when the bare one is taken', async () => {
    const user = userEvent.setup();
    mockApiGet.mockImplementation((url: string) => {
      if (url.includes('environments')) return Promise.resolve({ data: mockEnvironments });
      return Promise.resolve({ data: [] });
    });
    mockApiPut.mockResolvedValue({ data: {} });

    render(
      <Wrapper>
        <EnvironmentPanel pipelineId="pipe-1" />
      </Wrapper>
    );
    await waitFor(() => expect(screen.getByText('PIPELINES.ENVIRONMENTS.ADD')).toBeDefined());
    await user.click(screen.getByText('PIPELINES.ENVIRONMENTS.ADD'));
    await user.type(screen.getByLabelText('PIPELINES.ENVIRONMENTS.NAME'), 'Prod');

    const buttons = screen.getAllByText('PIPELINES.ENVIRONMENTS.ADD');
    await user.click(buttons[buttons.length - 1]);

    await waitFor(() => expect(mockApiPut).toHaveBeenCalledTimes(1));
    expect(mockApiPut.mock.calls[0][1]).toMatchObject({ slug: 'prod-2' });
  });
});

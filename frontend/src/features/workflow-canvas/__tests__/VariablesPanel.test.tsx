/**
 * VariablesPanel — Unit Tests
 *
 * Tests CRUD operations, type selection, and validation.
 */

import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { VariablesPanel } from '../components/VariablesPanel';
import type { VariableDefinition } from '@/features/pipelines/types';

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
  { name: 'apiKey', type: 'string', defaultValue: 'test-key' },
  { name: 'retries', type: 'number', defaultValue: 3 },
  { name: 'debug', type: 'boolean', defaultValue: false },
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

describe('VariablesPanel', () => {
  beforeEach(() => {
    mockApiGet.mockReset();
    mockApiPut.mockReset();
  });

  it('renders loading state initially', () => {
    mockApiGet.mockReturnValue(new Promise(() => {})); // Never resolves

    render(
      <Wrapper>
        <VariablesPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    expect(screen.getByText('LOADING')).toBeDefined();
  });

  it('renders empty state when no variables exist', async () => {
    mockApiGet.mockResolvedValue({ data: [] });

    render(
      <Wrapper>
        <VariablesPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('PIPELINES.VARIABLES.EMPTY')).toBeDefined();
    });
  });

  it('renders variable list when data is loaded', async () => {
    mockApiGet.mockResolvedValue({ data: mockVariables });

    render(
      <Wrapper>
        <VariablesPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('{{vars.apiKey}}')).toBeDefined();
      expect(screen.getByText('{{vars.retries}}')).toBeDefined();
      expect(screen.getByText('{{vars.debug}}')).toBeDefined();
    });
  });

  it('shows type badges for each variable', async () => {
    mockApiGet.mockResolvedValue({ data: mockVariables });

    render(
      <Wrapper>
        <VariablesPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('string')).toBeDefined();
      expect(screen.getByText('number')).toBeDefined();
      expect(screen.getByText('boolean')).toBeDefined();
    });
  });

  it('shows the header with title and add button', async () => {
    mockApiGet.mockResolvedValue({ data: [] });

    render(
      <Wrapper>
        <VariablesPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('PIPELINES.VARIABLES.TITLE')).toBeDefined();
      expect(screen.getByText('PIPELINES.VARIABLES.ADD')).toBeDefined();
    });
  });

  it('adds a new empty variable when add button is clicked', async () => {
    mockApiGet.mockResolvedValue({ data: [] });

    render(
      <Wrapper>
        <VariablesPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('PIPELINES.VARIABLES.ADD')).toBeDefined();
    });

    const addButton = screen.getByText('PIPELINES.VARIABLES.ADD');
    fireEvent.click(addButton);

    // Should now show the editing form with name input
    await waitFor(() => {
      expect(screen.getByLabelText('PIPELINES.VARIABLES.NAME')).toBeDefined();
    });
  });

  it('shows edit and delete buttons for each variable', async () => {
    mockApiGet.mockResolvedValue({ data: [mockVariables[0]] });

    render(
      <Wrapper>
        <VariablesPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByLabelText('PIPELINES.VARIABLES.EDIT')).toBeDefined();
      expect(screen.getByLabelText('PIPELINES.VARIABLES.DELETE')).toBeDefined();
    });
  });

  it('shows save button when variables exist', async () => {
    mockApiGet.mockResolvedValue({ data: mockVariables });

    render(
      <Wrapper>
        <VariablesPanel pipelineId="pipe-1" />
      </Wrapper>
    );

    await waitFor(() => {
      expect(screen.getByText('CANVAS.SAVE')).toBeDefined();
    });
  });
});

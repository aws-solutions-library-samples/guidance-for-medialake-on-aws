/**
 * VariablesPanel Tests
 *
 * Regression guards for variable-row identity and intentionally empty drafts:
 * - editable rows use a stable internal key, so changing a variable name does
 *   not remount its form and removing an earlier row cannot transfer child state;
 * - `null` means "no local draft" while `[]` means "delete all variables", so
 *   deleting the final server-backed row stays empty and can be persisted.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), error: vi.fn(), warn: vi.fn(), debug: vi.fn() },
}));

const apiGet = vi.fn();
const apiPut = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => apiGet(...args),
      put: (...args: unknown[]) => apiPut(...args),
    },
  };
});

import { VariablesPanel } from '../VariablesPanel';

function renderPanel() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <VariablesPanel pipelineId="pipe-1" />
    </QueryClientProvider>
  );
}

/** The variable NAME input within the currently-open editing row. */
function nameInput(): HTMLInputElement {
  const inputs = screen.getAllByLabelText('PIPELINES.VARIABLES.NAME') as HTMLInputElement[];
  return inputs[inputs.length - 1];
}

describe('VariablesPanel', () => {
  beforeEach(() => {
    apiGet.mockReset();
    apiPut.mockReset();
    apiGet.mockResolvedValue({ data: [] });
  });

  it('does not remount the row (lose focus) while typing the variable name', async () => {
    renderPanel();

    // Add a new variable — this opens its editing form.
    fireEvent.click(await screen.findByText('PIPELINES.VARIABLES.ADD'));

    const first = nameInput();
    first.focus();
    expect(document.activeElement).toBe(first);

    // Type into the name. Before the fix this changed the row key and remounted
    // the row, so the focused element was replaced.
    act(() => {
      fireEvent.change(first, { target: { value: 'my_var' } });
    });

    // The SAME input element must still be mounted and focused — no remount.
    const after = nameInput();
    expect(after).toBe(first);
    expect(document.activeElement).toBe(first);
    expect(after.value).toBe('my_var');
  });

  it('keeps the {{vars.*}} reference in sync with the edited name', async () => {
    renderPanel();
    fireEvent.click(await screen.findByText('PIPELINES.VARIABLES.ADD'));

    act(() => {
      fireEvent.change(nameInput(), { target: { value: 'region' } });
    });

    expect(screen.getByText('{{vars.region}}')).toBeInTheDocument();
  });

  it('can delete and persist the final server-backed variable', async () => {
    apiGet.mockResolvedValue({
      data: [{ name: 'only_variable', type: 'string', defaultValue: 'value' }],
    });
    apiPut.mockResolvedValue({ data: [] });
    renderPanel();

    expect(await screen.findByText('{{vars.only_variable}}')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('PIPELINES.VARIABLES.DELETE'));

    // An intentional empty local draft must not fall back to the server array.
    expect(screen.queryByText('{{vars.only_variable}}')).not.toBeInTheDocument();
    expect(screen.getByText('PIPELINES.VARIABLES.EMPTY')).toBeInTheDocument();

    fireEvent.click(screen.getByText('CANVAS.SAVE'));
    await vi.waitFor(() => expect(apiPut).toHaveBeenCalledTimes(1));
    expect(apiPut.mock.calls[0][1]).toEqual([]);
  });
});

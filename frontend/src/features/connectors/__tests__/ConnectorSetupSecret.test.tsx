/**
 * "Make a new key" in the setup panel, through the real hook, the app's real query client
 * and the real logger, against mocked answers that follow the route's contract
 * (`POST connectors/{id}/setup/secret`, body `{name}`, answer `{name, value,
 * previousValidUntil}` in the `data` envelope; 409 `SETUP_SECRET_BUSY` when a key was made
 * less than a minute ago).
 *
 * The key is a secret shown once. Each test that gets one puts a marker key through and
 * then searches every place it must not reach: the query and mutation caches, both
 * storages, cookies, the URL, every logger call and console call, any fetch body (the
 * logger's remote reporting), and the page's text while masked.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import type { Connector, ConnectorSetupView } from '../types';

const mocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  canUpdate: true,
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => mocks.get(...args),
      post: (...args: unknown[]) => mocks.post(...args),
    },
  };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values ? `${key}|${Object.values(values).join('/')}` : key,
  }),
}));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) =>
    mocks.canUpdate ? <>{children}</> : null,
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: mocks.toastSuccess, error: mocks.toastError } };
});

import { ApiError } from '@/shared/api';
import { createQueryClient } from '@/lib/queryClient';
import { logger } from '@/utils/logger';
import { ConnectorSetupPanel } from '../components/ConnectorSetupPanel';

/** A marker key, built at run time so nothing secret-looking sits in the source. */
const MARKER = `MARKER${'k'.repeat(58)}`;
const VALID_UNTIL = '2026-12-20T06:12:00Z';

const connector = (status = 'awaiting_setup', id = 'c-1') =>
  ({ connectorId: id, status, connectorType: 'some-type' }) as Connector;

const fileView = (over: Partial<ConnectorSetupView> = {}): ConnectorSetupView => ({
  provider: 'p',
  kind: 'file',
  template: { download: true },
  values: [],
  secrets: ['eventKey'],
  outputs: [{ name: 'clientId', set: false }],
  ...over,
});

function apiError(status: number, code: string, message = 'refused') {
  return new ApiError({
    status,
    error: { code, message, correlationId: 'c', timestamp: '2026-12-19T00:00:00Z' },
  });
}

const made = (over: Record<string, unknown> = {}) => ({
  data: { name: 'eventKey', value: MARKER, previousValidUntil: VALID_UNTIL, ...over },
});

// Everything that could carry the key out of the component.
const logCalls: unknown[][] = [];
const consoleCalls: unknown[][] = [];
const setItemCalls: unknown[][] = [];
let fetchSpy: ReturnType<typeof vi.fn>;
const writeText = vi.fn().mockResolvedValue(undefined);
let client: QueryClient;

function renderPanel(view: ConnectorSetupView, status = 'awaiting_setup', id = 'c-1') {
  mocks.get.mockResolvedValue({ data: view });
  const ui = (c: Connector | null) => (
    <QueryClientProvider client={client}>
      {c && <ConnectorSetupPanel connector={c} />}
    </QueryClientProvider>
  );
  const result = render(ui(connector(status, id)));
  return {
    ...result,
    show: (c: Connector | null) => result.rerender(ui(c)),
  };
}

async function makeKey(name = 'eventKey') {
  fireEvent.click(await screen.findByTestId(`setup-secret-make-${name}`));
}

/** The key's input (the field's test id is on the input itself). */
function keyInput(name = 'eventKey'): HTMLInputElement {
  const input = screen.getByTestId(`setup-secret-value-${name}`);
  if (!(input instanceof HTMLInputElement)) throw new Error('no key input');
  return input;
}

function text(value: unknown): string {
  try {
    return JSON.stringify(value, (_k, v: unknown) => (typeof v === 'function' ? '[fn]' : v)) ?? '';
  } catch {
    return String(value);
  }
}

/** Asserts the marker reached none of the places it must not. */
function expectMarkerNowhereKept() {
  const caches = [
    ...client
      .getQueryCache()
      .getAll()
      .map((q) => q.state),
    ...client
      .getMutationCache()
      .getAll()
      .map((m) => m.state),
  ];
  expect(text(caches)).not.toContain(MARKER);
  for (const storage of [window.localStorage, window.sessionStorage]) {
    for (let i = 0; i < storage.length; i += 1) {
      const k = storage.key(i) ?? '';
      expect(k + (storage.getItem(k) ?? '')).not.toContain(MARKER);
    }
  }
  expect(text(setItemCalls)).not.toContain(MARKER);
  expect(document.cookie).not.toContain(MARKER);
  expect(window.location.href).not.toContain(MARKER);
  expect(text(logCalls)).not.toContain(MARKER);
  expect(text(consoleCalls)).not.toContain(MARKER);
  expect(text(logger.getBuffer())).not.toContain(MARKER);
  expect(text(fetchSpy.mock.calls)).not.toContain(MARKER);
}

beforeEach(() => {
  client = createQueryClient();
  mocks.get.mockReset();
  mocks.post.mockReset();
  mocks.canUpdate = true;
  mocks.toastSuccess.mockClear();
  mocks.toastError.mockClear();
  writeText.mockClear();
  logCalls.length = 0;
  consoleCalls.length = 0;
  setItemCalls.length = 0;
  logger.clearBuffer();
  window.localStorage.clear();
  window.sessionStorage.clear();
  for (const level of ['debug', 'info', 'warn', 'error'] as const) {
    const original = logger[level].bind(logger);
    vi.spyOn(logger, level).mockImplementation((...args) => {
      logCalls.push([level, ...args]);
      original(...args);
    });
  }
  for (const level of ['log', 'debug', 'info', 'warn', 'error'] as const) {
    vi.spyOn(console, level).mockImplementation((...args: unknown[]) => {
      consoleCalls.push([level, ...args]);
    });
  }
  vi.spyOn(Storage.prototype, 'setItem').mockImplementation(function (
    this: Storage,
    ...args: unknown[]
  ) {
    setItemCalls.push(args);
  });
  fetchSpy = vi.fn().mockResolvedValue(new Response('{}'));
  vi.stubGlobal('fetch', fetchSpy);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
});

afterEach(() => {
  cleanup();
  client.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('the search for the marker', () => {
  // Each sink, fed the marker on purpose, must make the search fail: the search is real.
  it.each([
    ['a logger call', () => logger.info('x', { v: MARKER })],
    ['a console call', () => console.log(MARKER)],
    ['localStorage', () => window.localStorage.setItem('k', MARKER)],
    ['sessionStorage', () => window.sessionStorage.setItem('k', MARKER)],
    ['a fetch body', () => void fetch('/r', { method: 'POST', body: MARKER })],
    ['the query cache', () => client.setQueryData(['k'], { value: MARKER })],
    [
      'the mutation cache',
      () =>
        client
          .getMutationCache()
          .build(client, { mutationFn: async () => MARKER })
          .execute(undefined),
    ],
  ])('finds the marker in %s', async (_label, leak) => {
    await leak();
    expect(() => expectMarkerNowhereKept()).toThrow();
  });
});

describe('the request', () => {
  it('asks for a new key by name, once, and asks the browser not to store the answer', async () => {
    mocks.post.mockResolvedValue(made());
    renderPanel(fileView());
    await makeKey();

    await screen.findByTestId('setup-secret-made-eventKey');
    expect(mocks.post).toHaveBeenCalledTimes(1);
    expect(mocks.post).toHaveBeenCalledWith(
      'connectors/c-1/setup/secret',
      { name: 'eventKey' },
      expect.objectContaining({ cache: 'no-store', suppressGlobalError: true })
    );
    expectMarkerNowhereKept();
  });

  it('gives each declared secret its own button, named after it', async () => {
    mocks.post.mockResolvedValue(made({ name: 'otherKey' }));
    renderPanel(fileView({ secrets: ['eventKey', 'otherKey'] }));
    await makeKey('otherKey');

    await screen.findByTestId('setup-secret-made-otherKey');
    expect(mocks.post).toHaveBeenCalledWith(
      'connectors/c-1/setup/secret',
      { name: 'otherKey' },
      expect.any(Object)
    );
    expect(screen.queryByTestId('setup-secret-made-eventKey')).toBeNull();
  });
});

describe('the key, shown once', () => {
  it('is masked first, then revealed by a toggle that says its state', async () => {
    mocks.post.mockResolvedValue(made());
    renderPanel(fileView());
    await makeKey();
    await screen.findByTestId('setup-secret-made-eventKey');

    const input = keyInput();
    expect(input).toHaveAttribute('type', 'password');
    expect(input.value).toBe(MARKER);
    // Masked: the key is in no visible text of the page.
    expect(document.body.textContent).not.toContain(MARKER);
    const toggle = screen.getByTestId('setup-secret-reveal-eventKey');
    expect(toggle).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    expect(keyInput().value).toBe(MARKER);
    expect(keyInput()).toHaveAttribute('type', 'text');
    expect(screen.getByRole('textbox', { name: /FIELD_LABEL/ })).toBe(keyInput());

    fireEvent.click(toggle);
    expect(keyInput()).toHaveAttribute('type', 'password');
    expectMarkerNowhereKept();
  });

  it('has a label, the shown-once and wait-a-minute notes, and takes the focus', async () => {
    mocks.post.mockResolvedValue(made());
    renderPanel(fileView());
    await makeKey();
    await screen.findByTestId('setup-secret-made-eventKey');

    const input = keyInput();
    expect(screen.getByLabelText('CONNECTORS.SETUP.SECRET.FIELD_LABEL|eventKey')).toBe(input);
    await waitFor(() => expect(document.activeElement).toBe(input));
    const notes = screen.getByTestId('setup-secret-made-eventKey');
    expect(notes).toHaveTextContent('CONNECTORS.SETUP.SECRET.SHOWN_ONCE');
    expect(notes).toHaveTextContent('CONNECTORS.SETUP.SECRET.WAIT_MINUTE');
    expect(input.getAttribute('aria-describedby')).toContain('setup-secret-once-eventKey');
  });

  it('copies the key and says so to a screen reader', async () => {
    mocks.post.mockResolvedValue(made());
    renderPanel(fileView());
    await makeKey();
    await screen.findByTestId('setup-secret-made-eventKey');

    const status = screen.getByTestId('setup-secret-copied-eventKey');
    expect(status).toHaveAttribute('role', 'status');
    expect(status).toHaveTextContent('');
    fireEvent.click(screen.getByTestId('setup-secret-copy-eventKey'));

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(MARKER));
    await waitFor(() =>
      expect(status).toHaveTextContent('CONNECTORS.SETUP.SECRET.COPIED_STATUS|eventKey')
    );
    expectMarkerNowhereKept();
  });

  it('a failed copy logs no key', async () => {
    writeText.mockRejectedValueOnce(new Error(`denied ${MARKER}`));
    mocks.post.mockResolvedValue(made());
    renderPanel(fileView());
    await makeKey();
    await screen.findByTestId('setup-secret-made-eventKey');
    fireEvent.click(screen.getByTestId('setup-secret-copy-eventKey'));

    await waitFor(() => expect(logCalls.some(([level]) => level === 'warn')).toBe(true));
    expectMarkerNowhereKept();
  });

  it('is gone after the panel closes and opens again, and nothing kept it', async () => {
    mocks.post.mockResolvedValue(made());
    const panel = renderPanel(fileView());
    await makeKey();
    await screen.findByTestId('setup-secret-made-eventKey');

    panel.show(null);
    expect(screen.queryByTestId('connector-setup-panel')).toBeNull();
    panel.show(connector());

    await screen.findByTestId('setup-secret-make-eventKey');
    expect(screen.queryByTestId('setup-secret-made-eventKey')).toBeNull();
    expect(document.body.innerHTML).not.toContain(MARKER);
    expect(mocks.post).toHaveBeenCalledTimes(1);
    expectMarkerNowhereKept();
  });

  it('is gone when the panel shows another connector', async () => {
    mocks.post.mockResolvedValue(made());
    const panel = renderPanel(fileView());
    await makeKey();
    await screen.findByTestId('setup-secret-made-eventKey');

    panel.show(connector('awaiting_setup', 'c-2'));
    await screen.findByTestId('setup-secret-make-eventKey');
    expect(screen.queryByTestId('setup-secret-made-eventKey')).toBeNull();
    expect(document.body.innerHTML).not.toContain(MARKER);
  });

  it('a second new key replaces the first on screen', async () => {
    const second = `SECOND${'q'.repeat(58)}`;
    mocks.post.mockResolvedValueOnce(made()).mockResolvedValueOnce(made({ value: second }));
    renderPanel(fileView());
    await makeKey();
    await screen.findByTestId('setup-secret-made-eventKey');
    await makeKey();

    await waitFor(() => expect(keyInput().value).toBe(second));
    expect(document.body.innerHTML).not.toContain(MARKER);
  });
});

describe('waiting and active connectors', () => {
  it('on a waiting connector, makes the key at once and says nothing of an old key', async () => {
    mocks.post.mockResolvedValue(made());
    renderPanel(fileView());
    await makeKey();

    await screen.findByTestId('setup-secret-made-eventKey');
    expect(screen.queryByTestId('setup-secret-confirm-eventKey')).toBeNull();
    expect(screen.queryByTestId('setup-secret-valid-until-eventKey')).toBeNull();
  });

  it('on an active connector, asks first and says what happens to the key in use', async () => {
    mocks.post.mockResolvedValue(made());
    renderPanel(fileView(), 'active');
    await makeKey();

    const dialog = await screen.findByTestId('setup-secret-confirm-eventKey');
    expect(mocks.post).not.toHaveBeenCalled();
    expect(dialog).toHaveTextContent('CONNECTORS.SETUP.SECRET.CONFIRM_GRACE');
    expect(dialog).toHaveTextContent('CONNECTORS.SETUP.SECRET.CONFIRM_TWO_KEYS');

    fireEvent.click(screen.getByTestId('setup-secret-confirm-make-eventKey'));
    await screen.findByTestId('setup-secret-made-eventKey');
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it('a cancelled confirm makes no key', async () => {
    renderPanel(fileView(), 'active');
    await makeKey();
    const dialog = await screen.findByTestId('setup-secret-confirm-eventKey');

    fireEvent.click(within(dialog).getByText('common:ACTIONS.CANCEL'));
    await waitFor(() => expect(screen.queryByTestId('setup-secret-confirm-eventKey')).toBeNull());
    expect(mocks.post).not.toHaveBeenCalled();
  });

  it('on an active connector, says until when the key in use keeps working', async () => {
    mocks.post.mockResolvedValue(made());
    renderPanel(fileView(), 'active');
    await makeKey();
    fireEvent.click(await screen.findByTestId('setup-secret-confirm-make-eventKey'));

    const until = await screen.findByTestId('setup-secret-valid-until-eventKey');
    expect(until).toHaveTextContent('CONNECTORS.SETUP.SECRET.OLD_KEY_UNTIL|');
    // A time in the user's format, not the wire's ISO text.
    expect(until.textContent).not.toContain(VALID_UNTIL);
    expect(until.textContent).toMatch(/2026/);
  });

  it('no time is shown when the answer has none', async () => {
    mocks.post.mockResolvedValue(made({ previousValidUntil: undefined }));
    renderPanel(fileView(), 'active');
    await makeKey();
    fireEvent.click(await screen.findByTestId('setup-secret-confirm-make-eventKey'));

    await screen.findByTestId('setup-secret-made-eventKey');
    expect(screen.queryByTestId('setup-secret-valid-until-eventKey')).toBeNull();
  });
});

describe('refusals', () => {
  it('a key made less than a minute ago has its own message, and is not retried', async () => {
    mocks.post.mockRejectedValue(apiError(409, 'SETUP_SECRET_BUSY'));
    renderPanel(fileView());
    await makeKey();

    const alert = await screen.findByTestId('setup-secret-error-eventKey');
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert).toHaveAttribute('data-code', 'SETUP_SECRET_BUSY');
    expect(alert).toHaveTextContent('CONNECTORS.SETUP.ERRORS.SECRET_BUSY');
    expect(mocks.post).toHaveBeenCalledTimes(1);
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it.each([
    [409, 'CONNECTOR_PROVISIONING', 'CONNECTORS.SETUP.ERRORS.PROVISIONING'],
    [409, 'SETUP_NOT_SUPPORTED', 'CONNECTORS.SETUP.ERRORS.NOT_SUPPORTED'],
    [502, 'SETUP_CHECK_WORKER_ERROR', 'CONNECTORS.SETUP.SECRET.WORKER'],
    [502, 'SETUP_CHECK_ANSWER_INVALID', 'CONNECTORS.SETUP.SECRET.WORKER'],
    [404, 'NOT_FOUND', 'CONNECTORS.SETUP.SECRET.FAILED'],
  ])('%s %s uses the panel error display with %s', async (status, code, key) => {
    mocks.post.mockRejectedValue(apiError(status, code));
    renderPanel(fileView());
    await makeKey();

    const alert = await screen.findByTestId('setup-secret-error-eventKey');
    expect(alert).toHaveTextContent(key);
    expect(screen.queryByTestId('setup-secret-made-eventKey')).toBeNull();
  });

  it('a server failure is not retried: a second request would make a second key', async () => {
    mocks.post.mockRejectedValue(apiError(503, 'SERVICE_UNAVAILABLE'));
    renderPanel(fileView());
    await makeKey();

    await screen.findByTestId('setup-secret-error-eventKey');
    // Give a retry the time it would take.
    await act(() => new Promise((resolve) => setTimeout(resolve, 1200)));
    expect(mocks.post).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['another name', { name: 'otherKey', value: MARKER }],
    ['a value that is not text', { name: 'eventKey', value: 42 }],
    ['an empty value', { name: 'eventKey', value: '' }],
    ['a time that is not a time', { name: 'eventKey', value: MARKER, previousValidUntil: 'x' }],
    ['no body', null],
  ])('an answer with %s is refused, and the key in it is not kept', async (_label, body) => {
    mocks.post.mockResolvedValue({ data: body });
    renderPanel(fileView());
    await makeKey();

    const alert = await screen.findByTestId('setup-secret-error-eventKey');
    expect(alert).toHaveTextContent('CONNECTORS.SETUP.SECRET.FAILED');
    expect(screen.queryByTestId('setup-secret-made-eventKey')).toBeNull();
    expect(text(alert.textContent)).not.toContain(MARKER);
    expectMarkerNowhereKept();
  });

  it('a new press clears the last refusal', async () => {
    mocks.post.mockRejectedValueOnce(apiError(409, 'SETUP_SECRET_BUSY'));
    mocks.post.mockReturnValueOnce(new Promise(() => undefined));
    renderPanel(fileView());
    await makeKey();
    await screen.findByTestId('setup-secret-error-eventKey');

    await makeKey();
    expect(screen.queryByTestId('setup-secret-error-eventKey')).toBeNull();
  });
});

describe('who sees the button', () => {
  it('no button without a declared secret', async () => {
    renderPanel(fileView({ secrets: [] }));
    await screen.findByTestId('setup-step-1');
    expect(screen.queryByTestId('setup-secrets')).toBeNull();
    expect(screen.queryByText('CONNECTORS.SETUP.SECRET.MAKE')).toBeNull();
  });

  it('no button for a user who may not update the connector', async () => {
    mocks.canUpdate = false;
    renderPanel(fileView());
    await screen.findByTestId('setup-secrets');
    expect(screen.queryByTestId('setup-secret-make-eventKey')).toBeNull();
    // The secret is still named, so the step reads the same.
    expect(screen.getByTestId('setup-secret-paste-eventKey')).toBeInTheDocument();
  });
});

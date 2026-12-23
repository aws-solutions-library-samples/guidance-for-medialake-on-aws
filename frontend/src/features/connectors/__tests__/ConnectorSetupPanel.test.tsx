/**
 * The setup panel of a connector waiting for its customer-side setup: numbered steps built
 * from the setup view, copy buttons, secrets by name only, outputs saved through the
 * connector update, and Check connection with each check row and every refused state.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import type { Connector, ConnectorSetupView, SetupCheckResult } from '../types';

const mocks = vi.hoisted(() => ({
  setup: {
    data: undefined as unknown,
    isLoading: false,
    isError: false,
    error: undefined as unknown,
    refetch: vi.fn(),
  },
  checkMutate: vi.fn(),
  checkPending: false,
  updateMutate: vi.fn(),
  updatePending: false,
  downloadMutate: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values ? `${key}|${Object.values(values).join('/')}` : key,
  }),
}));
vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: mocks.toastSuccess, error: mocks.toastError } };
});
vi.mock('../api', () => ({
  useConnectorSetup: () => mocks.setup,
  useCheckConnectorSetup: () => ({ mutate: mocks.checkMutate, isPending: mocks.checkPending }),
  useUpdateConnector: () => ({ mutate: mocks.updateMutate, isPending: mocks.updatePending }),
  useDownloadSetupTemplate: () => ({ mutate: mocks.downloadMutate, isPending: false }),
  // "Make a new key" has its own suite: ConnectorSetupSecret.test.tsx.
  useMakeSetupSecret: () => ({ mutate: vi.fn(), isPending: false, reset: vi.fn() }),
}));

import { ConnectorSetupPanel } from '../components/ConnectorSetupPanel';

const connector = (status = 'awaiting_setup') =>
  ({ connectorId: 'c-1', status, connectorType: 'some-type' }) as Connector;

const gitView = (over: Partial<ConnectorSetupView> = {}): ConnectorSetupView => ({
  provider: 'p',
  kind: 'git',
  template: { repo: 'org/repo', path: 'ext/1.0.0/customer/', ref: 'v2-beta' },
  values: [
    { name: 'aws_account_id', value: '111122223333' },
    { name: 'bucket_name', value: 'src-bucket' },
  ],
  secrets: [],
  outputs: [],
  ...over,
});

const showView = (view: ConnectorSetupView, status = 'awaiting_setup') => {
  mocks.setup.data = view;
  return render(<ConnectorSetupPanel connector={connector(status)} />);
};

const writeText = vi.fn().mockResolvedValue(undefined);

beforeEach(() => {
  mocks.setup.data = undefined;
  mocks.setup.isLoading = false;
  mocks.setup.isError = false;
  mocks.setup.error = undefined;
  mocks.checkPending = false;
  mocks.updatePending = false;
  for (const fn of [
    mocks.setup.refetch,
    mocks.checkMutate,
    mocks.updateMutate,
    mocks.downloadMutate,
    mocks.toastSuccess,
    mocks.toastError,
    writeText,
  ]) {
    fn.mockClear();
  }
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
});

afterEach(cleanup);

describe('steps from a git view', () => {
  it('numbers the steps and shows repo, path and ref, each with a copy button', () => {
    showView(gitView());

    expect(screen.getByTestId('setup-step-1')).toHaveTextContent('CONNECTORS.SETUP.STEP_TEMPLATE');
    expect(screen.getByTestId('setup-step-2')).toHaveTextContent('CONNECTORS.SETUP.STEP_VALUES');
    expect(screen.getByTestId('setup-step-3')).toHaveTextContent('CONNECTORS.SETUP.STEP_CHECK');
    expect(screen.queryByTestId('setup-step-4')).toBeNull();
    expect(screen.getByText('org/repo')).toBeInTheDocument();
    expect(screen.getByText('ext/1.0.0/customer/')).toBeInTheDocument();
    expect(screen.getByText('v2-beta')).toBeInTheDocument();
    for (const name of ['CONNECTORS.SETUP.REPO', 'CONNECTORS.SETUP.PATH', 'CONNECTORS.SETUP.REF']) {
      expect(screen.getByTestId(`setup-copy-${name}`)).toBeInTheDocument();
    }
  });

  it('copies a value to the clipboard', async () => {
    showView(gitView());
    fireEvent.click(screen.getByTestId('setup-copy-bucket_name'));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('src-bucket'));
    await waitFor(() =>
      expect(screen.getByTestId('setup-copy-bucket_name')).toHaveTextContent(
        'CONNECTORS.SETUP.COPIED'
      )
    );
  });

  it('gives each value its own copy button when there is no pack', () => {
    showView(gitView());
    expect(screen.getByTestId('setup-copy-aws_account_id')).toBeInTheDocument();
    expect(screen.getByTestId('setup-copy-bucket_name')).toBeInTheDocument();
  });

  it('gives the packed value alone when the view has a pack', async () => {
    showView(gitView({ pack: { name: 'medialake_setup', value: 'eyJhIjoxfQ==' } }));

    expect(screen.getByText('eyJhIjoxfQ==')).toBeInTheDocument();
    expect(screen.queryByTestId('setup-value-bucket_name')).toBeNull();
    expect(screen.queryByTestId('setup-value-aws_account_id')).toBeNull();
    fireEvent.click(screen.getByTestId('setup-copy-medialake_setup'));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('eyJhIjoxfQ=='));
  });
});

describe('steps from a file view', () => {
  it('offers a download only when the view says one exists', () => {
    showView(gitView({ kind: 'file', template: { download: true } }));
    expect(screen.getByTestId('setup-download')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('setup-download'));
    expect(mocks.downloadMutate).toHaveBeenCalledWith('c-1', expect.any(Object));
  });

  it('shows the values and no download when the view has none', () => {
    showView(gitView({ kind: 'file', template: {} }));
    expect(screen.queryByTestId('setup-download')).toBeNull();
    expect(screen.getByTestId('setup-template-none')).toBeInTheDocument();
    expect(screen.getByTestId('setup-value-bucket_name')).toBeInTheDocument();
  });

  const fileView = (over: Partial<ConnectorSetupView> = {}) =>
    gitView({
      kind: 'file',
      template: { download: true },
      secrets: ['eventKey'],
      outputs: [{ name: 'clientId', set: false }],
      ...over,
    });

  it('reads download, deploy, paste the secret, type the outputs, check', () => {
    showView(fileView());

    expect(screen.getByTestId('setup-step-1')).toHaveTextContent('CONNECTORS.SETUP.STEP_DOWNLOAD');
    expect(screen.getByTestId('setup-step-2')).toHaveTextContent('CONNECTORS.SETUP.STEP_DEPLOY');
    expect(screen.getByTestId('setup-step-3')).toHaveTextContent(
      'CONNECTORS.SETUP.STEP_SECRETS_PASTE'
    );
    expect(screen.getByTestId('setup-step-4')).toHaveTextContent('CONNECTORS.SETUP.STEP_OUTPUTS');
    expect(screen.getByTestId('setup-step-5')).toHaveTextContent('CONNECTORS.SETUP.STEP_CHECK');
    expect(screen.queryByTestId('setup-step-6')).toBeNull();
    // The secret is named by the view's own name, and never shown.
    expect(screen.getByTestId('setup-secret-paste-eventKey')).toHaveTextContent(
      'CONNECTORS.SETUP.SECRET_PASTE|eventKey'
    );
    expect(screen.queryByTestId('setup-value-eventKey')).toBeNull();
  });

  it('does not list the values a downloaded file already holds', () => {
    showView(fileView());
    expect(screen.queryByTestId('setup-value-bucket_name')).toBeNull();
    expect(screen.queryByText('CONNECTORS.SETUP.STEP_VALUES')).toBeNull();
  });

  it('a file view without secrets or outputs numbers only what it shows', () => {
    showView(fileView({ secrets: [], outputs: [] }));
    expect(screen.getByTestId('setup-step-2')).toHaveTextContent('CONNECTORS.SETUP.STEP_DEPLOY');
    expect(screen.getByTestId('setup-step-3')).toHaveTextContent('CONNECTORS.SETUP.STEP_CHECK');
    expect(screen.queryByTestId('setup-step-4')).toBeNull();
  });

  it("a refused download shows the refusal and the server's own words", () => {
    mocks.downloadMutate.mockImplementation((_id, opts: { onError: (e: unknown) => void }) =>
      opts.onError({
        code: 'SETUP_UNAVAILABLE',
        status: 409,
        message: 'This deployment does not provide an OIDC issuer address yet',
      })
    );
    showView(fileView());
    fireEvent.click(screen.getByTestId('setup-download'));

    const alert = screen.getByTestId('setup-download-error');
    expect(alert).toHaveAttribute('data-code', 'SETUP_UNAVAILABLE');
    expect(alert).toHaveTextContent('CONNECTORS.SETUP.ERRORS.UNAVAILABLE');
    expect(screen.getByTestId('setup-download-error-detail')).toHaveTextContent(
      'This deployment does not provide an OIDC issuer address yet'
    );
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it('another download failure reads as a failed download, without server words', () => {
    mocks.downloadMutate.mockImplementation((_id, opts: { onError: (e: unknown) => void }) =>
      opts.onError({ code: 'UNKNOWN_ERROR', status: 0, message: 'Failed to fetch' })
    );
    showView(fileView());
    fireEvent.click(screen.getByTestId('setup-download'));

    expect(screen.getByTestId('setup-download-error')).toHaveTextContent(
      'CONNECTORS.SETUP.DOWNLOAD_FAILED'
    );
    expect(screen.queryByTestId('setup-download-error-detail')).toBeNull();
  });

  it('a new download clears the last refusal', () => {
    // The second press is left pending (no answer yet).
    mocks.downloadMutate.mockImplementation(() => undefined);
    mocks.downloadMutate.mockImplementationOnce((_id, opts: { onError: (e: unknown) => void }) =>
      opts.onError({ code: 'SETUP_UNAVAILABLE', status: 409, message: 'not yet' })
    );
    showView(fileView());
    fireEvent.click(screen.getByTestId('setup-download'));
    expect(screen.getByTestId('setup-download-error')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('setup-download'));
    expect(screen.queryByTestId('setup-download-error')).toBeNull();
  });
});

describe('secrets', () => {
  it('lists them by name with the shown-once note, and never a value', () => {
    showView(gitView({ secrets: ['eventKey'] }));

    const list = screen.getByTestId('setup-secrets');
    expect(within(list).getByText('eventKey')).toBeInTheDocument();
    expect(screen.getByText('CONNECTORS.SETUP.STEP_SECRETS_NOTE')).toBeInTheDocument();
    expect(screen.queryByTestId('setup-copy-eventKey')).toBeNull();
    expect(screen.queryByTestId('setup-value-eventKey')).toBeNull();
    // The step count follows what is shown.
    expect(screen.getByTestId('setup-step-3')).toHaveTextContent('CONNECTORS.SETUP.STEP_SECRETS');
  });
});

describe('outputs', () => {
  const withOutputs = () =>
    showView(
      gitView({
        outputs: [
          { name: 'clientId', set: false },
          { name: 'tenantId', set: true },
        ],
      })
    );

  it('shows each output with whether it is saved', () => {
    withOutputs();
    expect(screen.getByTestId('setup-output-state-clientId')).toHaveTextContent(
      'CONNECTORS.SETUP.OUTPUT_NOT_SET'
    );
    expect(screen.getByTestId('setup-output-state-tenantId')).toHaveTextContent(
      'CONNECTORS.SETUP.OUTPUT_SET'
    );
  });

  it('saves only what was typed, through the connector update', () => {
    withOutputs();
    expect(screen.getByTestId('setup-save-outputs')).toBeDisabled();

    fireEvent.change(screen.getByTestId('setup-output-input-clientId'), {
      target: { value: ' abc-123 ' },
    });
    fireEvent.click(screen.getByTestId('setup-save-outputs'));

    expect(mocks.updateMutate).toHaveBeenCalledTimes(1);
    expect(mocks.updateMutate.mock.calls[0][0]).toEqual({
      id: 'c-1',
      data: { config: { clientId: 'abc-123' } },
    });
  });

  it('after Save the output reads Saved, and the view is read again', () => {
    mocks.updateMutate.mockImplementation((_v, opts: { onSuccess: () => void }) =>
      opts.onSuccess()
    );
    withOutputs();
    fireEvent.change(screen.getByTestId('setup-output-input-clientId'), {
      target: { value: 'abc-123' },
    });
    fireEvent.click(screen.getByTestId('setup-save-outputs'));

    expect(screen.getByTestId('setup-output-state-clientId')).toHaveTextContent(
      'CONNECTORS.SETUP.OUTPUT_SET'
    );
    expect(mocks.setup.refetch).toHaveBeenCalled();
  });

  it('Check connection waits, with a reason, until every output is saved', () => {
    mocks.updateMutate.mockImplementation((_v, opts: { onSuccess: () => void }) =>
      opts.onSuccess()
    );
    withOutputs();
    const button = screen.getByTestId('setup-check-button');
    expect(button).toBeDisabled();
    // Only the missing one is named.
    expect(screen.getByTestId('setup-check-needs-outputs')).toHaveTextContent(
      'CONNECTORS.SETUP.CHECK_NEEDS_OUTPUTS|clientId'
    );
    fireEvent.click(button);
    expect(mocks.checkMutate).not.toHaveBeenCalled();

    fireEvent.change(screen.getByTestId('setup-output-input-clientId'), {
      target: { value: 'abc-123' },
    });
    fireEvent.click(screen.getByTestId('setup-save-outputs'));

    expect(screen.getByTestId('setup-check-button')).toBeEnabled();
    expect(screen.queryByTestId('setup-check-needs-outputs')).toBeNull();
  });

  it('Check connection is open when the view says every output is set', () => {
    showView(gitView({ outputs: [{ name: 'clientId', set: true }] }));
    expect(screen.getByTestId('setup-check-button')).toBeEnabled();
    expect(screen.queryByTestId('setup-check-needs-outputs')).toBeNull();
  });

  it('a failed save leaves the output not saved and the check waiting', () => {
    mocks.updateMutate.mockImplementation((_v, opts: { onError: (e: unknown) => void }) =>
      opts.onError({ code: 'VALIDATION_ERROR', status: 400 })
    );
    withOutputs();
    fireEvent.change(screen.getByTestId('setup-output-input-clientId'), {
      target: { value: 'x' },
    });
    fireEvent.click(screen.getByTestId('setup-save-outputs'));

    expect(screen.getByTestId('setup-output-state-clientId')).toHaveTextContent(
      'CONNECTORS.SETUP.OUTPUT_NOT_SET'
    );
    expect(screen.getByTestId('setup-check-button')).toBeDisabled();
  });

  it('shows the refusal when the save fails', () => {
    mocks.updateMutate.mockImplementation((_v, opts: { onError: (e: unknown) => void }) =>
      opts.onError({ code: 'CONNECTOR_PROVISIONING', status: 409 })
    );
    withOutputs();
    fireEvent.change(screen.getByTestId('setup-output-input-clientId'), {
      target: { value: 'x' },
    });
    fireEvent.click(screen.getByTestId('setup-save-outputs'));
    expect(mocks.toastError).toHaveBeenCalledWith('CONNECTORS.SETUP.ERRORS.PROVISIONING');
  });
});

describe('Check connection', () => {
  const answer = (over: Partial<SetupCheckResult>): SetupCheckResult => ({
    passed: false,
    checks: [],
    status: 'awaiting_setup',
    ...over,
  });

  const press = (result: SetupCheckResult) => {
    mocks.checkMutate.mockImplementation((_id, opts: { onSuccess: (r: unknown) => void }) =>
      opts.onSuccess(result)
    );
    showView(gitView());
    fireEvent.click(screen.getByTestId('setup-check-button'));
  };

  it('checks the connector it is for', () => {
    showView(gitView());
    fireEvent.click(screen.getByTestId('setup-check-button'));
    expect(mocks.checkMutate).toHaveBeenCalledWith('c-1', expect.any(Object));
  });

  it('renders each check row with its name, status and message', () => {
    press(
      answer({
        checks: [
          { name: 'Sign-in', status: 'pass', message: 'Token exchange worked' },
          { name: 'Read', status: 'fail', message: 'Access denied on the bucket' },
          { name: 'Events', status: 'warn', message: 'None yet' },
        ],
      })
    );

    const signIn = screen.getByTestId('setup-check-Sign-in');
    expect(signIn).toHaveAttribute('data-status', 'pass');
    expect(signIn).toHaveTextContent('Token exchange worked');
    const read = screen.getByTestId('setup-check-Read');
    expect(read).toHaveAttribute('data-status', 'fail');
    expect(read).toHaveTextContent('CONNECTORS.SETUP.CHECK_FAIL');
    expect(read).toHaveTextContent('Access denied on the bucket');
    expect(screen.getByTestId('setup-check-Events')).toHaveAttribute('data-status', 'warn');
    expect(screen.getByTestId('setup-check-result')).toHaveAttribute('data-passed', 'false');
    expect(screen.getByTestId('setup-check-result')).toHaveTextContent(
      'CONNECTORS.SETUP.CHECK_FAILED'
    );
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
  });

  it('on a pass that activated the connector, says so', () => {
    press(
      answer({
        passed: true,
        status: 'active',
        checks: [{ name: 'Sign-in', status: 'pass' }],
      })
    );
    expect(mocks.toastSuccess).toHaveBeenCalledWith('CONNECTORS.SETUP.CHECK_PASSED');
    expect(screen.getByTestId('setup-check-result')).toHaveAttribute('data-passed', 'true');
  });

  it('a pass with a warning reads as a pass with warnings', () => {
    press(
      answer({
        passed: true,
        status: 'active',
        checks: [
          { name: 'Sign-in', status: 'pass' },
          { name: 'Events', status: 'warn', message: 'None yet' },
        ],
      })
    );
    expect(screen.getByTestId('setup-check-result')).toHaveTextContent(
      'CONNECTORS.SETUP.CHECK_WARNINGS'
    );
  });

  it.each([
    [{ code: 'SETUP_UNAVAILABLE', status: 409 }, 'CONNECTORS.SETUP.ERRORS.UNAVAILABLE'],
    [{ code: 'SETUP_NOT_SUPPORTED', status: 409 }, 'CONNECTORS.SETUP.ERRORS.NOT_SUPPORTED'],
    [{ code: 'CONNECTOR_PROVISIONING', status: 409 }, 'CONNECTORS.SETUP.ERRORS.PROVISIONING'],
    [{ code: 'SETUP_CHECK_WORKER_ERROR', status: 502 }, 'CONNECTORS.SETUP.ERRORS.WORKER'],
    [{ code: 'SETUP_CHECK_ANSWER_INVALID', status: 502 }, 'CONNECTORS.SETUP.ERRORS.WORKER'],
    [{ code: 'BAD_GATEWAY', status: 502 }, 'CONNECTORS.SETUP.ERRORS.WORKER'],
    [{ code: 'OTHER', status: 500 }, 'CONNECTORS.SETUP.ERRORS.GENERIC'],
  ])('a refused check (%j) shows its own message', (error, key) => {
    mocks.checkMutate.mockImplementation((_id, opts: { onError: (e: unknown) => void }) =>
      opts.onError(error)
    );
    showView(gitView());
    fireEvent.click(screen.getByTestId('setup-check-button'));
    expect(mocks.toastError).toHaveBeenCalledWith(key);
    expect(screen.queryByTestId('setup-check-result')).toBeNull();
  });

  it('is disabled while the check runs', () => {
    mocks.checkPending = true;
    showView(gitView());
    expect(screen.getByTestId('setup-check-button')).toBeDisabled();
  });
});

describe('the setup view itself is refused', () => {
  const refuse = (code: string, status = 409) => {
    mocks.setup.isError = true;
    mocks.setup.error = { code, status };
    return render(<ConnectorSetupPanel connector={connector()} />);
  };

  it.each([
    ['SETUP_UNAVAILABLE', 'CONNECTORS.SETUP.ERRORS.UNAVAILABLE'],
    ['SETUP_NOT_SUPPORTED', 'CONNECTORS.SETUP.ERRORS.NOT_SUPPORTED'],
    ['CONNECTOR_PROVISIONING', 'CONNECTORS.SETUP.ERRORS.PROVISIONING'],
  ])('%s shows its message, no steps, and a retry', (code, key) => {
    refuse(code);
    const alert = screen.getByTestId('setup-load-error');
    expect(alert).toHaveTextContent(key);
    expect(alert).toHaveAttribute('data-code', code);
    expect(screen.queryByTestId('setup-step-1')).toBeNull();
    expect(screen.queryByTestId('setup-check-button')).toBeNull();

    fireEvent.click(within(alert).getByRole('button'));
    expect(mocks.setup.refetch).toHaveBeenCalled();
  });

  it("SETUP_UNAVAILABLE also gives the server's own words; another code does not", () => {
    mocks.setup.isError = true;
    mocks.setup.error = {
      code: 'SETUP_UNAVAILABLE',
      status: 409,
      message: 'needs an OIDC issuer address',
    };
    const { unmount } = render(<ConnectorSetupPanel connector={connector()} />);
    expect(screen.getByTestId('setup-load-error-detail')).toHaveTextContent(
      'needs an OIDC issuer address'
    );
    unmount();

    mocks.setup.error = { code: 'SETUP_NOT_SUPPORTED', status: 409, message: 'no setup' };
    render(<ConnectorSetupPanel connector={connector()} />);
    expect(screen.queryByTestId('setup-load-error-detail')).toBeNull();
  });

  it('a 502 reads as the worker message', () => {
    refuse('BAD_GATEWAY', 502);
    expect(screen.getByTestId('setup-load-error')).toHaveTextContent(
      'CONNECTORS.SETUP.ERRORS.WORKER'
    );
  });

  it('another failure reads as a load failure', () => {
    refuse('INTERNAL', 500);
    expect(screen.getByTestId('setup-load-error')).toHaveTextContent(
      'CONNECTORS.SETUP.LOAD_FAILED'
    );
  });

  it('shows a loading line while the view loads', () => {
    mocks.setup.isLoading = true;
    render(<ConnectorSetupPanel connector={connector()} />);
    expect(screen.getByText('CONNECTORS.SETUP.LOADING')).toBeInTheDocument();
  });
});

describe('waiting and active', () => {
  it('a waiting connector shows why pause, resume and sync are missing', () => {
    showView(gitView());
    expect(screen.getByTestId('setup-reason-waiting')).toHaveTextContent(
      'CONNECTORS.SETUP.REASON_WAITING'
    );
  });

  it('an active connector shows the report-only note and no waiting reason', () => {
    showView(gitView(), 'active');
    expect(screen.queryByTestId('setup-reason-waiting')).toBeNull();
    expect(screen.getByText('CONNECTORS.SETUP.ACTIVE_NOTE')).toBeInTheDocument();
  });
});

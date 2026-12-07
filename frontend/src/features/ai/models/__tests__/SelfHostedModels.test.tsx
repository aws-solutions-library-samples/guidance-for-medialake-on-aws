/**
 * SelfHostedModels — Unit Tests.
 *
 * Pins the behaviours an admin relies on:
 *   - the catalog lists reviewed entries with trust, and filters by trust;
 *   - "Import from Hugging Face" appears only when admin import is enabled, and asks for a
 *     full commit before it vets anything;
 *   - Install never installs on its own: it runs a preflight, and only the confirmation's
 *     Install button, enabled once vetting passed, starts the install;
 *   - a refused preflight shows each refusal with its rule and its help steps;
 *   - an installed entry with a newer reviewed commit offers an upgrade; old versions can be
 *     deleted and the installation uninstalled, each after a confirmation.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SelfHostedModels } from '../components/SelfHostedModels';
import type {
  HubCatalogEntry,
  HubPreflight,
  PlacementPreview,
  RuntimeInstallation,
} from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@/utils/logger');
vi.mock('@/shared/toast', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const REPO = 'black-forest-labs/FLUX.1-schnell';
const OLD = 'a'.repeat(40);
const NEW = '741f7c3ce8b383c54771c7003378a50191e9efe9';

const state = {
  catalog: { items: [] as HubCatalogEntry[], adminImportEnabled: false },
  installations: [] as RuntimeInstallation[],
  preflight: undefined as HubPreflight | undefined,
  preview: undefined as PlacementPreview | undefined,
};
const startPreflight = vi.fn();
const createPreview = vi.fn();
const commit = vi.fn();
const uninstall = vi.fn();
const deleteVersion = vi.fn();

vi.mock('../api', () => ({
  useHubCatalog: () => ({ data: state.catalog, isLoading: false, error: null }),
  usePackageCatalog: () => ({ data: [], isLoading: false, error: null }),
  useCreatePackagePreview: () => ({ mutate: vi.fn(), isError: false, error: null }),
  useInstallPackage: () => ({ mutate: vi.fn(), isPending: false }),
  useRuntimeInstallations: () => ({ data: state.installations, isLoading: false, error: null }),
  useHubPreflight: (id: string | null) => ({ data: id ? state.preflight : undefined }),
  useStartHubPreflight: () => ({ mutate: startPreflight, isError: false, error: null }),
  useCreateHubPreview: () => ({ mutate: createPreview, isError: false, error: null }),
  useCommitHubPreview: () => ({ mutate: commit, isPending: false }),
  useUninstallRuntimeModel: () => ({ mutate: uninstall, isPending: false }),
  useDeleteRuntimeVersion: () => ({ mutate: deleteVersion, isPending: false }),
}));

function entry(over: Partial<HubCatalogEntry> = {}): HubCatalogEntry {
  return {
    repo: REPO,
    variant: 'default',
    revision: NEW,
    task: 'text-to-image',
    profile: 'diffusers-async',
    instanceType: 'ml.g6e.xlarge',
    license: 'apache-2.0',
    trust: 'reviewed',
    reviewedAt: '2026-11-11',
    sizeBytes: 33_720_953_870,
    fileCount: 23,
    ...over,
  };
}

function preflight(over: Partial<HubPreflight> = {}): HubPreflight {
  return {
    preflightId: 'pf-1',
    operation: 'install',
    status: 'passed',
    repo: REPO,
    revision: NEW,
    profile: 'diffusers-async',
    variant: 'default',
    adminImport: false,
    tokenUsed: true,
    expiresAt: '2026-11-12T03:30:00Z',
    result: {
      license: 'apache-2.0',
      gated: true,
      refusals: [],
      fit: { weightBytes: 33_720_953_870, headroomBytes: 6_744_190_774, limitBytes: 48e9 },
    },
    ...over,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  state.catalog = {
    items: [entry(), entry({ repo: 'org/tested-model', trust: 'tested' })],
    adminImportEnabled: false,
  };
  state.installations = [];
  state.preflight = preflight();
  startPreflight.mockImplementation((_input, opts) => opts?.onSuccess?.({ preflightId: 'pf-1' }));
  state.preview = {
    previewId: 'pv-1',
    status: 'applicable',
    members: [
      {
        accepted: true,
        estimates: {
          instanceType: 'ml.g6e.xlarge',
          runtimePerHourUsd: 2.6992,
          fixedPerMonthUsd: 0,
        },
      },
    ],
  };
  createPreview.mockImplementation((_args, opts) => opts?.onSuccess?.(state.preview));
});

describe('the catalog', () => {
  it('lists the reviewed entries with trust, and filters by trust', async () => {
    render(<SelfHostedModels />);
    const catalog = screen.getByTestId('self-hosted-catalog');
    expect(within(catalog).getAllByTestId('self-hosted-entry')).toHaveLength(2);
    expect(within(catalog).getByText(REPO)).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('self-hosted-filter-tested'));
    const rows = within(catalog).getAllByTestId('self-hosted-entry');
    expect(rows).toHaveLength(1);
    expect(within(rows[0]!).getByText('org/tested-model')).toBeInTheDocument();
  });

  it('offers admin import only when it is enabled', () => {
    const { rerender } = render(<SelfHostedModels />);
    expect(screen.queryByText('AI_MODELS.SELF_HOSTED.IMPORT')).not.toBeInTheDocument();
    state.catalog = { ...state.catalog, adminImportEnabled: true };
    rerender(<SelfHostedModels />);
    expect(screen.getByText('AI_MODELS.SELF_HOSTED.IMPORT')).toBeInTheDocument();
  });

  it('admin import needs a full commit and is marked unreviewed', async () => {
    state.catalog = { ...state.catalog, adminImportEnabled: true };
    state.preflight = preflight({ adminImport: true, repo: 'someone/model' });
    render(<SelfHostedModels />);
    await userEvent.click(screen.getByText('AI_MODELS.SELF_HOSTED.IMPORT'));
    const dialog = screen.getByTestId('self-hosted-import');
    const [repo, commit] = within(dialog).getAllByRole('textbox');
    await userEvent.type(repo!, 'someone/model');
    await userEvent.type(commit!, 'main');
    const vet = within(dialog).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.VET' });
    expect(vet).toBeDisabled();
    await userEvent.clear(commit!);
    await userEvent.type(commit!, NEW);
    await userEvent.click(vet);
    expect(startPreflight).toHaveBeenCalledWith(
      {
        operation: 'install',
        source: {
          type: 'huggingface',
          repo: 'someone/model',
          revision: NEW,
          profile: 'diffusers-async',
        },
      },
      expect.anything()
    );
    expect(screen.getByTestId('self-hosted-unreviewed-warning')).toBeInTheDocument();
  });
});

describe('installing', () => {
  it('runs a preflight, shows the facts, and installs only on confirmation', async () => {
    render(<SelfHostedModels />);
    const row = screen.getAllByTestId('self-hosted-entry')[0]!;
    await userEvent.click(
      within(row).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })
    );
    expect(startPreflight).toHaveBeenCalledTimes(1);
    expect(startPreflight.mock.calls[0]![0]).toEqual({
      operation: 'install',
      source: { type: 'huggingface', repo: REPO, variant: 'default' },
    });
    expect(commit).not.toHaveBeenCalled();
    const facts = screen.getByTestId('self-hosted-facts');
    expect(within(facts).getByText('ml.g6e.xlarge')).toBeInTheDocument();
    expect(
      within(facts).getByText('AI_MODELS.SELF_HOSTED.COST_BASIS_INSTANCE_HOUR')
    ).toBeInTheDocument();
    expect(within(facts).getByText('apache-2.0')).toBeInTheDocument();
    expect(within(facts).getByText(NEW)).toBeInTheDocument();
    const dialog = screen.getByTestId('self-hosted-confirm');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })
    );
    expect(within(facts).getByTestId('self-hosted-rate')).toHaveTextContent(
      'AI_MODELS.SELF_HOSTED.HOURLY_RATE_VALUE:{"rate":"2.70"}'
    );
    expect(commit).toHaveBeenCalledWith(
      {
        preview: state.preview,
        preflight: expect.objectContaining({ preflightId: 'pf-1' }),
        installationId: undefined,
      },
      expect.anything()
    );
  });

  it('shows each refusal with its rule and help, and cannot install', async () => {
    state.preflight = preflight({
      status: 'refused',
      result: {
        refusals: [
          {
            code: 'GATED_ACCESS_DENIED',
            rule: 'R9.5',
            message: 'The token cannot read this gated repository.',
            help: { modelUrl: `https://huggingface.co/${REPO}`, steps: ['Accept the terms'] },
          },
        ],
      },
    });
    render(<SelfHostedModels />);
    await userEvent.click(
      screen.getAllByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })[0]!
    );
    const refusals = screen.getByTestId('self-hosted-refusals');
    expect(within(refusals).getByText('GATED_ACCESS_DENIED')).toBeInTheDocument();
    expect(
      within(refusals).getByText('AI_MODELS.SELF_HOSTED.RULE:{"rule":"R9.5"}')
    ).toBeInTheDocument();
    expect(within(refusals).getByText('Accept the terms')).toBeInTheDocument();
    const dialog = screen.getByTestId('self-hosted-confirm');
    expect(
      within(dialog).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })
    ).toBeDisabled();
  });

  it('waits while the preflight runs', async () => {
    state.preflight = preflight({ status: 'running', result: {} });
    render(<SelfHostedModels />);
    await userEvent.click(
      screen.getAllByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })[0]!
    );
    expect(screen.getByText('AI_MODELS.SELF_HOSTED.VETTING')).toBeInTheDocument();
    const dialog = screen.getByTestId('self-hosted-confirm');
    expect(
      within(dialog).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })
    ).toBeDisabled();
  });
});

describe('installed models', () => {
  beforeEach(() => {
    state.installations = [
      {
        installationId: 'iid-1',
        sourceKey: `hf:${REPO}#default`,
        providerModelId: `huggingface/${REPO}#default`,
        modelId: 'hf-flux-1-schnell-abc',
        variant: 'default',
        displaySlug: 'hf-flux-1-schnell-abc',
        desiredVersion: OLD,
        status: 'ready',
        versions: [
          { version: OLD, status: 'available', trust: 'reviewed' },
          { version: 'c'.repeat(40), status: 'available', trust: 'reviewed' },
        ],
        deployments: [{ deploymentId: 'd-1', locationId: 'home', status: 'ready' }],
      },
    ];
    state.catalog = {
      items: [
        entry({
          installation: {
            installationId: 'iid-1',
            status: 'ready',
            version: OLD,
            upgradeAvailable: true,
          },
        }),
      ],
      adminImportEnabled: false,
    };
  });

  it('offers the upgrade to the catalog commit through an upgrade preflight', async () => {
    state.preflight = preflight({ operation: 'upgrade' });
    render(<SelfHostedModels />);
    const row = screen.getByTestId('self-hosted-row');
    await userEvent.click(within(row).getByText(/AI_MODELS.SELF_HOSTED.UPGRADE_AVAILABLE/));
    expect(startPreflight.mock.calls[0]![0]).toEqual({
      operation: 'upgrade',
      installationId: 'iid-1',
      source: { type: 'huggingface', repo: REPO, variant: 'default' },
    });
    const dialog = screen.getByTestId('self-hosted-confirm');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.UPGRADE' })
    );
    expect(commit).toHaveBeenCalledWith(
      {
        preview: state.preview,
        preflight: expect.objectContaining({ revision: NEW }),
        installationId: 'iid-1',
      },
      expect.anything()
    );
  });

  it('deletes an old version and uninstalls only after confirming', async () => {
    deleteVersion.mockImplementation((_args, opts) => opts?.onSuccess?.());
    render(<SelfHostedModels />);
    const row = screen.getByTestId('self-hosted-row');
    await userEvent.click(within(row).getByText(/AI_MODELS.SELF_HOSTED.DELETE_VERSION/));
    expect(deleteVersion).not.toHaveBeenCalled();
    await userEvent.click(
      within(screen.getByTestId('self-hosted-confirm-delete')).getByRole('button', {
        name: 'AI_MODELS.SELF_HOSTED.DELETE_VERSION_CONFIRM',
      })
    );
    expect(deleteVersion).toHaveBeenCalledWith(
      { installationId: 'iid-1', version: 'c'.repeat(40) },
      expect.anything()
    );

    await userEvent.click(
      within(row).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.UNINSTALL' })
    );
    expect(uninstall).not.toHaveBeenCalled();
    await userEvent.click(
      within(screen.getByTestId('self-hosted-confirm-delete')).getByRole('button', {
        name: 'AI_MODELS.SELF_HOSTED.UNINSTALL',
      })
    );
    expect(uninstall).toHaveBeenCalledWith('iid-1', expect.anything());
  });

  it('does not offer to delete the serving version', () => {
    render(<SelfHostedModels />);
    const row = screen.getByTestId('self-hosted-row');
    expect(within(row).getAllByText(/AI_MODELS.SELF_HOSTED.DELETE_VERSION/)).toHaveLength(1);
  });
});

describe('the preview step', () => {
  it('shows the region refusal and cannot install', async () => {
    state.preview = {
      previewId: 'pv-2',
      status: 'refused',
      refusal: {
        code: 'INSTANCE_TYPE_UNAVAILABLE',
        message: 'ml.g6e.xlarge is not offered for SageMaker endpoints in eu-west-1',
      },
    };
    render(<SelfHostedModels />);
    await userEvent.click(
      screen.getAllByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })[0]!
    );
    expect(screen.getByTestId('self-hosted-preview-refused')).toHaveTextContent(
      'INSTANCE_TYPE_UNAVAILABLE'
    );
    const dialog = screen.getByTestId('self-hosted-confirm');
    expect(
      within(dialog).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })
    ).toBeDisabled();
  });

  it('offers a larger instance where the fitted one is not offered, and installs on it', async () => {
    state.catalog = {
      items: [entry({ instanceChoices: ['ml.g6e.xlarge', 'ml.p5.48xlarge'] })],
      adminImportEnabled: false,
    };
    const refused: PlacementPreview = {
      previewId: 'pv-2',
      status: 'refused',
      refusal: { code: 'INSTANCE_TYPE_UNAVAILABLE', message: 'ml.g6e.xlarge is not offered' },
    };
    const onP5: PlacementPreview = {
      previewId: 'pv-p5',
      status: 'applicable',
      members: [
        {
          accepted: true,
          estimates: {
            instanceType: 'ml.p5.48xlarge',
            runtimePerHourUsd: 63.296,
            fixedPerMonthUsd: 0,
          },
        },
      ],
    };
    createPreview.mockImplementation((args, opts) =>
      opts?.onSuccess?.(args.instanceType === 'ml.p5.48xlarge' ? onP5 : refused)
    );
    render(<SelfHostedModels />);
    await userEvent.click(
      screen.getAllByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })[0]!
    );
    const choices = screen.getByTestId('self-hosted-larger-instances');
    const use = within(choices).getByRole('button', {
      name: 'AI_MODELS.SELF_HOSTED.USE_INSTANCE:{"instance":"ml.p5.48xlarge"}',
    });
    expect(within(choices).getAllByRole('button')).toHaveLength(1);
    expect(commit).not.toHaveBeenCalled();
    await userEvent.click(use);
    expect(createPreview).toHaveBeenLastCalledWith(
      expect.objectContaining({ instanceType: 'ml.p5.48xlarge' }),
      expect.anything()
    );
    expect(screen.getByTestId('self-hosted-instance')).toHaveTextContent('ml.p5.48xlarge');
    const dialog = screen.getByTestId('self-hosted-confirm');
    await userEvent.click(
      within(dialog).getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })
    );
    expect(commit).toHaveBeenCalledWith(
      expect.objectContaining({ instanceType: 'ml.p5.48xlarge', preview: onP5 }),
      expect.anything()
    );
  });

  it('says so when the Price List has no rate', async () => {
    state.preview = {
      previewId: 'pv-3',
      status: 'applicable',
      members: [
        { accepted: true, estimates: { instanceType: 'ml.g6.2xlarge', fixedPerMonthUsd: 0 } },
      ],
    };
    render(<SelfHostedModels />);
    await userEvent.click(
      screen.getAllByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })[0]!
    );
    expect(screen.getByTestId('self-hosted-rate')).toHaveTextContent(
      'AI_MODELS.SELF_HOSTED.UNPRICED'
    );
    expect(screen.getByTestId('self-hosted-instance')).toHaveTextContent('ml.g6.2xlarge');
  });

  it('does not preview until vetting passes', async () => {
    state.preflight = preflight({ status: 'running', result: {} });
    render(<SelfHostedModels />);
    await userEvent.click(
      screen.getAllByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' })[0]!
    );
    expect(createPreview).not.toHaveBeenCalled();
  });
});

describe('a Lambda profile', () => {
  const lambda = {
    driver: 'lambda-container',
    imageKey: 'lambda-runtime-v1#arm64',
    kind: 'lambda' as const,
    billing: 'invocation_duration',
    memoryMb: 3072,
    timeoutSeconds: 120,
  };

  it('lists the entry as AWS Lambda, not its profile id', () => {
    state.catalog = {
      items: [
        entry({
          repo: 'onnx-community/swin',
          profile: 'onnx-vision-lambda',
          instanceType: undefined,
          serving: lambda,
        }),
      ],
      adminImportEnabled: false,
    };
    render(<SelfHostedModels />);
    const row = screen.getByTestId('self-hosted-entry');
    expect(row.textContent).toContain('AI_MODELS.SELF_HOSTED.RUNS_ON_LAMBDA_SHORT');
    expect(row.textContent).not.toContain('onnx-vision-lambda');
  });

  it('confirms with Lambda memory and per-invocation cost, not an hourly instance', async () => {
    state.catalog = {
      items: [
        entry({
          repo: 'onnx-community/swin',
          profile: 'onnx-vision-lambda',
          instanceType: undefined,
          serving: lambda,
        }),
      ],
      adminImportEnabled: false,
    };
    state.preflight = preflight({ profile: 'onnx-vision-lambda', serving: lambda });
    render(<SelfHostedModels />);
    await userEvent.click(screen.getByRole('button', { name: 'AI_MODELS.SELF_HOSTED.INSTALL' }));
    const facts = screen.getByTestId('self-hosted-facts');
    expect(facts.textContent).toContain('AI_MODELS.SELF_HOSTED.RUNS_ON_LAMBDA');
    expect(facts.textContent).toContain('"memory":3072');
    expect(facts.textContent).toContain('AI_MODELS.SELF_HOSTED.COST_BASIS_INVOCATION');
    expect(facts.textContent).not.toContain('AI_MODELS.SELF_HOSTED.HOURLY_RATE');
    expect(facts.textContent).toContain('AI_MODELS.SELF_HOSTED.FIT_MEMORY');
  });

  it('marks an instance the region does not offer', () => {
    state.catalog = {
      items: [entry({ instanceOffered: false })],
      adminImportEnabled: false,
    };
    render(<SelfHostedModels />);
    expect(screen.getByTestId('self-hosted-entry').textContent).toContain(
      'AI_MODELS.SELF_HOSTED.INSTANCE_NOT_OFFERED'
    );
  });
});

describe('uninstall confirmation', () => {
  it('sends one uninstall for a double click', async () => {
    state.installations = [
      {
        installationId: 'iid-9',
        sourceKey: `hf:${REPO}#default`,
        variant: 'default',
        displaySlug: 'flux',
        providerModelId: `huggingface/${REPO}#default`,
        status: 'ready',
        desiredVersion: NEW,
        versions: [{ version: NEW, status: 'available', trust: 'tested' }],
        deployments: [],
      } as unknown as RuntimeInstallation,
    ];
    render(<SelfHostedModels />);
    await userEvent.click(
      within(screen.getByTestId('self-hosted-row')).getByRole('button', {
        name: 'AI_MODELS.SELF_HOSTED.UNINSTALL',
      })
    );
    await userEvent.dblClick(
      within(screen.getByTestId('self-hosted-confirm-delete')).getByRole('button', {
        name: 'AI_MODELS.SELF_HOSTED.UNINSTALL',
      })
    );
    expect(uninstall).toHaveBeenCalledTimes(1);
  });
});

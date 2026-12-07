/**
 * PackageModels: the built-in models (Demucs, All-In-One, DINOv2, ...) offered on the
 * Self-hosted tab. The same rule as every install: nothing starts on one click. Install asks
 * the server for a placement preview, and only the confirmation's Install button, enabled once
 * the preview is applicable, installs.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { PackageModels } from '../components/PackageModels';
import type { PackageCatalogEntry, PlacementPreview } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params && !('defaultValue' in params) ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));
vi.mock('@/utils/logger');
vi.mock('@/shared/toast', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));

const DEMUCS: PackageCatalogEntry = {
  modelId: 'demucs-htdemucs',
  version: '4.1.1',
  name: 'Demucs HTDemucs',
  description: 'Four-stem music source separation.',
  capability: 'audio',
  license: 'MIT',
  serving: {
    driver: 'sagemaker-async',
    imageKey: 'sagemaker-serving-v1#amd64',
    kind: 'endpoint',
    billing: 'instance_hour',
  },
  instanceType: 'ml.g4dn.xlarge',
};
const DINO: PackageCatalogEntry = {
  modelId: 'dinov2-vits14-reg-cls',
  version: '1.0.1',
  name: 'DINOv2 ViT-S/14',
  description: 'Image embeddings.',
  capability: 'embed',
  license: 'Apache-2.0',
  serving: {
    driver: 'lambda-container',
    imageKey: 'lambda-runtime-v1#arm64',
    kind: 'lambda',
    billing: 'invocation_duration',
    memoryMb: 4096,
    timeoutSeconds: 900,
  },
  installation: {
    installationId: 'i1',
    status: 'ready',
    version: '1.0.1',
    upgradeAvailable: false,
  },
};

const state = {
  items: [] as PackageCatalogEntry[],
  preview: undefined as PlacementPreview | undefined,
};
const createPreview = vi.fn();
const install = vi.fn();

vi.mock('../api', () => ({
  usePackageCatalog: () => ({ data: state.items, isLoading: false, error: null }),
  useCreatePackagePreview: () => ({ mutate: createPreview, isError: false, error: null }),
  useInstallPackage: () => ({ mutate: install, isPending: false }),
}));

beforeEach(() => {
  state.items = [DEMUCS, DINO];
  state.preview = {
    previewId: 'pv1',
    status: 'applicable',
    estimates: { instanceType: 'ml.g4dn.xlarge', runtimePerHourUsd: 0.64 },
  } as PlacementPreview;
  createPreview.mockReset().mockImplementation((_e, opts) => opts.onSuccess(state.preview));
  install.mockReset();
});

describe('PackageModels', () => {
  it('lists every built-in model, and marks the installed one instead of offering Install', () => {
    render(<PackageModels />);
    const rows = screen.getAllByTestId('package-entry');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('Demucs HTDemucs');
    expect(rows[0]).toHaveTextContent('ml.g4dn.xlarge');
    expect(rows[0]).toHaveTextContent('AI_MODELS.SELF_HOSTED.INSTALL');
    expect(rows[1]).toHaveTextContent('AI_MODELS.SELF_HOSTED.IS_INSTALLED');
    expect(rows[1]).toHaveTextContent('AI_MODELS.SELF_HOSTED.RUNS_ON_LAMBDA_SHORT');
  });

  it('asks for a preview on Install and installs only from the confirmation', async () => {
    render(<PackageModels />);
    await userEvent.click(screen.getAllByRole('button', { name: /INSTALL$/ })[0]!);
    expect(createPreview).toHaveBeenCalledWith(DEMUCS, expect.anything());
    expect(install).not.toHaveBeenCalled();
    expect(screen.getByTestId('package-instance')).toHaveTextContent('ml.g4dn.xlarge');
    expect(screen.getByTestId('package-rate')).toHaveTextContent('0.64');
    const dialog = screen.getByTestId('package-confirm');
    await userEvent.click(
      Array.from(dialog.querySelectorAll('button')).find((b) =>
        /INSTALL$/.test(b.textContent ?? '')
      )!
    );
    expect(install).toHaveBeenCalledTimes(1);
    expect(install.mock.calls[0]![0]).toMatchObject({
      entry: DEMUCS,
      preview: { previewId: 'pv1' },
    });
  });

  it('shows why a placement is refused and keeps Install disabled', async () => {
    state.preview = {
      previewId: 'pv2',
      status: 'refused',
      refusal: { code: 'INSTANCE_TYPE_UNAVAILABLE', message: 'ml.g4dn.xlarge is not offered' },
    } as PlacementPreview;
    render(<PackageModels />);
    await userEvent.click(screen.getAllByRole('button', { name: /INSTALL$/ })[0]!);
    expect(screen.getByTestId('package-preview-refused')).toHaveTextContent(
      'INSTANCE_TYPE_UNAVAILABLE'
    );
    const dialog = screen.getByTestId('package-confirm');
    const confirm = Array.from(dialog.querySelectorAll('button')).find((b) =>
      /INSTALL$/.test(b.textContent ?? '')
    )!;
    expect(confirm).toBeDisabled();
  });
});

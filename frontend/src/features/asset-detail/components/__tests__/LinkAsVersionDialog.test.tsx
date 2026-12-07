/**
 * LinkAsVersionDialog — "Link as a new version of…".
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { screen, cleanup, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { render } from '@/test/utils';

const mockGet = vi.fn();
const mockPost = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string) => mockGet(url),
      post: (url: string, body: unknown) => mockPost(url, body),
    },
  };
});

const toastSuccess = vi.fn();
const toastError = vi.fn();
vi.mock('@/shared/toast', () => ({
  toast: { success: (m: string) => toastSuccess(m), error: (m: string) => toastError(m) },
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));

import { LinkAsVersionDialog } from '../LinkAsVersionDialog';

afterEach(() => {
  cleanup();
  mockGet.mockReset();
  mockPost.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
});

function arrangeCandidates() {
  mockGet.mockResolvedValue({
    data: {
      items: [
        { assetId: 'ast-self', title: 'Self' },
        { assetId: 'ast-target', title: 'Interview master', type: 'video' },
      ],
    },
  });
}

describe('LinkAsVersionDialog', () => {
  it('never offers the asset itself, and states the consequence before linking', async () => {
    arrangeCandidates();
    mockPost.mockResolvedValue({
      data: {
        assetId: 'ast-target',
        representationId: 'rep-src',
        versionId: 'ver-3',
        previousVersionId: 'ver-2',
        mergedAssetId: 'ast-self',
        movedDerivatives: 1,
      },
    });
    const onLinked = vi.fn();
    render(
      <LinkAsVersionDialog
        isOpen
        onClose={vi.fn()}
        assetId="ast-self"
        assetName="interview_v2.mov"
        onLinked={onLinked}
      />
    );

    const target = await screen.findByTestId('link-candidate-ast-target');
    expect(screen.queryByTestId('link-candidate-ast-self')).toBeNull();
    expect(screen.getByTestId('link-as-version-confirm')).toBeDisabled();

    await userEvent.click(target);
    expect(screen.getByTestId('link-as-version-consequence').textContent).toContain(
      'Interview master'
    );
    await userEvent.click(screen.getByTestId('link-as-version-confirm'));

    await waitFor(() => expect(onLinked).toHaveBeenCalledWith('ast-target'));
    expect(mockPost).toHaveBeenCalledWith('assets/ast-self/link-as-version', {
      targetAssetId: 'ast-target',
    });
    expect(toastSuccess).toHaveBeenCalledWith(
      'LINK_AS_VERSION.LINKED:{"target":"Interview master"}'
    );
  });

  it('stays on the asset and says so when the link is refused', async () => {
    arrangeCandidates();
    mockPost.mockRejectedValue(new Error('404'));
    const onLinked = vi.fn();
    render(
      <LinkAsVersionDialog
        isOpen
        onClose={vi.fn()}
        assetId="ast-self"
        assetName="a.mov"
        onLinked={onLinked}
      />
    );
    await userEvent.click(await screen.findByTestId('link-candidate-ast-target'));
    await userEvent.click(screen.getByTestId('link-as-version-confirm'));
    await waitFor(() => expect(toastError).toHaveBeenCalledWith('LINK_AS_VERSION.FAILED'));
    expect(onLinked).not.toHaveBeenCalled();
  });

  it('searches through the asset list route', async () => {
    arrangeCandidates();
    render(
      <LinkAsVersionDialog
        isOpen
        onClose={vi.fn()}
        assetId="ast-self"
        assetName="a.mov"
        onLinked={vi.fn()}
      />
    );
    await userEvent.type(screen.getByTestId('link-as-version-search'), 'master');
    await waitFor(() =>
      expect(mockGet).toHaveBeenLastCalledWith('assets?pageSize=20&search=master')
    );
  });
});

/** The assistant's Asset Bin tools: add assets, and run a pipeline after the user agrees. */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const getMock = vi.fn();
const postMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { get: (...a: unknown[]) => getMock(...a), post: (...a: unknown[]) => postMock(...a) },
}));
const confirmMock = vi.fn();
vi.mock('@/features/chat/runtime/toolConfirm', () => ({
  confirmToolAction: (...a: unknown[]) => confirmMock(...a),
}));

import { useAssetBinStore } from '../../store/assetBinStore';
import { addAssetsTool, runPipelineTool } from '../binAgentTools';

const t = (key: string) => key;
const image = (id: string) => ({ data: { assetId: id, title: `${id}.jpg`, assetType: 'image' } });

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
  confirmMock.mockReset();
  useAssetBinStore.getState().actions.setProfileId('u-1', 't-1');
  useAssetBinStore.getState().actions.clearBin();
});

describe('addAssetsTool', () => {
  it('adds the assets it can read and reports the rest', async () => {
    getMock.mockImplementation(async (url: string) => {
      if (url.includes('missing')) throw new Error('404');
      return image(url.split('/')[1]);
    });
    const out = await addAssetsTool({ assetIds: ['a1', 'a2', 'missing', 'a1'] });
    expect(out.added).toBe(2);
    expect(out.notFound).toEqual(['missing']);
    expect(useAssetBinStore.getState().items.map((i) => i.display.name)).toEqual([
      'a1.jpg',
      'a2.jpg',
    ]);
  });

  it('can empty the bin first', async () => {
    getMock.mockImplementation(async (url: string) => image(url.split('/')[1]));
    await addAssetsTool({ assetIds: ['a1'] });
    await addAssetsTool({ assetIds: ['a2'], clearFirst: true });
    expect(useAssetBinStore.getState().items.map((i) => i.refKey)).toEqual(['ASSET#a2']);
  });
});

describe('runPipelineTool', () => {
  beforeEach(async () => {
    getMock.mockImplementation(async (url: string) => image(url.split('/')[1]));
    await addAssetsTool({ assetIds: ['a1', 'a2'] });
  });

  const runnable = (keys: string[]) => ({
    data: {
      environments: ['env-1'],
      pipelines: [
        {
          pipelineId: 'pl-1',
          name: 'Describe',
          environmentId: 'env-1',
          accepts: ['image'],
          compatibleSubjectKeys: keys,
        },
      ],
    },
  });

  it('asks first, then starts one run per compatible asset', async () => {
    postMock.mockImplementation(async (url: string) =>
      url === 'pipelines/runnable'
        ? runnable(['ASSET#a1', 'ASSET#a2'])
        : {
            data: {
              runGroupId: 'rg-1',
              pipelineId: 'pl-1',
              pipelineName: 'Describe',
              totalSubjects: 2,
            },
          }
    );
    confirmMock.mockResolvedValue(true);
    const out = await runPipelineTool({ pipelineId: 'pl-1' }, 'tc1', t, vi.fn());
    expect(confirmMock).toHaveBeenCalledWith(
      expect.objectContaining({ toolCallId: 'tc1', kind: 'run' })
    );
    expect(out).toMatchObject({ ok: true, runGroupId: 'rg-1', runsStarted: 2 });
    const [, body] = postMock.mock.calls.find((c) => c[0] === 'pipelines/run-groups')!;
    expect(body).toMatchObject({ pipelineId: 'pl-1', environmentId: 'env-1' });
    expect(body.subjects).toHaveLength(2);
    expect(useAssetBinStore.getState().activeRunGroup?.runGroupId).toBe('rg-1');
  });

  it('starts nothing when the user declines', async () => {
    postMock.mockResolvedValue(runnable(['ASSET#a1', 'ASSET#a2']));
    confirmMock.mockResolvedValue(false);
    const out = await runPipelineTool({ pipelineId: 'pl-1' }, 'tc1', t, vi.fn());
    expect(out).toMatchObject({ ok: false, declined: true });
    expect(postMock.mock.calls.some((c) => c[0] === 'pipelines/run-groups')).toBe(false);
  });

  it('refuses a pipeline that cannot run on these assets, without asking', async () => {
    postMock.mockResolvedValue({ data: { environments: ['env-1'], pipelines: [] } });
    const out = await runPipelineTool({ pipelineId: 'pl-1' }, 'tc1', t, vi.fn());
    expect(out.ok).toBe(false);
    expect(confirmMock).not.toHaveBeenCalled();
  });

  it('runs only on the named assets', async () => {
    postMock.mockImplementation(async (url: string) =>
      url === 'pipelines/runnable'
        ? runnable(['ASSET#a2'])
        : {
            data: {
              runGroupId: 'rg-2',
              pipelineId: 'pl-1',
              pipelineName: 'Describe',
              totalSubjects: 1,
            },
          }
    );
    confirmMock.mockResolvedValue(true);
    await runPipelineTool({ pipelineId: 'pl-1', assetIds: ['a2'] }, 'tc1', t, vi.fn());
    const [, runnableBody] = postMock.mock.calls[0];
    expect(runnableBody.subjects.map((s: { assetId: string }) => s.assetId)).toEqual(['a2']);
  });
});

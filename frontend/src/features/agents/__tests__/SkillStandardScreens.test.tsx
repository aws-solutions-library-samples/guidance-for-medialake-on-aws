/** Skills on the Agent Skills standard. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const postMock = vi.fn();
const patchMock = vi.fn();
const deleteMock = vi.fn();
const navigateMock = vi.fn();

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return {
    ...actual,
    api: {
      get: (...a: unknown[]) => getMock(...a),
      post: (...a: unknown[]) => postMock(...a),
      patch: (...a: unknown[]) => patchMock(...a),
      put: vi.fn(),
      delete: (...a: unknown[]) => deleteMock(...a),
    },
  };
});
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  Link: ({ children }: { children: React.ReactNode }) => <a href="#">{children}</a>,
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: Record<string, unknown>) =>
      o && Object.keys(o).length
        ? `${k}:${Object.values(o)
            .map((v) => String(v))
            .join(',')}`
        : k,
  }),
}));
vi.mock('@/utils/logger');
vi.mock('@/authorization', () => ({ usePermission: () => ({ can: () => true }) }));

import { SkillRegistryPage } from '../components/SkillRegistryPage';
import { SkillDetailPage } from '../components/SkillDetailPage';
import { SkillToolWarnings } from '../components/SkillToolWarnings';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const page = <T,>(items: T[]) => ({
  data: { items, pagination: { nextCursor: null, hasMore: false, pageSize: 100 } },
});

function routes(table: Record<string, unknown>) {
  getMock.mockImplementation(async (url: string) => {
    const path = url.split('?')[0];
    if (path in table) return table[path];
    throw new Error(`unrouted ${url}`);
  });
}

const SKILL = {
  id: 'sk-1',
  ownerScope: 'tenant',
  name: 'clip-review',
  status: 'active',
  defaultVersion: '1',
  description: 'Review a clip. Use when asked if a clip is ready.',
  requestedToolIds: ['t-1', 't-2'],
};
const VERSION = {
  version: '1',
  name: 'clip-review',
  description: 'Review a clip. Use when asked if a clip is ready.',
  instructions: 'Check the title.',
  references: [{ path: 'references/rights.md', content: 'Rights rules.' }],
  requestedToolIds: ['t-1', 't-2'],
  license: 'Apache-2.0',
  compatibility: null,
  metadata: { owner: 'media' },
  warnings: ['The instructions are over 500 lines; move detail into reference files.'],
};

beforeEach(() => {
  for (const m of [getMock, postMock, patchMock, deleteMock, navigateMock]) m.mockReset();
});

describe('creating a skill', () => {
  it('needs a valid name and a description, and sends them', async () => {
    routes({ 'agents/skills': page([]), 'agents/tools': page([]), 'agents/mcp-servers': page([]) });
    postMock
      .mockResolvedValueOnce({ data: { ...SKILL, status: 'draft', defaultVersion: null } })
      .mockResolvedValueOnce({ data: VERSION });
    patchMock.mockResolvedValue({ data: SKILL });
    wrap(<SkillRegistryPage />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.CREATE' }));
    const dialog = await screen.findByRole('dialog');
    const create = within(dialog).getByRole('button', { name: 'REGISTRY.CREATE_ACTION' });

    await userEvent.type(within(dialog).getByLabelText('REGISTRY.NAME'), 'Clip Review');
    expect(within(dialog).getByText('REGISTRY.NAME_RULE')).toBeInTheDocument();
    expect(create).toHaveProperty('disabled', true);
    await userEvent.clear(within(dialog).getByLabelText('REGISTRY.NAME'));
    await userEvent.type(within(dialog).getByLabelText('REGISTRY.NAME'), 'clip-review');
    await userEvent.type(
      within(dialog).getByLabelText('REGISTRY.INSTRUCTIONS'),
      'Check the title.'
    );
    expect(create).toHaveProperty('disabled', true); // no description yet
    await userEvent.type(
      within(dialog).getByLabelText('REGISTRY.DESCRIPTION'),
      'Review a clip. Use when asked if a clip is ready.'
    );
    await userEvent.click(create);

    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toEqual({ ownerScope: 'tenant', name: 'clip-review' });
    expect(postMock.mock.calls[1][1]).toEqual({
      description: 'Review a clip. Use when asked if a clip is ready.',
      instructions: 'Check the title.',
      requestedToolIds: [],
    });
  });

  it('imports a SKILL.md with its references in one call', async () => {
    routes({ 'agents/skills': page([]), 'agents/tools': page([]), 'agents/mcp-servers': page([]) });
    postMock.mockResolvedValue({ data: SKILL });
    wrap(<SkillRegistryPage />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.IMPORT' }));
    const dialog = await screen.findByRole('dialog');
    const input = within(dialog).getByLabelText('REGISTRY.IMPORT_FILES') as HTMLInputElement;
    const skillMd = new File(['---\nname: clip-review\n---\nCheck.'], 'SKILL.md', {
      type: 'text/markdown',
    });
    Object.defineProperty(skillMd, 'webkitRelativePath', { value: 'clip-review/SKILL.md' });
    const ref = new File(['Rights rules.'], 'rights.md', { type: 'text/markdown' });
    Object.defineProperty(ref, 'webkitRelativePath', { value: 'clip-review/references/rights.md' });
    const script = new File(['print()'], 'run.py');
    Object.defineProperty(script, 'webkitRelativePath', { value: 'clip-review/scripts/run.py' });
    await userEvent.upload(input, [skillMd, ref, script]);
    expect(await within(dialog).findByText(/REGISTRY.IMPORT_SKIPPED/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: 'REGISTRY.IMPORT_ACTION' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][0]).toBe('agents/skills');
    expect(postMock.mock.calls[0][1]).toEqual({
      ownerScope: 'tenant',
      skillMd: '---\nname: clip-review\n---\nCheck.',
      references: [{ path: 'references/rights.md', content: 'Rights rules.' }],
    });
    expect(navigateMock).toHaveBeenCalledWith({
      to: '/workflows/skills/$skillId',
      params: { skillId: 'sk-1' },
    });
  });

  it('lists each skill with its description', async () => {
    routes({
      'agents/skills': page([SKILL]),
      'agents/tools': page([]),
      'agents/mcp-servers': page([]),
    });
    wrap(<SkillRegistryPage />);
    expect(await screen.findByText(SKILL.description)).toBeInTheDocument();
  });

  it('hides retired skills until asked, then marks them retired', async () => {
    // The walkthrough on dev listed retired skills among the active ones, unmarked.
    const retired = {
      ...SKILL,
      id: 'sk-old',
      name: 'old-skill',
      status: 'retired',
      description: 'Old.',
    };
    routes({
      'agents/skills': page([SKILL, retired]),
      'agents/tools': page([]),
      'agents/mcp-servers': page([]),
    });
    wrap(<SkillRegistryPage />);
    expect(await screen.findByText(SKILL.description)).toBeInTheDocument();
    expect(screen.queryByText('old-skill')).toBeNull();
    await userEvent.click(screen.getByText('REGISTRY.SHOW_RETIRED'));
    expect(await screen.findByText('old-skill')).toBeInTheDocument();
    expect(screen.getByText('REGISTRY.RETIRED_BADGE')).toBeInTheDocument();
  });

  it('says a skill requests no tools rather than "bound"', async () => {
    routes({
      'agents/skills': page([{ ...SKILL, requestedToolIds: [] }]),
      'agents/tools': page([]),
    });
    wrap(<SkillRegistryPage />);
    expect(await screen.findByText('REGISTRY.NO_REQUESTED_TOOLS')).toBeInTheDocument();
  });
});

describe('the skill detail page', () => {
  const detail = () =>
    routes({
      'agents/skills/sk-1': { data: SKILL },
      'agents/skills/sk-1/versions': page([VERSION]),
      'agents/tools': page([
        { id: 't-1', name: 'Search assets' },
        { id: 't-2', name: 'Get asset' },
      ]),
      'agents/skills/sk-1/versions/1/skill-md': {
        data: {
          fileName: 'SKILL.md',
          skillMd: '---\nname: clip-review\n---\nCheck.',
          references: VERSION.references,
        },
      },
      agents: page([
        {
          id: 'ag-1',
          displayName: 'Helper',
          ownerScope: 'tenant',
          status: 'active',
          defaultVersion: '1',
          systemManaged: false,
        },
      ]),
      'agents/assignments': page([]),
      'agents/mcp-servers': page([]),
    });

  it('shows the description, references, metadata and warnings, and no rename', async () => {
    detail();
    wrap(<SkillDetailPage skillId="sk-1" />);
    expect((await screen.findAllByText(SKILL.description)).length).toBeGreaterThan(0);
    expect(screen.getByText('references/rights.md')).toBeInTheDocument();
    expect(screen.getByText('Apache-2.0')).toBeInTheDocument();
    expect(screen.getByText(VERSION.warnings[0])).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'REGISTRY.RENAME' })).toBeNull();
  });

  it('publishes a version with a description and references', async () => {
    detail();
    postMock.mockResolvedValue({ data: VERSION });
    wrap(<SkillDetailPage skillId="sk-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.PUBLISH_VERSION' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByLabelText('REGISTRY.DESCRIPTION')).toHaveValue(VERSION.description);
    await userEvent.click(within(dialog).getByRole('button', { name: 'REGISTRY.PUBLISH_ACTION' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][0]).toBe('agents/skills/sk-1/versions');
    expect(postMock.mock.calls[0][1]).toEqual({
      description: VERSION.description,
      instructions: VERSION.instructions,
      references: VERSION.references,
      requestedToolIds: VERSION.requestedToolIds,
    });
  });

  it('makes a published version the default unless told not to', async () => {
    detail();
    postMock.mockResolvedValue({ data: { ...VERSION, version: '2' } });
    patchMock.mockResolvedValue({ data: { ...SKILL, defaultVersion: '2' } });
    wrap(<SkillDetailPage skillId="sk-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.PUBLISH_VERSION' }));
    const dialog = await screen.findByRole('dialog');
    const box = within(dialog).getByRole('checkbox', { name: 'REGISTRY.MAKE_DEFAULT_ON_PUBLISH' });
    expect(box).toBeChecked();
    await userEvent.click(within(dialog).getByRole('button', { name: 'REGISTRY.PUBLISH_ACTION' }));
    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    expect(patchMock.mock.calls[0]).toEqual(['agents/skills/sk-1', { defaultVersion: '2' }]);
  });

  it('leaves the default alone when the box is cleared', async () => {
    detail();
    postMock.mockResolvedValue({ data: { ...VERSION, version: '2' } });
    wrap(<SkillDetailPage skillId="sk-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.PUBLISH_VERSION' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(
      within(dialog).getByRole('checkbox', { name: 'REGISTRY.MAKE_DEFAULT_ON_PUBLISH' })
    );
    await userEvent.click(within(dialog).getByRole('button', { name: 'REGISTRY.PUBLISH_ACTION' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 50));
    expect(patchMock).not.toHaveBeenCalled();
  });

  it('says how many assistants retiring removes the skill from', async () => {
    detail();
    getMock.mockImplementation(async (url: string) => {
      if (url.startsWith('agents/assignments?itemType=skill&itemId=sk-1'))
        return page([
          { id: 'a1', agentId: 'ag-1', itemType: 'skill', itemId: 'sk-1', scope: 'tenant' },
          { id: 'a2', agentId: 'ag-2', itemType: 'skill', itemId: 'sk-1', scope: 'tenant' },
        ]);
      const table: Record<string, unknown> = {
        'agents/skills/sk-1': { data: SKILL },
        'agents/skills/sk-1/versions': page([VERSION]),
        'agents/tools': page([]),
        'agents/mcp-servers': page([]),
        agents: page([]),
      };
      const path = url.split('?')[0];
      if (path in table) return table[path];
      throw new Error(`unrouted ${url}`);
    });
    wrap(<SkillDetailPage skillId="sk-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.RETIRE' }));
    const dialog = await screen.findByRole('dialog');
    expect(
      await within(dialog).findByText('REGISTRY.RETIRE_REMOVES_ASSIGNMENTS:2')
    ).toBeInTheDocument();
  });

  it('offers only active tools, grouped by server, when publishing', async () => {
    detail();
    getMock.mockImplementation(async (url: string) => {
      const path = url.split('?')[0];
      if (path === 'agents/tools')
        return url.includes('status=all')
          ? page([
              { id: 't-1', serverId: 'medialake-api', name: 'search_assets', status: 'active' },
              { id: 't-2', serverId: 'medialake-api', name: 'get_asset', status: 'active' },
              { id: 't-old', serverId: 'srv-x', name: 'old_tool', status: 'retired' },
            ])
          : page([
              { id: 't-1', serverId: 'medialake-api', name: 'search_assets', status: 'active' },
              { id: 't-2', serverId: 'medialake-api', name: 'get_asset', status: 'active' },
            ]);
      const table: Record<string, unknown> = {
        'agents/skills/sk-1': { data: SKILL },
        'agents/skills/sk-1/versions': page([VERSION]),
        'agents/mcp-servers': page([]),
        'agents/assignments': page([]),
        agents: page([]),
      };
      if (path in table) return table[path];
      throw new Error(`unrouted ${url}`);
    });
    wrap(<SkillDetailPage skillId="sk-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.PUBLISH_VERSION' }));
    const dialog = await screen.findByRole('dialog');
    expect(
      await within(dialog).findByRole('group', { name: 'TOOLS.MEDIA_LAKE' })
    ).toBeInTheDocument();
    expect(within(dialog).queryByText('old_tool')).toBeNull();
    expect(within(dialog).getByRole('searchbox', { name: 'TOOLS.SEARCH' })).toBeInTheDocument();
  });

  it('exports the default version as SKILL.md', async () => {
    detail();
    const created: string[] = [];
    const createUrl = vi.fn(() => 'blob:skill');
    Object.assign(URL, { createObjectURL: createUrl, revokeObjectURL: vi.fn() });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement
    ) {
      created.push(this.download);
    });
    wrap(<SkillDetailPage skillId="sk-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.EXPORT' }));
    await waitFor(() => expect(click).toHaveBeenCalled());
    expect(getMock).toHaveBeenCalledWith('agents/skills/sk-1/versions/1/skill-md');
    expect(created).toContain('clip-review-SKILL.md');
    click.mockRestore();
  });

  it('assigns a tenant skill to an agent', async () => {
    detail();
    postMock.mockResolvedValue({
      data: { id: 'asg-1', agentId: 'ag-1', itemType: 'skill', itemId: 'sk-1', scope: 'tenant' },
    });
    wrap(<SkillDetailPage skillId="sk-1" />);
    await userEvent.click(await screen.findByRole('button', { name: /ASSIGN.AGENT/ }));
    await userEvent.click(await screen.findByRole('option', { name: 'Helper' }));
    await userEvent.click(screen.getByRole('button', { name: /ASSIGN.ADD/ }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][0]).toBe('agents/assignments');
    expect(postMock.mock.calls[0][1]).toEqual({
      agentId: 'ag-1',
      itemType: 'skill',
      itemId: 'sk-1',
      scope: 'tenant',
    });
  });
});

describe('missing tools on an agent', () => {
  it('names each skill tool the agent version lacks', async () => {
    routes({
      'agents/skills/sk-1': { data: SKILL },
      'agents/tools': page([
        { id: 't-1', name: 'Search assets' },
        { id: 't-2', name: 'Get asset' },
      ]),
    });
    wrap(
      <SkillToolWarnings skillRefs={[{ skillId: 'sk-1', version: '1' }]} directToolIds={['t-1']} />
    );
    expect(await screen.findByText(/DETAIL.SKILL_MISSING_TOOLS/)).toHaveTextContent('Get asset');
    expect(screen.getByText(/DETAIL.SKILL_MISSING_TOOLS/)).not.toHaveTextContent('Search assets');
  });

  it('says nothing when the agent has every tool', async () => {
    routes({
      'agents/skills/sk-1': { data: SKILL },
      'agents/tools': page([]),
      'agents/mcp-servers': page([]),
    });
    const { container } = wrap(
      <SkillToolWarnings
        skillRefs={[{ skillId: 'sk-1', version: '1' }]}
        directToolIds={['t-1', 't-2']}
      />
    );
    await waitFor(() => expect(getMock).toHaveBeenCalled());
    expect(container.textContent).toBe('');
  });
});

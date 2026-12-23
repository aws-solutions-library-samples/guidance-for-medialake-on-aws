/**
 * Spaces SDK, media: the comments panel, on made-up comments (no API is called).
 */
import type { Meta, StoryObj } from '@storybook/react';
import { CommentsPanel } from '@medialake/spaces-sdk/media';
import { StoryHost } from './StoryHost';
import { MODES } from './modes';

const meta: Meta<typeof CommentsPanel> = {
  title: 'Spaces SDK/Media/Comments',
  component: CommentsPanel,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof CommentsPanel>;

const comments = [
  {
    commentId: 'c-1',
    subject: { kind: 'asset', id: 'a-1' },
    subjectKey: 'asset:a-1',
    tenantId: 't-1',
    author: { id: 'u-1' },
    authorDisplayName: 'Alice',
    body: 'The second take is the keeper.',
    parentCommentId: null,
    depth: 0,
    mentions: [],
    edited: false,
    deleted: false,
    createdAt: '2025-06-15T10:00:00Z',
    updatedAt: '2025-06-15T10:00:00Z',
  },
];

function Demo() {
  return (
    <StoryHost
      responses={[{ match: /^GET \/v1\/assets\/a-1\/comments/, data: { items: comments } }]}
    >
      <div className="w-80">
        <CommentsPanel subjectType="asset" subjectId="a-1" />
      </div>
    </StoryHost>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };

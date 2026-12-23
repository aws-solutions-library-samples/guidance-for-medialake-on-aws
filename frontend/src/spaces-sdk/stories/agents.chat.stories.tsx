/**
 * Spaces SDK, agents: the chat panel and the Bin.
 *
 * The chat runtime is the shell's. The stories open the panel on an empty conversation list
 * and put two made-up assets in the Bin; no agent is called.
 */
import { useEffect } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import {
  AssetBinAgentTools,
  AssetBinPanel,
  BinToggleButton,
  ChatPanel,
} from '@medialake/spaces-sdk/agents';
import { useAssetBinActions } from '@/features/asset-bin';
import { useChatActions } from '@/features/chat';
import { StoryHost } from './StoryHost';
import { MODES } from './modes';

const meta: Meta<typeof ChatPanel> = {
  title: 'Spaces SDK/Agents/Chat and Bin',
  component: ChatPanel,
  subcomponents: { AssetBinPanel, BinToggleButton, AssetBinAgentTools } as never,
  tags: ['autodocs'],
  parameters: { layout: 'fullscreen' },
};
export default meta;
type Story = StoryObj<typeof ChatPanel>;

const ASSETS = [
  { id: 'a-1', name: 'interview-take-2.mp4', type: 'video' },
  { id: 'a-2', name: 'ambience.wav', type: 'audio' },
];

function Setup() {
  const chat = useChatActions();
  const bin = useAssetBinActions();
  useEffect(() => {
    chat.openChat();
    bin.openBin();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return null;
}

function Demo() {
  return (
    <StoryHost
      responses={[
        {
          match: /^GET \/v1\/agents/,
          data: { items: [], pagination: { hasMore: false, nextCursor: null } },
        },
      ]}
    >
      <Setup />
      <div className="flex min-h-[32rem] items-start gap-4 p-4">
        <div className="flex flex-col gap-2">
          {ASSETS.map((asset) => (
            <div
              key={asset.id}
              className="flex items-center gap-2 text-sm text-[var(--color-text)]"
            >
              <BinToggleButton asset={asset} />
              {asset.name}
            </div>
          ))}
        </div>
        <ChatPanel />
        <AssetBinPanel />
        {/* Renders nothing: registers the assistant's tools to add assets to the Bin and run a pipeline on it. */}
        <AssetBinAgentTools />
      </div>
    </StoryHost>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };

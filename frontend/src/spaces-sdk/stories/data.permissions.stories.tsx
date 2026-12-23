/**
 * Spaces SDK, data: permission checks and the realtime channel hook.
 * The user and the realtime frames are made up.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { Can, PermissionGate, usePermission, useRealtimeChannel } from '@medialake/spaces-sdk/data';
import { Button, Surface } from '@medialake/spaces-sdk/ui';
import { AbilityContext, createAbilityFor } from '@/authorization';
import { MODES } from './modes';

const meta: Meta = {
  title: 'Spaces SDK/Data/Permissions and realtime',
  tags: ['autodocs'],
  parameters: {
    layout: 'padded',
    docs: {
      description: {
        component:
          "`usePermission()`, `<Can>` and `<PermissionGate>` read the signed-in user's abilities. " +
          "`useRealtimeChannel(channel, { onMessage, messageTypes })` delivers frames from the shell's socket.",
      },
    },
  },
};
export default meta;
type Story = StoryObj;

const viewer = createAbilityFor({
  userId: 'u-1',
  tenantId: 't-1',
  email: 'viewer@example.com',
  roles: [],
  scopes: ['assets:read'],
});

function Checks() {
  const { can } = usePermission();
  const [frames, setFrames] = useState<string[]>([]);
  const channel = useRealtimeChannel('story:updates', {
    messageTypes: ['story.update'],
    onMessage: (frame) => setFrames((f) => [...f, String(frame.text)]),
  });
  return (
    <Surface
      variant="card"
      className="flex w-96 flex-col gap-2 p-4 text-sm text-[var(--color-text)]"
    >
      <p>Can read assets: {String(can('read', 'Asset'))}</p>
      <p>Can delete assets: {String(can('delete', 'Asset'))}</p>
      <Can I="read" a="Asset">
        <p>Shown by &lt;Can&gt;: you may read assets.</p>
      </Can>
      <PermissionGate
        action="delete"
        subject="Asset"
        showFallback
        fallback={<p>Hidden by the gate: no delete.</p>}
      >
        <p>You may delete assets.</p>
      </PermissionGate>
      <p>Realtime: {channel.status}</p>
      <Button
        size="sm"
        variant="outline"
        onPress={() =>
          window.dispatchEvent(
            new CustomEvent('theme-ws-message', {
              detail: { type: 'story.update', channel: 'story:updates', text: 'hello' },
            })
          )
        }
      >
        Send a frame
      </Button>
      <p>Frames: {frames.join(', ') || 'none'}</p>
    </Surface>
  );
}

function Demo() {
  return (
    <AbilityContext.Provider value={viewer}>
      <Checks />
    </AbilityContext.Provider>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };

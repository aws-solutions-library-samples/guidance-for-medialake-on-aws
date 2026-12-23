/**
 * Spaces SDK, ui: menus, a dialog and toasts.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { Button, Dialog, Menu, MenuItem, MenuSeparator, toast } from '@medialake/spaces-sdk/ui';
import { Toaster } from '@/shared/toast';
import { MODES } from './modes';

const meta: Meta<typeof Menu> = {
  title: 'Spaces SDK/UI/Menus and dialogs',
  component: Menu,
  subcomponents: { MenuItem, MenuSeparator, Dialog } as never,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof Menu>;

function Demo() {
  const [open, setOpen] = useState(false);
  const [last, setLast] = useState('nothing yet');
  return (
    <div className="flex flex-col items-start gap-4">
      <Menu
        aria-label="Item actions"
        onAction={(key) => setLast(String(key))}
        menuChildren={
          <>
            <MenuItem id="rename">Rename</MenuItem>
            <MenuItem id="share">Share</MenuItem>
            <MenuSeparator />
            <MenuItem id="delete" variant="danger">
              Delete
            </MenuItem>
          </>
        }
      >
        <Button variant="outline">Actions</Button>
      </Menu>
      <p className="text-sm text-[var(--color-text-secondary)]">Last action: {last}</p>
      <Button onPress={() => setOpen(true)}>Open dialog</Button>
      <Dialog isOpen={open} onClose={() => setOpen(false)} size="sm" aria-label="Example dialog">
        <h2 className="mb-2 text-base font-semibold text-[var(--color-text)]">Rename item</h2>
        <p className="mb-4 text-sm text-[var(--color-text-secondary)]">
          The dialog traps focus and closes with Escape.
        </p>
        <Button variant="primary" onPress={() => setOpen(false)}>
          Done
        </Button>
      </Dialog>
      <Button variant="ghost" onPress={() => toast.success('Saved')}>
        Show a toast
      </Button>
      <Toaster />
    </div>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };

/**
 * Spaces SDK, ui: form controls.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import {
  Checkbox,
  Input,
  Label,
  Select,
  SelectItem,
  Switch,
  TextArea,
  TextField,
} from '@medialake/spaces-sdk/ui';
import { MODES } from './modes';

const meta: Meta<typeof Input> = {
  title: 'Spaces SDK/UI/Forms',
  component: Input,
  subcomponents: { TextField, TextArea, Select, SelectItem, Checkbox, Switch, Label } as never,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof Input>;

const KINDS = [
  { id: 'video', name: 'Video' },
  { id: 'audio', name: 'Audio' },
  { id: 'image', name: 'Image' },
];

function Demo() {
  const [kind, setKind] = useState<string | null>('video');
  return (
    <form className="flex w-80 flex-col gap-3" onSubmit={(e) => e.preventDefault()}>
      <Input label="Name" placeholder="Interview, take 2" />
      <TextField aria-label="Short code">
        <Label>Short code</Label>
        <Input aria-label="Short code" placeholder="int-02" />
      </TextField>
      <TextArea label="Notes" placeholder="What is in this item?" rows={3} />
      <Select
        label="Kind"
        items={KINDS}
        selectedKey={kind}
        onSelectionChange={setKind}
        placeholder="Choose a kind"
      >
        {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
      </Select>
      <Checkbox>Keep a copy</Checkbox>
      <Switch>Notify me</Switch>
    </form>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };

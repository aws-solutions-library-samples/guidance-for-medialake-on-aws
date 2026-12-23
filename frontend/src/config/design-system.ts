/**
 * UI Component Barrel File
 *
 * This file provides re-exports of UI components — ALL sourced from
 * RAC-based primitives in @/shared/components/ui/primitives.
 *
 * @see the ui-migration-react-aria spec
 */

// Components swapped to RAC primitives

export { Button, ButtonGroup } from '@/shared/components/ui/primitives';
export type { ButtonProps, ButtonGroupProps } from '@/shared/components/ui/primitives';

export { Tooltip } from '@/shared/components/ui/primitives';

export { Menu, MenuItem, MenuSeparator } from '@/shared/components/ui/primitives';
export type { MenuProps, MenuItemProps } from '@/shared/components/ui/primitives';

// Alias: consuming files that still import `Dropdown` get the new Menu
export { Menu as Dropdown } from '@/shared/components/ui/primitives';

export { ListBox, ListBoxItem } from '@/shared/components/ui/primitives';

export { Dialog } from '@/shared/components/ui/primitives';
export type { DialogProps } from '@/shared/components/ui/primitives';

// Alias: consuming files that import `Modal` now get `Dialog`
export { Dialog as Modal } from '@/shared/components/ui/primitives';

// Alias: consuming files that import `Drawer` now get `Dialog`
export { Dialog as Drawer } from '@/shared/components/ui/primitives';

export { Select, SelectItem, ignoreCleared } from '@/shared/components/ui/primitives';
export type { SelectProps, SelectItemProps } from '@/shared/components/ui/primitives';

export { Tabs, TabList, Tab, TabPanel } from '@/shared/components/ui/primitives';

export { Switch } from '@/shared/components/ui/primitives';

export { Checkbox, CheckboxGroup } from '@/shared/components/ui/primitives';
export type { CheckboxProps, CheckboxGroupProps } from '@/shared/components/ui/primitives';

export { Radio, RadioGroup } from '@/shared/components/ui/primitives';

export { Slider } from '@/shared/components/ui/primitives';

export { Accordion, AccordionItem } from '@/shared/components/ui/primitives';

export { Input, TextArea, TextField } from '@/shared/components/ui/primitives';
export type {
  InputProps,
  TextAreaProps,
  TextFieldWrapperProps,
} from '@/shared/components/ui/primitives';

export { Form } from '@/shared/components/ui/primitives';
export type { FormProps } from '@/shared/components/ui/primitives';

export { ToggleButton, ToggleButtonGroup } from '@/shared/components/ui/primitives';
export type { ToggleButtonProps, ToggleButtonGroupProps } from '@/shared/components/ui/primitives';

export { Toolbar } from '@/shared/components/ui/primitives';

export { Meter } from '@/shared/components/ui/primitives';

export { ProgressBar } from '@/shared/components/ui/primitives';

export { Pagination } from '@/shared/components/ui/primitives';

export { Toaster, toast } from '@/shared/toast';
export type { ToasterProps } from '@/shared/toast';

// Alias: consuming files that import `Toast` now get `Toaster`
export { Toaster as Toast } from '@/shared/toast';

// --- Non-Interactive Surface Components ---

export { Surface } from '@/shared/components/ui/primitives';
export type { SurfaceProps } from '@/shared/components/ui/primitives';

// Alias: consuming files that import `Card` now get `Surface`
export { Surface as Card } from '@/shared/components/ui/primitives';

export { Badge } from '@/shared/components/ui/primitives';
export type { BadgeProps } from '@/shared/components/ui/primitives';

export { Chip } from '@/shared/components/ui/primitives';
export type { ChipProps } from '@/shared/components/ui/primitives';

export { Avatar } from '@/shared/components/ui/primitives';
export type { AvatarProps } from '@/shared/components/ui/primitives';

export { Spinner } from '@/shared/components/ui/primitives';
export type { SpinnerProps } from '@/shared/components/ui/primitives';

export { Skeleton } from '@/shared/components/ui/primitives';
export type { SkeletonProps } from '@/shared/components/ui/primitives';

export { Separator } from '@/shared/components/ui/primitives';
export type { SeparatorProps } from '@/shared/components/ui/primitives';

export { Kbd } from '@/shared/components/ui/primitives';
export type { KbdProps } from '@/shared/components/ui/primitives';

// Label & Header — swapped to primitives

export { Label } from '@/shared/components/ui/primitives';
export type { LabelProps } from '@/shared/components/ui/primitives';

export { Header } from '@/shared/components/ui/primitives';
export type { HeaderProps } from '@/shared/components/ui/primitives';

// Shell primitives (Spaces): the top bar's centre slot and the compact session row

export {
  TopBarSlot,
  TopBarSlotOutlet,
  TopBarSlotProvider,
} from '@/shared/components/ui/primitives';
export type { TopBarSlotOutletProps } from '@/shared/components/ui/primitives';

export { SessionListRow } from '@/shared/components/ui/primitives';
export type { SessionListRowProps } from '@/shared/components/ui/primitives';

export { TabStrip } from '@/shared/components/ui/primitives';
export type { TabStripItem, TabStripProps } from '@/shared/components/ui/primitives';

export { SpaceTile, TILE_ACCENTS } from '@/shared/components/ui/primitives';
export type { SpaceTileProps, TileAccent } from '@/shared/components/ui/primitives';

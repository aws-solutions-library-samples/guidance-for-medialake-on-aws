/**
 * Barrel file for UI primitive components.
 *
 * Re-exports all RAC wrapper components and Surface (non-interactive) components
 * from the primitives directory. Consuming files import from this single entry point.
 */

// Interactive RAC Wrappers

export { Button, ButtonGroup } from './Button';
export type { ButtonProps, ButtonGroupProps } from './Button';

export { Dialog } from './Dialog';
export type { DialogProps, DialogSize, DialogPlacement } from './Dialog';

export { Select, SelectItem } from './Select';
export { ControlSizeProvider } from './controlSize';
export { useControlSize, type ControlSize } from './controlSizeContext';
export { ignoreCleared } from './select-utils';

export { ComboBox, ComboBoxItem } from './ComboBox';
export type { ComboBoxProps, ComboBoxItemProps } from './ComboBox';
export type { SelectProps, SelectItemProps } from './Select';

export { Tooltip } from './Tooltip';
/**
 * Makes a non-RAC element a tooltip trigger. Needed to explain a DISABLED control: a
 * disabled button takes no hover or focus, so the tooltip hangs off a focusable wrapper.
 */
export { Focusable } from 'react-aria-components';
export type { TooltipProps } from './Tooltip';

export { Popover } from './Popover';
export type { PopoverProps } from './Popover';

export { Menu, MenuItem, MenuSeparator } from './Menu';
export type { MenuProps, MenuItemProps } from './Menu';

export { Tabs, TabList, Tab, TabPanel } from './Tabs';
export type { TabsProps, TabListProps, TabProps, TabPanelProps, TabsVariant } from './Tabs';

export { Switch } from './Switch';

export { Checkbox, CheckboxGroup } from './Checkbox';
export type { CheckboxProps, CheckboxGroupProps } from './Checkbox';

export { Radio, RadioGroup } from './Radio';

export { SegmentedGroup, Segment } from './SegmentedGroup';
export type { SegmentedGroupProps, SegmentProps } from './SegmentedGroup';

export { Slider } from './Slider';

export { Accordion, AccordionItem } from './Accordion';
export type { AccordionProps, AccordionItemProps, AccordionVariant } from './Accordion';

export { NumberField, Stepper } from './NumberField';
export type { NumberFieldProps, StepperProps } from './NumberField';

export { Input, TextArea, TextField } from './Input';
export type { InputProps, TextAreaProps, TextFieldWrapperProps } from './Input';

export { DateTimePicker } from './DateTimePicker';
export type { DateTimePickerProps } from './DateTimePicker';

export { Form } from './Form';
export type { FormProps } from './Form';

export { ToggleButton, ToggleButtonGroup } from './ToggleButton';
export type { ToggleButtonProps, ToggleButtonGroupProps } from './ToggleButton';

export { Toolbar } from './Toolbar';

export { Meter } from './Meter';

export { ProgressBar } from './ProgressBar';

export { Pagination } from './Pagination';

export { ListBox, ListBoxItem } from './ListBox';

export { Toaster, toast } from './Toast';
export type { ToasterProps } from './Toast';

// Non-Interactive Surface Components

export { Surface } from './Surface';
export type { SurfaceProps } from './Surface';

export { Breadcrumbs } from './Breadcrumbs';
export type { BreadcrumbsProps, BreadcrumbItem } from './Breadcrumbs';
export { Badge } from './Badge';
export type { BadgeProps, BadgeVariant } from './Badge';

export { Chip } from './Chip';
export type { ChipProps, ChipVariant } from './Chip';

export { StatusChip } from './StatusChip';
export type { StatusChipProps, StatusChipKind } from './StatusChip';

export { FieldBox, FieldBoxStack } from './FieldBox';
export type { FieldBoxProps, FieldBoxStatus } from './FieldBox';

export { ClampedText } from './ClampedText';
export type { ClampedTextProps } from './ClampedText';

export { StickyFooter } from './StickyFooter';
export type { StickyFooterProps } from './StickyFooter';

export { Avatar } from './Avatar';
export type { AvatarProps, AvatarSize } from './Avatar';

export { Spinner } from './Spinner';
export type { SpinnerProps, SpinnerSize } from './Spinner';

export { Skeleton } from './Skeleton';
export type { SkeletonProps, SkeletonVariant } from './Skeleton';

export { Separator } from './Separator';
export type { SeparatorProps } from './Separator';

export { Kbd } from './Kbd';
export type { KbdProps } from './Kbd';

export { Label } from './Label';
export type { LabelProps } from './Label';

export { Header } from './Header';
export type { HeaderProps } from './Header';

export { TopBarSlot, TopBarSlotOutlet, TopBarSlotProvider } from './TopBarSlot';
export type { TopBarSlotOutletProps } from './TopBarSlot';

export { SessionListRow } from './SessionListRow';
export type { SessionListRowProps } from './SessionListRow';

export { TabStrip } from './TabStrip';
export type { TabStripItem, TabStripProps } from './TabStrip';

export { SpaceTile, TILE_ACCENTS } from './SpaceTile';
export type { SpaceTileProps, TileAccent } from './SpaceTile';

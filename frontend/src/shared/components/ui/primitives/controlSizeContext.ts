/**
 * The default size of the form controls inside a region (Input, Select, ComboBox,
 * NumberField). A control's own `size` prop still wins. The node settings panel sets
 * `sm` so every field it renders, through whatever component, is the dense size.
 */
import { createContext, useContext } from 'react';

export type ControlSize = 'sm' | 'md';

export const ControlSizeContext = createContext<ControlSize>('md');

/** The size a control takes when it is not given one. */
export function useControlSize(): ControlSize {
  return useContext(ControlSizeContext);
}

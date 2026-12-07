/**
 * Data Grid — controller context.
 */

import { createContext, useContext } from 'react';
import type { DataGridController } from './types';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export const DataGridContext = createContext<DataGridController<any> | null>(null);

export function useDataGridContext<TRow>(): DataGridController<TRow> {
  const ctx = useContext(DataGridContext);
  if (!ctx) {
    throw new Error('useDataGridContext must be used within <DataGrid>');
  }
  return ctx as DataGridController<TRow>;
}

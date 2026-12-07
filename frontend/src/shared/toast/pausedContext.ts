/**
 * Region-paused context.
 *
 * True while the toast region is hovered or focused. React Aria pauses the
 * dismissal timer under those conditions; this mirrors that signal to the
 * visual lifetime-progress bar so the two stay in lockstep. Lives in its own
 * module to avoid a Toaster ↔ ToastCard import cycle.
 */
import { createContext, useContext } from 'react';

export const ToastPausedContext = createContext(false);
export const useToastPaused = () => useContext(ToastPausedContext);

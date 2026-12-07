/**
 * Barrel for app-level feedback primitives (imperative dialogs).
 */

export { confirm, prompt } from './confirmController';
export type { ConfirmOptions, PromptOptions } from './confirmController';
export { ConfirmHost } from './ConfirmHost';
export type { ConfirmTone } from './confirmStore';

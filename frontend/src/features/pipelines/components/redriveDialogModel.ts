/**
 * redriveDialogModel — pure re-drive/abort dialog logic.
 *
 * Framework-free so the dialog behaviour is unit-testable without rendering:
 * which modes the radio-cards offer + disabled reasons (8.4), the Re-run
 * definition-picker reveal + warnings (8.2/8.4), and the bulk pre-flight summary
 * (8.5). Mirrors the backend domain.redrive rules so the UI affords exactly what
 * the server permits (server still enforces).
 */

import type { Execution, ExecutionStatus } from '../types';

export const SFN_REDRIVE_WINDOW_DAYS = 14;
export const MAX_BULK = 100;

export type RedriveMode = 'resume' | 'rerun';
export type DefinitionChoice = 'as_ran' | 'current';

const REDRIVE_ELIGIBLE: ExecutionStatus[] = ['succeeded', 'failed', 'timed_out', 'aborted'];
const RESUME_ELIGIBLE: ExecutionStatus[] = ['failed', 'timed_out', 'aborted'];

export interface RadioCard {
  mode: RedriveMode;
  enabled: boolean;
  /** i18n key for the disabled reason (tied via aria-describedby). */
  disabledReasonKey?: string;
  /** Consequence text key (Resume mutates same run / Re-run creates new). */
  consequenceKey: string;
}

export function withinRedriveWindow(ageMs: number): boolean {
  return ageMs <= SFN_REDRIVE_WINDOW_DAYS * 24 * 60 * 60 * 1000;
}

/** Radio-cards for the re-drive dialog (8.4): Resume (disabled+reason when
 * outside window / not resume-eligible) and Re-run (always for terminal). */
export function redriveRadioCards(status: ExecutionStatus, ageMs: number): RadioCard[] {
  const resumeEligible = RESUME_ELIGIBLE.includes(status) && withinRedriveWindow(ageMs);
  let resumeReason: string | undefined;
  if (!RESUME_ELIGIBLE.includes(status)) {
    resumeReason = 'PIPELINES.EXECUTIONS.REDRIVE.RESUME_NOT_ELIGIBLE';
  } else if (!withinRedriveWindow(ageMs)) {
    resumeReason = 'PIPELINES.EXECUTIONS.REDRIVE.RESUME_OUT_OF_WINDOW';
  }
  return [
    {
      mode: 'resume',
      enabled: resumeEligible,
      disabledReasonKey: resumeEligible ? undefined : resumeReason,
      consequenceKey: 'PIPELINES.EXECUTIONS.REDRIVE.RESUME_CONSEQUENCE',
    },
    {
      mode: 'rerun',
      enabled: true,
      consequenceKey: 'PIPELINES.EXECUTIONS.REDRIVE.RERUN_CONSEQUENCE',
    },
  ];
}

export interface RerunOptions {
  /** Definition picker (as-ran vs current) is shown only on Re-run select. */
  showDefinitionPicker: boolean;
  /** Diff warning when as-ran and current versions differ. */
  showDiffWarning: boolean;
  /** Succeeded-run caution (duplicate/overwrite outputs). */
  showSucceededCaution: boolean;
}

export function rerunOptions(
  status: ExecutionStatus,
  asRanVersion: number | undefined,
  currentVersion: number | undefined
): RerunOptions {
  return {
    showDefinitionPicker: true,
    showDiffWarning:
      asRanVersion != null && currentVersion != null && asRanVersion !== currentVersion,
    showSucceededCaution: status === 'succeeded',
  };
}

// --- 8.5 Bulk pre-flight ------------------------------------------------------

export interface BulkPreflight {
  eligible: Execution[];
  skipped: { execution: Execution; reasonKey: string }[];
  /** Grouped skip reasons for the summary ("N eligible · M skipped"). */
  skipGroups: Record<string, number>;
}

export function bulkPreflight(selected: Execution[]): BulkPreflight {
  const eligible: Execution[] = [];
  const skipped: { execution: Execution; reasonKey: string }[] = [];
  for (const ex of selected) {
    let reason: string | null = null;
    if (!REDRIVE_ELIGIBLE.includes(ex.status)) {
      reason = 'PIPELINES.EXECUTIONS.REDRIVE.SKIP_NOT_TERMINAL';
    } else if (eligible.length >= MAX_BULK) {
      reason = 'PIPELINES.EXECUTIONS.REDRIVE.SKIP_CAP';
    }
    if (reason) skipped.push({ execution: ex, reasonKey: reason });
    else eligible.push(ex);
  }
  const skipGroups: Record<string, number> = {};
  for (const s of skipped) skipGroups[s.reasonKey] = (skipGroups[s.reasonKey] ?? 0) + 1;
  return { eligible, skipped, skipGroups };
}

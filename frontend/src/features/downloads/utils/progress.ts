import type { DownloadJob } from '../types';

/**
 * Overall progress of a zip job, 0–100, or null when there is nothing to measure.
 *
 * The CRC pass (the only one that reads every byte) is the first half and part
 * assembly the second, so the bar never runs backwards between the two.
 */
export function jobProgress(job: DownloadJob): number | null {
  // Rendering segment clips is its own stage: measured by clips settled.
  if (job.state === 'rendering' && job.renderTotal) {
    const settled = (job.renderDone ?? 0) + (job.renderFailed ?? 0);
    return Math.round((settled / job.renderTotal) * 100);
  }
  if (job.state === 'hashing' && job.crcTotal)
    return Math.round(((job.crcDone ?? 0) / job.crcTotal) * 50);
  if (job.state === 'assembling' && job.partsTotal) {
    return 50 + Math.round(((job.partsDone ?? 0) / job.partsTotal) * 50);
  }
  return null;
}

/**
 * The hardware a serving container reports in its `result.json` (`hardware`), used to tell
 * which instance type of a pooled endpoint ran a job. Optional: images that predate the
 * block, and runtimes that do not write it, report nothing.
 */

export interface ReportedHardware {
    gpuName?: string;
    /** GPUs the instance has, as torch sees them (all of them, not only the ones used). */
    gpuCount: number;
    /** Memory of one GPU, in bytes, as torch reports it (a little under the marketing size). */
    gpuMemoryBytes: number;
    hostMemoryBytes: number;
}

/** The `hardware` block of a result, or undefined when absent or malformed (never throws). */
export function parseReportedHardware(raw: unknown): ReportedHardware | undefined {
    if (typeof raw !== 'object' || raw === null) return undefined;
    const h = raw as Record<string, unknown>;
    const count = h.gpuCount;
    const gpuMemory = h.gpuMemoryBytes;
    const host = h.hostMemoryBytes;
    if (
        typeof count !== 'number' ||
        !Number.isInteger(count) ||
        count < 0 ||
        typeof gpuMemory !== 'number' ||
        !(gpuMemory >= 0) ||
        typeof host !== 'number' ||
        !(host >= 0)
    ) {
        return undefined;
    }
    return {
        ...(typeof h.gpuName === 'string' && h.gpuName ? { gpuName: h.gpuName } : {}),
        gpuCount: count,
        gpuMemoryBytes: gpuMemory,
        hostMemoryBytes: host,
    };
}

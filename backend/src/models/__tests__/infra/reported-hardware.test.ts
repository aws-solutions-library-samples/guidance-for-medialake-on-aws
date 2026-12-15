import { describe, expect, it } from 'vitest';

import { parseReportedHardware } from '../../infra/reported-hardware.js';

describe('parseReportedHardware', () => {
    it('reads a well-formed block', () => {
        expect(
            parseReportedHardware({
                gpuName: 'NVIDIA L4',
                gpuCount: 1,
                gpuMemoryBytes: 23_000_000_000,
                hostMemoryBytes: 32_000_000_000,
                extra: 'ignored',
            }),
        ).toEqual({
            gpuName: 'NVIDIA L4',
            gpuCount: 1,
            gpuMemoryBytes: 23_000_000_000,
            hostMemoryBytes: 32_000_000_000,
        });
    });

    it('treats a null gpuName as absent', () => {
        expect(
            parseReportedHardware({
                gpuName: null,
                gpuCount: 0,
                gpuMemoryBytes: 0,
                hostMemoryBytes: 1,
            }),
        ).toEqual({ gpuCount: 0, gpuMemoryBytes: 0, hostMemoryBytes: 1 });
    });

    it.each([
        undefined,
        null,
        'x',
        {},
        { gpuCount: 1.5, gpuMemoryBytes: 1, hostMemoryBytes: 1 },
        { gpuCount: 1, gpuMemoryBytes: '1', hostMemoryBytes: 1 },
        { gpuCount: -1, gpuMemoryBytes: 1, hostMemoryBytes: 1 },
    ])('ignores %j', (raw) => {
        expect(parseReportedHardware(raw)).toBeUndefined();
    });
});

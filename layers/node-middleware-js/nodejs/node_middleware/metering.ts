/**
 * Metered-unit collection for the JS node middleware.
 *
 * A direct port of the Python `medialake_node_core/metering.py` — one
 * contract, two runtimes. Read that module's docstring for the full
 * reasoning; the short version:
 *
 * The middleware records METERED UNITS, never dollars. Units are facts that
 * belong on the immutable step row ("this run consumed 4.2 GB-seconds"),
 * while prices are versioned policy applied on the read path against a named
 * price book. Nothing here computes money.
 *
 * Two provenances are tracked because they are not equally trustworthy:
 *
 * - `measured` — the middleware timed or counted it itself. The Lambda
 *   compute meter is measured: it derives from the handler's own wall clock,
 *   which is close to but NOT the platform's billed duration (that includes
 *   INIT and is only ever disclosed in the REPORT line a function cannot
 *   read about itself).
 * - `reported` — a node read the real number out of a service response
 *   (Bedrock token counts, MediaConvert output duration). Authoritative.
 *
 * The wire contract (`contracts/events/node-run-completed.schema.json`)
 * requires `quantity` to be strictly greater than zero, which is why a
 * non-positive quantity is dropped rather than recorded: a zero line reads as
 * "this service was used and cost nothing", a different and false claim.
 */

/** Service + unit tokens for the compute meter every Lambda-backed node emits. */
export const LAMBDA_SERVICE = "aws-lambda";
export const LAMBDA_GB_SECOND = "gb-second";
export const LAMBDA_REQUEST = "request";

/** Provenance of a metered quantity. */
export type MeterSource = "measured" | "reported";

const MEASURED: MeterSource = "measured";
const REPORTED: MeterSource = "reported";

/** Wire form of one metered unit, per the NodeRunCompleted schema. */
export interface MeteredUnitWire {
    service: string;
    unit: string;
    quantity: number;
    source: MeterSource;
    /** Omitted entirely when absent — never serialised as null. */
    resource?: string;
}

/**
 * One quantity of one billable unit consumed by a step.
 *
 * `resource` is an optional sub-identity the price may depend on (e.g. a
 * Bedrock model id). Two records of the same service+unit for DIFFERENT
 * resources must not be summed, because they may not cost the same per unit —
 * hence it participates in the aggregation key.
 */
export class MeteredUnit {
    readonly service: string;
    readonly unit: string;
    readonly quantity: number;
    readonly resource: string | null;
    readonly source: MeterSource;

    constructor(opts: {
        service: string;
        unit: string;
        quantity: number;
        resource?: string | null;
        source?: MeterSource;
    }) {
        this.service = opts.service;
        this.unit = opts.unit;
        this.quantity = opts.quantity;
        this.resource = opts.resource ?? null;
        this.source = opts.source ?? REPORTED;
    }

    /** Aggregation key — service, unit and resource, but NOT quantity. */
    key(): string {
        return JSON.stringify([this.service, this.unit, this.resource]);
    }

    /** Wire form. `resource` is omitted when absent rather than null. */
    toWire(): MeteredUnitWire {
        const record: MeteredUnitWire = {
            service: this.service,
            unit: this.unit,
            quantity: this.quantity,
            source: this.source,
        };
        if (this.resource) record.resource = this.resource;
        return record;
    }
}

/** Minimal logger surface — anything with a `warn`/`warning` method. */
export interface MeterLogger {
    warn?(message: string): void;
    warning?(message: string): void;
}

/**
 * Collects the units a node consumed. Exposed to handlers as `ctx.cost`.
 *
 * A handler records what a service told it:
 *
 * ```typescript
 * const response = await bedrock.invokeModel(...);
 * ctx.cost.record("bedrock", "input-token", usage.inputTokens, { resource: modelId });
 * ctx.cost.record("bedrock", "output-token", usage.outputTokens, { resource: modelId });
 * ```
 *
 * Records aggregate by (service, unit, resource) so a node that calls a
 * service in a loop produces one line rather than a thousand. Recording is
 * best-effort and never throws: a metering bug must not fail a step that did
 * its actual job.
 */
export class CostMeter {
    private readonly records = new Map<string, MeteredUnit>();
    private readonly logger?: MeterLogger;

    constructor(logger?: MeterLogger) {
        this.logger = logger;
    }

    /**
     * Record consumption of `quantity` of `unit` from `service`.
     *
     * Silently ignores a non-positive, NaN or non-numeric quantity and a
     * blank service/unit — those describe nothing.
     */
    record(
        service: string,
        unit: string,
        quantity: number,
        opts: { resource?: string | null; source?: MeterSource } = {},
    ): void {
        if (!service || !unit) {
            this.warn("metering record dropped: service and unit are required");
            return;
        }
        const amount = typeof quantity === "number" ? quantity : Number(quantity);
        if (!Number.isFinite(amount)) {
            this.warn("metering record dropped: quantity is not a finite number");
            return;
        }
        if (amount <= 0) return;

        const incoming = new MeteredUnit({
            service,
            unit,
            quantity: amount,
            resource: opts.resource ?? null,
            source: opts.source ?? REPORTED,
        });
        const key = incoming.key();
        const existing = this.records.get(key);
        if (existing === undefined) {
            this.records.set(key, incoming);
            return;
        }
        // Same service+unit+resource: sum. Provenance is preserved from the
        // existing record — a reported number stays reported.
        this.records.set(
            key,
            new MeteredUnit({
                service: existing.service,
                unit: existing.unit,
                quantity: existing.quantity + amount,
                resource: existing.resource,
                source: existing.source,
            }),
        );
    }

    /** Record a unit the middleware observed rather than a service reported. */
    recordMeasured(
        service: string,
        unit: string,
        quantity: number,
        opts: { resource?: string | null } = {},
    ): void {
        this.record(service, unit, quantity, { ...opts, source: MEASURED });
    }

    /** Every recorded unit, in insertion order. */
    all(): MeteredUnit[] {
        return [...this.records.values()];
    }

    /** Wire form for the NodeRun event. Empty array when nothing was metered. */
    toWire(): MeteredUnitWire[] {
        return this.all().map((record) => record.toWire());
    }

    private warn(message: string): void {
        if (this.logger === undefined) return;
        try {
            if (typeof this.logger.warn === "function") this.logger.warn(message);
            else if (typeof this.logger.warning === "function") this.logger.warning(message);
        } catch {
            // logging must never break metering
        }
    }
}

/**
 * Compute meters for one Lambda invocation.
 *
 * `durationMs` is the HANDLER's measured wall time, not the platform's billed
 * duration, so this under-reports a cold start — and it is marked `measured`
 * to say so. Being slightly low and honest about the basis beats a
 * precise-looking number derived from a guess at initialisation overhead.
 *
 * Returns an empty array for a non-positive duration or memory: inventing a
 * zero would claim the step was free.
 */
export function lambdaComputeMeters(durationMs: number, memoryMb: number): MeteredUnit[] {
    if (!Number.isFinite(durationMs) || !Number.isFinite(memoryMb)) return [];
    if (durationMs <= 0 || memoryMb <= 0) return [];
    const gbSeconds = (memoryMb / 1024) * (durationMs / 1000);
    return [
        new MeteredUnit({
            service: LAMBDA_SERVICE,
            unit: LAMBDA_GB_SECOND,
            quantity: gbSeconds,
            source: MEASURED,
        }),
        new MeteredUnit({
            service: LAMBDA_SERVICE,
            unit: LAMBDA_REQUEST,
            quantity: 1,
            source: MEASURED,
        }),
    ];
}

/**
 * Configured memory for this function, from the reserved Lambda env var.
 *
 * Returns 0 when absent (non-Lambda runtime), which suppresses the compute
 * meter entirely — a fabricated default memory size would produce a
 * confidently wrong GB-second figure.
 */
export function lambdaMemoryLimitMb(): number {
    const raw = process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
    const parsed = Number.parseInt(raw ?? "", 10);
    return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
}

/**
 * Everything a run consumed: node-reported units first, then compute.
 *
 * Compute is added HERE rather than by the handler because the handler cannot
 * know its own duration, and because a node author forgetting to meter
 * compute would silently make their step look free.
 */
export function collectMeteredUnits(
    meter: CostMeter | undefined,
    durationMs: number,
): MeteredUnitWire[] {
    const units: MeteredUnitWire[] = [];
    if (meter !== undefined) {
        try {
            units.push(...meter.toWire());
        } catch {
            // metering must never fail a run
        }
    }
    for (const compute of lambdaComputeMeters(durationMs, lambdaMemoryLimitMb())) {
        units.push(compute.toWire());
    }
    return units;
}

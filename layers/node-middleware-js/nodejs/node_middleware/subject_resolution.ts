/**
 * Resolve the run's subject per the node's declared `consumes` contract — peer of
 * the Python decorator's `_resolve_declared_subject`.
 *
 * `consumes.subject`:
 * - `none` (or no `consumes`): nothing is resolved; `ctx.subject` stays null.
 * - `required`: the node cannot run without one. No subject on the run, more
 *   than one, or a refusal from the Asset Service fails the run.
 * - `optional`: the subject when it can be had, else null and the node uses its
 *   own source.
 *
 * A node that declares `required` and reaches its handler is GUARANTEED a
 * non-null `ctx.subject`.
 */

import type { ResolvedSubject } from "./assets.ts";
import type { NodeContext, SfnContextBlock } from "./node_context.ts";

/** A node declared it consumes a subject and the subject could not be produced. */
export class SubjectResolutionError extends Error {
    constructor(message: string, options?: { cause?: unknown }) {
        super(message, options);
        this.name = "SubjectResolutionError";
    }
}

/** The representation pin on the run's subject for `assetId`, if a valid one exists. */
/**
 * Set the run's source version pin on the accessor for every node with one subject,
 * not only one that declares a subject: a node that
 * resolves the source itself or registers a derivative then reads and records the
 * version the run was started for. `consumes.pin: false` opts out.
 */
export function applyRunSourcePin(ctx: NodeContext, block: SfnContextBlock): void {
    if (ctx.subject_asset_ids.length !== 1) return;
    const consumes = block.consumes;
    const declared =
        consumes && typeof consumes === "object" && !Array.isArray(consumes)
            ? (consumes as Record<string, unknown>)
            : {};
    if (declared.pin === false) return;
    const assetId = ctx.subject_asset_ids[0];
    const pin = pinOf(ctx, assetId);
    if (!pin) return;
    ctx.assets.sourcePin = pin;
    ctx.assets.sourcePinAssetId = assetId;
}

function pinOf(
    ctx: NodeContext,
    assetId: string,
): { representationId: string; versionId: string } | null {
    const input = (ctx.subject_inputs ?? []).find((s) => String(s.assetId ?? "") === assetId);
    const metadata = input?.metadata as Record<string, unknown> | undefined;
    const rep = metadata?.representation as Record<string, unknown> | undefined;
    const versionId = typeof rep?.versionId === "string" ? rep.versionId.trim() : "";
    if (!rep?.representationId || !versionId) return null;
    return { representationId: String(rep.representationId), versionId };
}

export async function resolveDeclaredSubject(
    ctx: NodeContext,
    block: SfnContextBlock,
): Promise<ResolvedSubject | null> {
    const consumes = block.consumes;
    if (consumes === null || typeof consumes !== "object" || Array.isArray(consumes)) return null;
    const declared = consumes as Record<string, unknown>;
    const mode = String(declared.subject ?? "none");
    if (mode === "none") return null;
    const required = mode === "required";
    const who = `Node '${ctx.node_id}' (instance '${ctx.instance_id}')`;

    if (ctx.subject_asset_ids.length === 0) {
        if (!required) return null;
        throw new SubjectResolutionError(
            `${who} declares consumes.subject='${mode}' but this execution has no subject asset. ` +
                "The trigger that started it supplied no asset reference — check the trigger's envelope.",
        );
    }
    // A declaring node consumes exactly ONE subject. Resolving [0] and dropping
    // the rest would process one asset and report success for all of them.
    if (ctx.subject_asset_ids.length > 1) {
        throw new SubjectResolutionError(
            `${who} declares consumes.subject='${mode}', which consumes ONE subject, but this ` +
                `execution carries ${ctx.subject_asset_ids.length}: ${ctx.subject_asset_ids.join(", ")}. ` +
                "Refusing rather than silently processing only the first. Start one execution per " +
                "asset (a run group does this) instead of passing 'assetIds' to a single run.",
        );
    }

    const assetId = ctx.subject_asset_ids[0];
    const accepts = (Array.isArray(declared.accepts) ? declared.accepts : [])
        .filter(Boolean)
        .map(String);
    const components = String(declared.components ?? "primary") as "primary" | "all";
    let constraints =
        declared.constraints && typeof declared.constraints === "object"
            ? (declared.constraints as Record<string, unknown>)
            : undefined;
    // Read the source version the run was started for (or the
    // derivative made from it). `consumes.pin: false` opts out.
    const sourcePin = declared.pin === false ? null : pinOf(ctx, assetId);
    if (sourcePin) constraints = { ...(constraints ?? {}), sourcePin };
    try {
        const resolved = await ctx.assets.resolveSubject(assetId, { accepts, components, constraints });
        if (sourcePin) {
            resolved.sourcePin = sourcePin;
            ctx.assets.sourcePin = sourcePin;
            ctx.assets.sourcePinAssetId = assetId;
        }
        return resolved;
    } catch (err) {
        const reason = err instanceof Error ? `${err.name}: ${err.message}` : String(err);
        if (!required) {
            ctx.logger.info("Optional subject not resolved; the node has another source", {
                asset_id: assetId,
                accepts,
                reason,
            });
            return null;
        }
        throw new SubjectResolutionError(
            `${who} could not resolve its declared subject: asset '${assetId}', ` +
                `accepts=${JSON.stringify(accepts.length ? accepts : ["<any>"])}, ` +
                `components='${components}' — ${reason}`,
            { cause: err },
        );
    }
}

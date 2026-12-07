/**
 * Self-hosted vision models in the catalog.
 *
 * A row per installed `vision` Model on `lambda-container` (the `onnx-vision-lambda`
 * profile), under the `internal` provider and keyed by its stable `providerModelId`. Image
 * in, labels out, and a `vision` spec whose presence IS the capability
 * (`deriveCapabilities`), as `decision` is for the Decider: labels and boxes are no
 * modality any provider lists. `POST /models/vision` serves it over `internal-lambda`.
 *
 */

import { Logger } from "@aws-lambda-powertools/logger";

import { SingleHomeRouteChooser } from "../../application/route-chooser.js";
import type { ProviderModel, VisionSpec } from "../../domain/models.js";
import {
  billingFromTarget,
  type InternalBilling,
} from "../../infra/compute-pricing.js";
import type {
  HomeCatalogRow,
  RuntimeDescriptorClient,
} from "../../infra/runtime-descriptors.js";
import { runtimeDescriptors } from "../../infra/runtime-descriptors.js";

const logger = new Logger({ serviceName: "catalog-sync-internal-vision" });
const chooser = new SingleHomeRouteChooser();
const TASKS = new Set(["image-classification", "object-detection"]);

export interface VisionCatalogEntry {
  modelId: string;
  displayName?: string;
  version: string;
  vision: VisionSpec;
  /** The routable home Deployment's billing facts (Lambda memory); absent until ready. */
  billing?: InternalBilling;
}

/** The entry, or null when the row is not a vision model on lambda-container with a task. */
export function visionEntryFromRuntime(
  row: HomeCatalogRow,
): VisionCatalogEntry | null {
  const descriptor = row.model.descriptor;
  if (!descriptor || descriptor.capability !== "vision") return null;
  if (!row.homeDeployments.some((d) => d.driverId === "lambda-container"))
    return null;
  const contract = descriptor.catalog.vision ?? {};
  const task = contract.task;
  const numLabels = contract.num_labels;
  if (
    typeof task !== "string" ||
    !TASKS.has(task) ||
    typeof numLabels !== "number" ||
    numLabels <= 0
  ) {
    logger.warn("Runtime vision model declares no usable task; not published", {
      providerModelId: row.providerModelId,
    });
    return null;
  }
  const [routable] = chooser.candidates({
    view: { model: row.model, deployments: row.homeDeployments },
    idempotencyKey: "catalog-sync",
    attempt: 0,
  });
  const billing = routable?.targetDescriptor
    ? billingFromTarget(routable.targetDescriptor)
    : undefined;
  return {
    modelId: row.providerModelId,
    ...(descriptor.catalog.displayName
      ? { displayName: descriptor.catalog.displayName }
      : {}),
    version: row.model.desiredVersion,
    vision: {
      task: task as VisionSpec["task"],
      numLabels,
      modelVersion: row.model.desiredVersion,
    },
    ...(billing ? { billing } : {}),
  };
}

export function visionEntriesFromRuntime(
  rows: readonly HomeCatalogRow[],
): VisionCatalogEntry[] {
  return rows
    .map(visionEntryFromRuntime)
    .filter((e): e is VisionCatalogEntry => e !== null);
}

/** Empty without a runtime table; a read failure THROWS so an outage withdraws nothing. */
export async function loadRuntimeVisionEntries(
  client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<VisionCatalogEntry[]> {
  if (!client) return [];
  return visionEntriesFromRuntime(await client.listHomeCatalog());
}

export function syncInternalVisionModels(
  tenantId: string,
  entries: readonly VisionCatalogEntry[],
): ProviderModel[] {
  if (entries.length === 0) return [];
  const now = new Date().toISOString();
  logger.info("Seeding internal vision catalog", {
    count: entries.length,
    modelIds: entries.map((e) => e.modelId),
  });
  return entries.map((entry) => ({
    providerId: "internal",
    tenantId,
    providerModelId: entry.modelId,
    modelName: entry.displayName ?? entry.modelId,
    providerName: "Media Lake (Self-hosted)",
    region: "",
    inputModalities: ["image"],
    outputModalities: ["labels"],
    responseStreamingSupported: false,
    inferenceTypesSupported: ["ON_DEMAND"],
    status: "active",
    lastSyncedAt: now,
    transport: "internal-lambda",
    vision: entry.vision,
  }));
}

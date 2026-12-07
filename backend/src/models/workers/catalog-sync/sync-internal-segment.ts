/**
 * Self-hosted segmentation models in the catalog (SAM 2 and SAM 3 on the `sam-async` profile).
 *
 * A row per installed `segment` Model on `sagemaker-async`, under the `internal` provider and
 * keyed by its stable `providerModelId`. Image and text in, masks out, and a `segmentation`
 * spec whose presence IS the capability (`deriveCapabilities`), as `vision` is for the ONNX
 * vision models: a mask per instance is no modality any provider lists. `POST /models/segment`
 * serves it as a job (`runtime-segment.ts`), priced on compute seconds at the instance's rate.
 */

import { Logger } from "@aws-lambda-powertools/logger";

import type { ProviderModel, SegmentationSpec } from "../../domain/models.js";
import { SAM_ASYNC_PROFILE } from "../../infra/profiles/sam-async.js";
import type {
  HomeCatalogRow,
  RuntimeDescriptorClient,
} from "../../infra/runtime-descriptors.js";
import { runtimeDescriptors } from "../../infra/runtime-descriptors.js";
import {
  selfHostedEntryFromRuntime,
  type ImageCatalogEntry,
} from "./sync-internal-image.js";

const logger = new Logger({ serviceName: "catalog-sync-internal-segment" });

export interface SegmentCatalogEntry extends ImageCatalogEntry {
  segmentation: SegmentationSpec;
}

/** The entry, or null when the row is not a sam-async model with a segmentation contract. */
export function segmentEntryFromRuntime(
  row: HomeCatalogRow,
): SegmentCatalogEntry | null {
  const descriptor = row.model.descriptor;
  if (!descriptor || descriptor.catalog.source?.profile !== SAM_ASYNC_PROFILE)
    return null;
  const entry = selfHostedEntryFromRuntime(row, "segment");
  if (!entry) return null;
  const contract = descriptor.catalog.segmentation ?? {};
  const kinds = new Set(["text", "box", "point", "auto"]);
  const prompts = Array.isArray(contract.prompts)
    ? contract.prompts.filter((p): p is SegmentationSpec["prompts"][number] =>
        kinds.has(p),
      )
    : [];
  const family = contract.family;
  const maxInstances = contract.max_instances;
  if (
    contract.task !== "image-segmentation" ||
    (family !== "sam2" && family !== "sam3") ||
    prompts.length === 0 ||
    typeof maxInstances !== "number" ||
    !Number.isInteger(maxInstances) ||
    maxInstances <= 0
  ) {
    logger.warn(
      "Runtime segmentation model declares no usable contract; not published",
      {
        providerModelId: row.providerModelId,
      },
    );
    return null;
  }
  return {
    ...entry,
    segmentation: {
      task: "image-segmentation",
      family,
      prompts,
      maxInstances,
      modelVersion: row.model.desiredVersion,
    },
  };
}

export function segmentEntriesFromRuntime(
  rows: readonly HomeCatalogRow[],
): SegmentCatalogEntry[] {
  return rows
    .map(segmentEntryFromRuntime)
    .filter((e): e is SegmentCatalogEntry => e !== null);
}

/** Empty without a runtime table; a read failure THROWS so an outage withdraws nothing. */
export async function loadRuntimeSegmentEntries(
  client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<SegmentCatalogEntry[]> {
  if (!client) return [];
  return segmentEntriesFromRuntime(await client.listHomeCatalog());
}

export function syncInternalSegmentModels(
  tenantId: string,
  entries: readonly SegmentCatalogEntry[],
): ProviderModel[] {
  if (entries.length === 0) return [];
  const now = new Date().toISOString();
  logger.info("Seeding internal segmentation catalog", {
    count: entries.length,
    modelIds: entries.map((e) => e.modelId),
  });
  return entries.map((entry) => ({
    providerId: "internal",
    tenantId,
    providerModelId: entry.modelId,
    modelName: entry.displayName ?? entry.modelId,
    providerName: entry.selfHosted.huggingface
      ? "Hugging Face (self-hosted)"
      : "Media Lake (Self-hosted)",
    region: "",
    inputModalities: ["image", "text"],
    outputModalities: ["masks"],
    responseStreamingSupported: false,
    inferenceTypesSupported: ["ON_DEMAND"],
    status: "active",
    lastSyncedAt: now,
    transport: "internal-sagemaker",
    metadata: { invocationMode: "async" },
    segmentation: entry.segmentation,
    selfHosted: entry.selfHosted,
  }));
}

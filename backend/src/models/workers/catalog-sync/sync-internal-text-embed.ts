/**
 * Self-hosted text-embedding models in the catalog.
 *
 * A row per installed `embed` Model on the `tei-async` profile (TEI on SageMaker async), under
 * the `internal` provider and keyed by its stable `providerModelId`. Text in, embedding out.
 * The endpoint is asynchronous, so the row declares `invocationMode: 'async'` and the embed
 * route takes the job path for every item (`embed-routing.ts`); the async-job worker runs it on
 * the pinned Deployment (`runtime-embed.ts`).
 *
 */

import { Logger } from "@aws-lambda-powertools/logger";

import type { ProviderModel } from "../../domain/models.js";
import { TEI_ASYNC_PROFILE } from "../../infra/profiles/tei-async.js";
import type {
  HomeCatalogRow,
  RuntimeDescriptorClient,
} from "../../infra/runtime-descriptors.js";
import { runtimeDescriptors } from "../../infra/runtime-descriptors.js";
import {
  selfHostedEntryFromRuntime,
  type ImageCatalogEntry,
} from "./sync-internal-image.js";

const logger = new Logger({ serviceName: "catalog-sync-internal-text-embed" });

export interface TextEmbedCatalogEntry extends ImageCatalogEntry {
  vectorDim: number;
}

/** The entry, or null when the row is not a tei-async model with a reviewed width. */
export function textEmbedEntryFromRuntime(
  row: HomeCatalogRow,
): TextEmbedCatalogEntry | null {
  const descriptor = row.model.descriptor;
  if (!descriptor || descriptor.catalog.source?.profile !== TEI_ASYNC_PROFILE)
    return null;
  const entry = selfHostedEntryFromRuntime(row, "embed");
  if (!entry) return null;
  const dim = descriptor.catalog.embedding?.output_dim;
  if (typeof dim !== "number" || !Number.isInteger(dim) || dim <= 0) {
    logger.warn(
      "Runtime text-embedding model declares no output_dim; not published",
      {
        providerModelId: row.providerModelId,
      },
    );
    return null;
  }
  return { ...entry, vectorDim: dim };
}

export function textEmbedEntriesFromRuntime(
  rows: readonly HomeCatalogRow[],
): TextEmbedCatalogEntry[] {
  return rows
    .map(textEmbedEntryFromRuntime)
    .filter((e): e is TextEmbedCatalogEntry => e !== null);
}

/** Empty without a runtime table; a read failure THROWS so an outage withdraws nothing. */
export async function loadRuntimeTextEmbedEntries(
  client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<TextEmbedCatalogEntry[]> {
  if (!client) return [];
  return textEmbedEntriesFromRuntime(await client.listHomeCatalog());
}

export function syncInternalTextEmbedModels(
  tenantId: string,
  entries: readonly TextEmbedCatalogEntry[],
): ProviderModel[] {
  if (entries.length === 0) return [];
  const now = new Date().toISOString();
  logger.info("Seeding internal text-embedding catalog", {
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
    inputModalities: ["text"],
    outputModalities: ["embedding"],
    responseStreamingSupported: false,
    inferenceTypesSupported: ["ON_DEMAND"],
    status: "active",
    lastSyncedAt: now,
    transport: "internal-sagemaker",
    metadata: { invocationMode: "async", embeddingDimension: entry.vectorDim },
    selfHosted: entry.selfHosted,
  }));
}

/**
 * The catalog row of an installed SAM 3 model: a `segmentation` spec (the `segment`
 * capability), the async SageMaker transport, and nothing for a model on another profile.
 */

import { describe, expect, it } from "vitest";

import { deriveCapabilities } from "../../domain/catalog-resolver.js";
import type { HomeCatalogRow } from "../../infra/runtime-descriptors.js";
import {
  segmentEntriesFromRuntime,
  syncInternalSegmentModels,
} from "../../workers/catalog-sync/sync-internal-segment.js";
import { fixtureView } from "../infra/runtime-fixture.js";

const REV = "3c879f39826c281e95690f02c7821c4de09afae7";

function row(
  overrides: { profile?: string; segmentation?: unknown } = {},
): HomeCatalogRow {
  const base = fixtureView();
  const descriptor = base.model.descriptor!;
  return {
    providerModelId: "huggingface/facebook/sam3#default",
    model: {
      ...base.model,
      providerModelId: "huggingface/facebook/sam3#default",
      desiredVersion: REV,
      descriptor: {
        ...descriptor,
        capability: "segment",
        catalog: {
          ...descriptor.catalog,
          displayName: "facebook/sam3",
          source: {
            type: "huggingface",
            repo: "facebook/sam3",
            revision: REV,
            variant: "default",
            profile: overrides.profile ?? "sam-async",
            adminImport: false,
            gated: true,
          },
          segmentation:
            "segmentation" in overrides
              ? (overrides.segmentation as Record<string, unknown> | null)
              : {
                  task: "image-segmentation",
                  family: "sam3",
                  prompts: ["text", "box"],
                  max_instances: 100,
                },
        },
      },
    },
    homeDeployments: base.deployments.map((d) => ({
      ...d,
      driverId: "sagemaker-async",
    })),
    locations: ["home"],
  } as unknown as HomeCatalogRow;
}

describe("sync-internal-segment", () => {
  it("publishes a segment row on the async SageMaker transport", () => {
    const entries = segmentEntriesFromRuntime([row()]);
    expect(entries).toHaveLength(1);
    const [pm] = syncInternalSegmentModels("t-1", entries);
    expect(pm).toMatchObject({
      providerId: "internal",
      providerModelId: "huggingface/facebook/sam3#default",
      providerName: "Hugging Face (self-hosted)",
      inputModalities: ["image", "text"],
      outputModalities: ["masks"],
      transport: "internal-sagemaker",
      segmentation: {
        task: "image-segmentation",
        family: "sam3",
        prompts: ["text", "box"],
        maxInstances: 100,
        modelVersion: REV,
      },
    });
    const caps = deriveCapabilities(pm!);
    expect(caps).toContain("segment");
    expect(caps).not.toContain("chat");
  });

  it("skips a model on another profile, or one with no usable contract", () => {
    expect(segmentEntriesFromRuntime([row({ profile: "vllm-async" })])).toEqual(
      [],
    );
    expect(segmentEntriesFromRuntime([row({ segmentation: null })])).toEqual(
      [],
    );
    expect(
      segmentEntriesFromRuntime([
        row({ segmentation: { task: "image-segmentation", prompts: [] } }),
      ]),
    ).toEqual([]);
  });
});

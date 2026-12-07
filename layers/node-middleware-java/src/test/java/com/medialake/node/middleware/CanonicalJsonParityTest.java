package com.medialake.node.middleware;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;

import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * Cross-runtime canonical-JSON conformance gate (Java side). Loads the shared
 * vectors at {@code contracts/replay/canonical-json-vectors.json} and requires
 * this serializer to reproduce every {@code canonical} string and {@code sha256}
 * byte-for-byte, matching Python / TypeScript / Rust (AR-P2-4).
 */
class CanonicalJsonParityTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();

    private Path vectorsPath() {
        // test working dir is the crate root: layers/node-middleware-java
        return Paths.get("..", "..", "contracts", "replay", "canonical-json-vectors.json")
                .toAbsolutePath().normalize();
    }

    @Test
    void everySharedVectorMatchesByteForByte() throws Exception {
        Path p = vectorsPath();
        assertTrue(Files.isRegularFile(p), "missing vectors: " + p);
        JsonNode doc = MAPPER.readTree(Files.readAllBytes(p));
        JsonNode vectors = doc.get("vectors");
        assertTrue(vectors.isArray() && vectors.size() > 0, "no vectors");

        for (JsonNode v : vectors) {
            String name = v.path("name").asText("<unnamed>");
            JsonNode input = v.get("input");
            String expectedCanonical = v.get("canonical").asText();
            String expectedSha = v.get("sha256").asText();

            assertEquals(expectedCanonical, CanonicalJson.canonicalize(input),
                    "canonical mismatch for vector '" + name + "'");
            assertEquals(expectedSha, CanonicalJson.sha256Digest(input),
                    "sha256 mismatch for vector '" + name + "'");
        }
    }
}

package com.medialake.node.middleware;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

/** Envelope contributions — parity with the Python/JS middleware. */
class LineageTest {
    private static final JsonNodeFactory F = JsonNodeFactory.instance;

    static ObjectNode contribution(String inv, int hops) {
        ObjectNode c = F.objectNode();
        c.put("role", "segmentation");
        c.put("invocationId", inv);
        c.put("hops", hops);
        ObjectNode model = c.putObject("model");
        model.put("kind", "model");
        model.put("id", "m");
        model.put("coordinate", "prov/m");
        model.put("nameAtWrite", "M");
        ObjectNode prompt = c.putObject("prompt");
        prompt.put("kind", "prompt");
        prompt.put("id", "p");
        prompt.put("version", 1);
        prompt.put("nameAtWrite", "P");
        return c;
    }

    @Test
    void normalizeKeepsTheContractShapeAndDefaults() {
        ObjectNode raw = contribution("i", 2);
        raw.put("x_unknown", 1);
        raw.remove("role");
        ObjectNode out = Lineage.normalizeContribution(raw);
        assertEquals("generation", out.get("role").asText());
        assertEquals("asserted", out.get("assurance").asText());
        assertFalse(out.has("x_unknown"));
        assertEquals("prov/m", out.get("model").get("coordinate").asText());
        assertNull(Lineage.normalizeContribution(F.objectNode().put("role", "r")));
    }

    @Test
    void autoOwnCallsAreHopZeroAndReplaceInherited() {
        ArrayNode own = F.arrayNode().add(contribution("i-own", 5));
        ArrayNode inherited = F.arrayNode().add(contribution("i-old", 0));
        ObjectNode env = F.objectNode();
        Lineage.stamp(env, own, inherited, false, "step", "nr", "auto");
        assertEquals(1, env.get("generation").size());
        assertEquals("i-own", env.get("generation").get(0).get("invocationId").asText());
        assertEquals(0, env.get("generation").get(0).get("hops").asInt());
        assertEquals("nr", env.get("generation").get(0).get("sourceNodeRunId").asText());
        assertEquals("step", env.get("generation").get(0).get("sourceStep").asText());
    }

    @Test
    void appendCarriesBothAndPassThroughIgnoresOwn() {
        ArrayNode own = F.arrayNode().add(contribution("i-own", 0));
        ArrayNode inherited = F.arrayNode().add(contribution("i-old", 0));
        ObjectNode append = F.objectNode();
        Lineage.stamp(append, own, inherited, false, "s", "nr", "append");
        assertEquals(2, append.get("generation").size());
        assertEquals(1, append.get("generation").get(1).get("hops").asInt());
        ObjectNode pass = F.objectNode();
        Lineage.stamp(pass, own, inherited, false, "s", "nr", "pass_through");
        assertEquals("i-old", pass.get("generation").get(0).get("invocationId").asText());
        ObjectNode none = F.objectNode();
        Lineage.stamp(none, own, inherited, false, "s", "nr", "none");
        assertFalse(none.has("generation"));
    }

    @Test
    void inheritedMovesOneHopAndDedupes() {
        ArrayNode inherited = F.arrayNode().add(contribution("i-1", 1)).add(contribution("i-1", 2));
        ObjectNode env = F.objectNode();
        Lineage.stamp(env, F.arrayNode(), inherited, false, "", "");
        assertEquals(1, env.get("generation").size());
        assertEquals(2, env.get("generation").get(0).get("hops").asInt());
        assertFalse(env.has("generation_truncated"));
    }

    @Test
    void overflowTruncatesAndEmptyIsOmitted() {
        ArrayNode many = F.arrayNode();
        for (int i = 0; i <= Lineage.MAX_ENVELOPE_GENERATION; i++) many.add(contribution("i" + i, 0));
        ObjectNode env = F.objectNode();
        Lineage.stamp(env, F.arrayNode(), many, false, "", "");
        assertEquals(Lineage.MAX_ENVELOPE_GENERATION, env.get("generation").size());
        assertTrue(env.get("generation_truncated").asBoolean());
        ObjectNode empty = F.objectNode();
        Lineage.stamp(empty, F.arrayNode(), F.arrayNode(), false, "", "");
        assertFalse(empty.has("generation"));
    }

    @Test
    void contributionFromResultReadsTheModelsSnapshot() {
        ObjectNode result = F.objectNode();
        ObjectNode generation = result.putObject("generation");
        generation.put("invocationId", "inv-1");
        ObjectNode model = generation.putObject("model");
        model.put("kind", "model");
        model.put("id", "mdl");
        model.put("coordinate", "twelvelabs/pegasus1.5");
        model.put("nameAtWrite", "Pegasus 1.5");
        ObjectNode prompt = generation.putObject("prompt");
        prompt.put("kind", "prompt");
        prompt.put("id", "01M3");
        prompt.put("version", 4);
        prompt.put("nameAtWrite", "News Segment Metadata");
        ObjectNode c = Lineage.contributionFromResult(result, "segmentation", null, "latest");
        assertEquals("News Segment Metadata", c.get("prompt").get("nameAtWrite").asText());
        assertEquals("latest", c.get("promptAlias").asText());
        assertEquals(0, c.get("hops").asInt());
    }

    @Test
    void contributionFromLegacyResultCarriesIdentitiesOnly() {
        ObjectNode result = F.objectNode();
        result.putObject("provider").put("id", "bedrock").put("modelId", "m");
        result.putObject("diagnostics").put("invocationId", "inv-x").put("promptVersion", 2);
        ObjectNode c = Lineage.contributionFromResult(result, "r", "p", null);
        assertEquals("bedrock/m", c.get("model").get("coordinate").asText());
        assertEquals("", c.get("model").get("nameAtWrite").asText());
        assertEquals(2, c.get("prompt").get("version").asInt());
        assertNull(Lineage.contributionFromResult(F.objectNode(), "r", "p", null));
    }
}

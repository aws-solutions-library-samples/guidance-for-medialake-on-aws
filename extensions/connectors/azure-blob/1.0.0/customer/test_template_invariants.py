"""Checks on the customer ARM template. Stdlib only: python3 -m unittest.

Does not run Azure. It guards the names of design Appendix A.9 and the security rules.
"""

import json
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEMPLATE_PATH = HERE / "template.json"

READER_ROLE_ID = "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1"  # Storage Blob Data Reader

FILL_IN = (
    "awsIssuerUrl",
    "awsRoleArn",
    "endpointUrl",
    "storageAccountName",
    "containerName",
    "connectorShortId",
)

EXPECTED_TYPES = {
    "Microsoft.ManagedIdentity/userAssignedIdentities",
    "Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials",
    "Microsoft.Authorization/roleAssignments",
    "Microsoft.Resources/deployments",
    "Microsoft.EventGrid/systemTopics",
    "Microsoft.EventGrid/systemTopics/eventSubscriptions",
}


def _load() -> dict:
    return json.loads(TEMPLATE_PATH.read_text(encoding="utf-8"))


def _all_resources(template: dict) -> list:
    """Top-level resources plus those of nested inline templates."""
    found = []
    for res in template.get("resources", []):
        found.append(res)
        inner = res.get("properties", {}).get("template")
        if isinstance(inner, dict):
            found.extend(_all_resources(inner))
    return found


def _by_type(template: dict, rtype: str) -> list:
    return [r for r in _all_resources(template) if r["type"] == rtype]


def _one(template: dict, rtype: str) -> dict:
    found = _by_type(template, rtype)
    assert len(found) == 1, (rtype, len(found))
    return found[0]


class TemplateInvariants(unittest.TestCase):
    def setUp(self):
        self.text = TEMPLATE_PATH.read_text(encoding="utf-8")
        self.t = _load()

    def test_schema_and_scope(self):
        self.assertEqual(
            self.t["$schema"],
            "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
        )
        self.assertNotIn("languageVersion", self.t)

    def test_exactly_the_a9_parameters(self):
        params = self.t["parameters"]
        self.assertEqual(set(params), set(FILL_IN) | {"eventKey", "existingSystemTopicName"})
        for name in FILL_IN:
            self.assertEqual(params[name]["type"], "string", name)
            self.assertNotIn("defaultValue", params[name], name)
            self.assertTrue(params[name]["metadata"]["description"], name)
        self.assertEqual(params["existingSystemTopicName"]["type"], "string")
        self.assertEqual(params["existingSystemTopicName"]["defaultValue"], "")
        self.assertEqual(params["connectorShortId"]["minLength"], 8)
        self.assertEqual(params["connectorShortId"]["maxLength"], 8)

    def test_event_key_is_secure_and_never_output(self):
        key = self.t["parameters"]["eventKey"]
        self.assertEqual(key["type"], "securestring")
        self.assertNotIn("defaultValue", key)
        self.assertGreaterEqual(key["minLength"], 32)
        self.assertNotIn("eventKey", json.dumps(self.t["outputs"]))
        # Used in exactly one place: the secret delivery header.
        self.assertEqual(self.text.count("parameters('eventKey')"), 1)

    def test_one_output_client_id(self):
        outputs = self.t["outputs"]
        self.assertEqual(list(outputs), ["clientId"])
        self.assertIn(".clientId", outputs["clientId"]["value"])
        self.assertIn("userAssignedIdentities", json.dumps(self.t["variables"]["identityId"]))

    def test_resource_types_are_exactly_the_expected_set(self):
        types = [r["type"] for r in _all_resources(self.t)]
        self.assertEqual(set(types), EXPECTED_TYPES)
        self.assertEqual(len(types), len(EXPECTED_TYPES))

    def test_nothing_changes_storage(self):
        for res in _all_resources(self.t):
            self.assertFalse(res["type"].startswith("Microsoft.Storage/"), res["type"])
        self.assertNotIn('"Complete"', self.text)
        nested = _one(self.t, "Microsoft.Resources/deployments")
        self.assertEqual(nested["properties"]["mode"], "Incremental")
        self.assertEqual(nested["properties"]["expressionEvaluationOptions"]["scope"], "inner")

    def test_identity_and_federated_credential(self):
        ident = _one(self.t, "Microsoft.ManagedIdentity/userAssignedIdentities")
        self.assertEqual(ident["name"], "[variables('baseName')]")
        self.assertEqual(
            self.t["variables"]["baseName"],
            "[concat('medialake-', parameters('connectorShortId'))]",
        )
        fic = _one(
            self.t, "Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials"
        )
        self.assertEqual(fic["name"], "[concat(variables('baseName'), '/medialake-aws')]")
        props = fic["properties"]
        self.assertEqual(props["issuer"], "[parameters('awsIssuerUrl')]")
        self.assertEqual(props["subject"], "[parameters('awsRoleArn')]")
        self.assertEqual(props["audiences"], ["api://AzureADTokenExchange"])
        self.assertIn("[variables('identityId')]", fic["dependsOn"])

    def test_only_storage_blob_data_reader_on_the_container(self):
        ras = _by_type(self.t, "Microsoft.Authorization/roleAssignments")
        self.assertEqual(len(ras), 1)
        ra = ras[0]
        self.assertEqual(
            ra["properties"]["roleDefinitionId"], "[variables('storageBlobDataReaderRoleId')]"
        )
        self.assertIn(READER_ROLE_ID, self.t["variables"]["storageBlobDataReaderRoleId"])
        self.assertEqual(ra["properties"]["principalType"], "ServicePrincipal")
        self.assertEqual(ra["scope"], "[variables('containerScope')]")
        self.assertIn("/blobServices/default/containers/", self.t["variables"]["containerScope"])
        self.assertEqual(
            ra["name"],
            "[guid(variables('containerId'), variables('identityId'), variables('storageBlobDataReaderRoleId'))]",
        )
        guids = set(
            re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", self.text)
        )
        self.assertEqual(guids, {READER_ROLE_ID})

    def test_no_keys_sas_or_connection_strings(self):
        lowered = self.text.lower()
        for bad in (
            "listkeys",
            "listaccountsas",
            "listservicesas",
            "accountkey",
            "account key",
            "connectionstring",
            "connection string",
            "sharedaccesssignature",
            "defaultendpointsprotocol",
        ):
            self.assertNotIn(bad, lowered, bad)

    def test_system_topic_is_conditional_and_on_the_storage_account(self):
        nested = _one(self.t, "Microsoft.Resources/deployments")
        self.assertEqual(nested["condition"], "[variables('createSystemTopic')]")
        self.assertEqual(
            self.t["variables"]["createSystemTopic"],
            "[empty(parameters('existingSystemTopicName'))]",
        )
        topic = _one(self.t, "Microsoft.EventGrid/systemTopics")
        self.assertEqual(topic["properties"]["topicType"], "Microsoft.Storage.StorageAccounts")
        self.assertEqual(topic["properties"]["source"], "[parameters('storageAccountId')]")
        self.assertEqual(
            nested["properties"]["parameters"]["storageAccountId"]["value"],
            "[variables('storageAccountId')]",
        )

    def test_event_subscription(self):
        sub = _one(self.t, "Microsoft.EventGrid/systemTopics/eventSubscriptions")
        self.assertEqual(
            sub["name"], "[concat(variables('systemTopicName'), '/', variables('baseName'))]"
        )
        props = sub["properties"]
        dest = props["destination"]
        self.assertEqual(dest["endpointType"], "WebHook")
        self.assertEqual(dest["properties"]["endpointUrl"], "[parameters('endpointUrl')]")
        self.assertEqual(dest["properties"]["maxEventsPerBatch"], 1)
        maps = dest["properties"]["deliveryAttributeMappings"]
        self.assertEqual(len(maps), 1)
        self.assertEqual(maps[0]["name"], "x-medialake-key")
        self.assertEqual(maps[0]["type"], "Static")
        self.assertEqual(maps[0]["properties"]["value"], "[parameters('eventKey')]")
        self.assertIs(maps[0]["properties"]["isSecret"], True)
        self.assertEqual(props["eventDeliverySchema"], "EventGridSchema")
        self.assertEqual(
            props["filter"]["includedEventTypes"],
            ["Microsoft.Storage.BlobCreated", "Microsoft.Storage.BlobDeleted"],
        )
        self.assertEqual(
            props["filter"]["subjectBeginsWith"],
            "[concat('/blobServices/default/containers/', parameters('containerName'), '/')]",
        )
        self.assertEqual(
            props["retryPolicy"], {"maxDeliveryAttempts": 30, "eventTimeToLiveInMinutes": 1440}
        )
        self.assertEqual(len(re.findall(r"Microsoft\.Storage\.Blob[A-Za-z]+", self.text)), 2)

    def test_dependencies_for_one_pass(self):
        sub = _one(self.t, "Microsoft.EventGrid/systemTopics/eventSubscriptions")
        deps = " ".join(sub["dependsOn"])
        self.assertIn("variables('topicDeploymentName')", deps)
        self.assertIn("federatedIdentityCredentials", deps)
        self.assertIn("Microsoft.Authorization/roleAssignments", deps)
        ra = _one(self.t, "Microsoft.Authorization/roleAssignments")
        self.assertIn("[variables('identityId')]", ra["dependsOn"])

    def test_no_hardcoded_ids_endpoints_or_accounts(self):
        # Subscription and tenant ids: no GUID other than the built-in role id (checked above).
        self.assertNotRegex(self.text, r"/subscriptions/")
        self.assertNotIn("tenantId", self.text)
        self.assertNotIn("azureActiveDirectory", self.text)
        # The only https addresses are Microsoft schema and documentation links.
        for url in re.findall(r"https://[^\s\"']+", self.text):
            self.assertRegex(
                url, r"^https://(schema\.management\.azure\.com|learn\.microsoft\.com)/", url
            )
        self.assertNotIn("blob.core.windows.net", self.text)
        self.assertNotRegex(self.text, r"arn:aws")
        self.assertNotRegex(self.text, r"\b\d{12}\b")


if __name__ == "__main__":
    unittest.main()

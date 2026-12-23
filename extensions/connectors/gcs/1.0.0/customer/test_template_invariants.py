"""Text checks on the customer Terraform. Stdlib only: python3 -m unittest.

Does not parse Terraform. It guards the names of design Appendix A.8 and the security rules.
"""

import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _read(name: str) -> str:
    return (HERE / name).read_text(encoding="utf-8")


def _all_tf() -> str:
    return "\n".join(_read(n) for n in ("main.tf", "variables.tf", "outputs.tf", "versions.tf"))


def _code_only(text: str) -> str:
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


class TemplateInvariants(unittest.TestCase):
    def test_four_tf_files_exist(self):
        for name in ("main.tf", "variables.tf", "outputs.tf", "versions.tf"):
            self.assertTrue((HERE / name).is_file(), name)

    def test_versions(self):
        v = _read("versions.tf")
        self.assertIn('required_version = ">= 1.5.7"', v)
        self.assertIn('source  = "hashicorp/google"', v)
        self.assertRegex(v, r'version = "~> \d+\.\d+"')

    def test_a8_names_present(self):
        code = _code_only(_all_tf())
        for needle in (
            '"medialake-push-${local.short_id}"',
            '"medialake-${local.short_id}"',
            'workload_identity_pool_provider_id = "medialake-aws"',
            '"google.subject"',
            "assertion.arn",
            "attribute.aws_role",
            "assertion.arn.extract('assumed-role/{role}/')",
            "attribute.account",
            "assertion.account",
            "attribute.account == ",
            "attribute.aws_role == ",
            "roles/storage.objectViewer",
            "principalSet://iam.googleapis.com/",
            "/attribute.aws_role/",
            'payload_format = "NONE"',
            "OBJECT_FINALIZE",
            "OBJECT_DELETE",
            "OBJECT_ARCHIVE",
            "roles/pubsub.publisher",
            "google_storage_project_service_account",
            "roles/iam.serviceAccountTokenCreator",
            "gcp-sa-pubsub.iam.gserviceaccount.com",
            "oidc_token",
            "audience              = local.endpoint_url",
            "push_endpoint = local.endpoint_url",
            'ttl = ""',
            '"604800s"',
            "ack_deadline_seconds       = 30",
            'minimum_backoff = "10s"',
            'maximum_backoff = "600s"',
            "disable_on_destroy = false",
            "jsondecode(base64decode(var.medialake_setup))",
            "aws_account_id",
            "aws_role_name",
            "endpoint_url",
            "bucket_name",
            "connector_short_id",
            "project_id",
            "project = local.project_id",
            '"managed-by" = "medialake"',
        ):
            self.assertIn(needle, code, needle)
        for api in ("iam", "iamcredentials", "sts", "pubsub", "storage", "cloudresourcemanager"):
            self.assertIn(f'"{api}.googleapis.com"', code)

    def test_bucket_is_data_only(self):
        code = _code_only(_all_tf())
        self.assertIsNone(re.search(r'resource\s+"google_storage_bucket"', code))
        self.assertIsNone(re.search(r'resource\s+"google_storage_bucket_object', code))
        self.assertIn('data "google_storage_bucket" "source"', code)

    def test_no_wide_roles(self):
        code = _code_only(_all_tf())
        for bad in (
            "roles/owner",
            "roles/editor",
            "roles/storage.admin",
            "roles/storage.objectAdmin",
            "objectAdmin",
            "objectCreator",
            "roles/storage.legacy",
        ):
            self.assertNotIn(bad, code, bad)

    def test_only_one_bucket_grant_and_no_project_iam(self):
        code = _code_only(_all_tf())
        self.assertNotIn("google_project_iam", code)
        self.assertEqual(len(re.findall(r'resource\s+"google_storage_bucket_iam_', code)), 1)
        self.assertIsNone(re.search(r"google_storage_bucket_iam_(binding|policy)", code))

    def test_mint_grant_is_on_the_one_service_account(self):
        code = _code_only(_all_tf())
        self.assertIn('resource "google_service_account_iam_member" "pubsub_mint"', code)
        self.assertIn("service_account_id = google_service_account.push.name", code)

    def test_no_hardcoded_project_endpoint_or_account(self):
        code = _code_only(_all_tf())
        self.assertNotRegex(code, r"\b\d{12}\b")
        self.assertNotRegex(code, r'https://[^"\s]*[a-z]\.[a-z]')
        self.assertNotRegex(code, r"(?m)^\s*project\s*=\s*\"")
        self.assertNotIn("credentials", code.replace("iamcredentials", ""))
        self.assertNotIn("access_token", code)
        self.assertNotIn("private_key", code)

    def test_validation_and_preconditions(self):
        text = _all_tf()
        self.assertGreaterEqual(text.count("validation {"), 3)
        self.assertGreaterEqual(text.count("precondition {"), 6)
        for rx in ("^[0-9]{12}$", "^https://", "^[0-9a-f]{8}$"):
            self.assertIn(rx, text)


if __name__ == "__main__":
    unittest.main()

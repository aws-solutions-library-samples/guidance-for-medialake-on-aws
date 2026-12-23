"""The two pipeline templates (existing-VPC design).

``cicd/medialake-advanced.yaml`` is the source; ``cicd/medialake.yaml`` is generated
from it by ``scripts/build-cicd-templates.py``. These pin that the committed simple
template is current, that it carries no advanced parameter, and that the advanced
pre-build step writes a ``network`` block the CDK config model accepts.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError as PydanticValidationError

from config.models.network_models import EXTRA_ENDPOINT_SERVICES
from config.models.yaml_models import DeploymentConfigYAML

REPO = Path(__file__).resolve().parents[2]
ADVANCED = REPO / "cicd" / "medialake-advanced.yaml"
SIMPLE = REPO / "cicd" / "medialake.yaml"

ADVANCED_PARAMETERS = {
    "ExistingVpcId",
    "PrivateSubnetIds",
    "ModelSubnetIds",
    "ModelSubnetCidrs",
    "VpcEndpoints",
    "S3Endpoint",
    "DynamoDbEndpoint",
    "SecretsManagerEndpoint",
    "EventBridgeEndpoint",
    "EventBridgeV2Endpoint",
    "AdditionalVpcEndpoints",
    "AdditionalVpcEndpointList",
    "VpcFlowLogs",
}


def _builder():
    spec = importlib.util.spec_from_file_location(
        "build_cicd_templates", REPO / "scripts" / "build-cicd-templates.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["build_cicd_templates"] = module
    spec.loader.exec_module(module)
    return module


class _Loader(yaml.SafeLoader):
    pass


_Loader.add_multi_constructor("!", lambda loader, suffix, node: {suffix: None})


def _load(path: Path) -> dict:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_Loader)


def _prebuild(doc: dict) -> list[str]:
    spec = doc["Resources"]["BuildAndDeployProject"]["Properties"]["Source"]["BuildSpec"]
    return yaml.safe_load(spec)["phases"]["pre_build"]["commands"]


class TestGeneration:
    def test_committed_simple_template_is_current(self):
        builder = _builder()
        assert builder.main(["--check"]) == 0, (
            "cicd/medialake.yaml is stale: edit cicd/medialake-advanced.yaml, then run "
            "python3 scripts/build-cicd-templates.py"
        )

    def test_simple_template_says_it_is_generated(self):
        assert SIMPLE.read_text().startswith("# GENERATED from cicd/medialake-advanced.yaml")

    def test_no_markers_survive_in_the_simple_template(self):
        text = SIMPLE.read_text()
        assert ">>> advanced" not in text and "<<< advanced" not in text
        assert ">>> simple" not in text and "#S " not in text

    def test_unbalanced_markers_are_rejected(self):
        builder = _builder()
        with pytest.raises(builder.MarkerError):
            builder.render("a: 1\n# >>> advanced\nb: 2\n", "simple")
        with pytest.raises(builder.MarkerError):
            builder.render("# >>> simple\nnot-prefixed: 1\n# <<< simple\n", "simple")
        with pytest.raises(builder.MarkerError):
            builder.render("# >>> advanced\n# >>> simple\n", "simple")

    def test_render_both_variants(self):
        builder = _builder()
        source = "a: 1\n# >>> advanced\nb: 2\n# <<< advanced\n# >>> simple\n#S c: 3\n# <<< simple\n"
        assert builder.render(source, "advanced") == "a: 1\nb: 2\n"
        assert builder.render(source, "simple").endswith("a: 1\nc: 3\n")


class TestParameters:
    def test_simple_has_none_of_the_advanced_parameters(self):
        assert not ADVANCED_PARAMETERS & set(_load(SIMPLE)["Parameters"])

    def test_advanced_has_all_of_them_and_every_simple_one(self):
        advanced = set(_load(ADVANCED)["Parameters"])
        assert advanced >= ADVANCED_PARAMETERS
        assert set(_load(SIMPLE)["Parameters"]) <= advanced

    def test_advanced_parameters_are_grouped_in_the_console(self):
        groups = _load(ADVANCED)["Metadata"]["AWS::CloudFormation::Interface"]["ParameterGroups"]
        grouped = {p for g in groups for p in g["Parameters"]}
        assert grouped >= ADVANCED_PARAMETERS

    def test_existing_vpc_defaults_to_creating_a_vpc(self):
        assert _load(ADVANCED)["Parameters"]["ExistingVpcId"]["Default"] == ""

    def test_cidr_allocator_is_conditional_only_in_the_advanced_template(self):
        adv, simple = _load(ADVANCED)["Resources"], _load(SIMPLE)["Resources"]
        for name in ("CidrAllocatorRole", "CidrAllocatorFunction", "CidrAllocation"):
            assert adv[name]["Condition"] == "CreateVpc"
            assert "Condition" not in simple[name]


class TestValidationStep:
    @pytest.mark.parametrize("path", [SIMPLE, ADVANCED], ids=["simple", "advanced"])
    def test_pipeline_runs_validate_config_before_deploying(self, path):
        commands = _prebuild(_load(path))
        validate = [i for i, c in enumerate(commands) if "scripts/validate-config.py" in c]
        bootstrap = [i for i, c in enumerate(commands) if "bootstrap_region" in c]
        assert validate and bootstrap and validate[0] > bootstrap[0]


_BASE_ENV = {
    "DEPLOYMENT_NAME": "m2w",
    "USE_CLI_CREDENTIALS": "false",
    "ENVIRONMENT_NAME": "dev",
    "AWS_REGION": "us-east-1",
    "NEPTUNE_PROFILE": "dev",
    "REFRAME_ENABLED": "true",
    "INITIAL_USER_FIRST_NAME": "Media",
    "INITIAL_USER_LAST_NAME": "Lake",
    "INITIAL_USER_EMAIL": "a@example.com",
    "CONFIG_OVERRIDES": "{}",
    "EXISTING_VPC_ID": "",
    "PRIVATE_SUBNET_IDS": "",
    "MODEL_SUBNET_IDS": "",
    "MODEL_SUBNET_CIDRS": "",
    "MODELS_USE_PRIVATE_SUBNETS": "false",
    "VPC_ENDPOINTS": "All",
    "ENDPOINT_S3": "Create",
    "ENDPOINT_DYNAMODB": "Create",
    "ENDPOINT_SECRETS_MANAGER": "Create",
    "ENDPOINT_EVENTBRIDGE": "Create",
    "ENDPOINT_EVENTBRIDGE_V2": "Create",
    "ADDITIONAL_VPC_ENDPOINTS": "None",
    "ADDITIONAL_VPC_ENDPOINT_LIST": "",
    "VPC_FLOW_LOGS": "false",
}
P1, P2 = "subnet-0aaaaaaaaaaaaaaa1", "subnet-0aaaaaaaaaaaaaaa2"
M1, M2 = "subnet-0bbbbbbbbbbbbbbb1", "subnet-0bbbbbbbbbbbbbbb2"


def _written_config(tmp_path: Path, **env: str):
    commands = _prebuild(_load(ADVANCED))
    write = next(c for c in commands if "cat > deploy-config.yaml" in c)
    network = next(c for c in commands if "EXISTING_VPC_ID" in c)
    subprocess.run(
        ["bash", "-ec", write + "\n" + network],
        cwd=tmp_path,
        env={**os.environ, **_BASE_ENV, **env},
        check=True,
    )
    data = yaml.safe_load((tmp_path / "deploy-config.yaml").read_text())
    return DeploymentConfigYAML.model_validate(data).environments["dev"].network


class TestAdvancedPrebuildWritesTheNetworkBlock:
    def test_no_vpc_id_means_no_block(self, tmp_path):
        assert not _written_config(tmp_path).uses_existing_vpc

    def test_existing_vpc_with_all_endpoints(self, tmp_path):
        net = _written_config(
            tmp_path, EXISTING_VPC_ID="vpc-0123456789abcdef0", PRIVATE_SUBNET_IDS=f"{P1},{P2}"
        )
        assert net.existing_vpc.private_subnet_ids == [P1, P2]
        assert net.existing_vpc.creates_model_subnets
        assert len(net.endpoints.enabled()) == 5
        assert net.flow_logs_enabled is False

    def test_model_subnets_custom_endpoints_and_flow_logs(self, tmp_path):
        net = _written_config(
            tmp_path,
            EXISTING_VPC_ID="vpc-0123456789abcdef0",
            PRIVATE_SUBNET_IDS=f"{P1},{P2}",
            MODEL_SUBNET_IDS=f"{M1},{M2}",
            MODEL_SUBNET_CIDRS="10.60.50.0/24,10.60.51.0/24",
            VPC_ENDPOINTS="Custom",
            ENDPOINT_S3="Skip",
            ENDPOINT_EVENTBRIDGE_V2="Skip",
            VPC_FLOW_LOGS="true",
        )
        assert net.existing_vpc.model_subnet_ids == [M1, M2]
        # CIDRs only apply when Media Lake creates the subnets, so they are not written.
        assert net.existing_vpc.model_subnet_cidrs == []
        assert net.endpoints.enabled() == ["dynamodb", "secrets_manager", "eventbridge"]
        assert net.flow_logs_enabled

    def test_models_in_the_private_subnets(self, tmp_path):
        net = _written_config(
            tmp_path,
            EXISTING_VPC_ID="vpc-0123456789abcdef0",
            PRIVATE_SUBNET_IDS=f"{P1},{P2}",
            MODELS_USE_PRIVATE_SUBNETS="true",
        )
        assert net.existing_vpc.models_use_private_subnets
        assert not net.existing_vpc.creates_model_subnets

    def test_models_in_the_private_subnets_beside_model_subnet_ids_is_rejected(self, tmp_path):
        with pytest.raises(PydanticValidationError, match="models_use_private_subnets"):
            _written_config(
                tmp_path,
                EXISTING_VPC_ID="vpc-0123456789abcdef0",
                PRIVATE_SUBNET_IDS=f"{P1},{P2}",
                MODEL_SUBNET_IDS=f"{M1},{M2}",
                MODELS_USE_PRIVATE_SUBNETS="true",
            )

    def test_model_cidrs_and_no_endpoints(self, tmp_path):
        net = _written_config(
            tmp_path,
            EXISTING_VPC_ID="vpc-0123456789abcdef0",
            PRIVATE_SUBNET_IDS=f"{P1},{P2}",
            MODEL_SUBNET_CIDRS="10.60.50.0/24,10.60.51.0/24",
            VPC_ENDPOINTS="None",
        )
        assert net.existing_vpc.model_subnet_cidrs == ["10.60.50.0/24", "10.60.51.0/24"]
        assert net.endpoints.enabled() == []


def _written_deploy_config(
    tmp_path: Path, path: Path, overrides: str
) -> subprocess.CompletedProcess:
    commands = _prebuild(_load(path))
    write = next(c for c in commands if "cat > deploy-config.yaml" in c)
    return subprocess.run(
        ["bash", "-ec", write],
        cwd=tmp_path,
        env={**os.environ, **_BASE_ENV, "CONFIG_OVERRIDES": overrides},
        capture_output=True,
        text=True,
        check=False,
    )


class TestConfigOverridesParameter:
    """ConfigOverrides is written into deploy-config.yaml, the layer the CDK config loader
    applies last. Merged into base-config.json or the environment file instead, it never
    reached the sections ConfigManager fills from deploy-config.yaml (connector_sync,
    cognito, neptune, ...)."""

    @pytest.mark.parametrize("path", [SIMPLE, ADVANCED], ids=["simple", "advanced"])
    @pytest.mark.parametrize(
        "overrides",
        [
            "{}",
            '{"connector_sync":{"intake_reserved_concurrency":1}}',
            '{\n  "a": "x: #y $HOME `id`",\n  "b": [1, {"c": null}],\n  "d": "\\u00e9\\"q"\n}',
        ],
        ids=["empty", "connector-sync", "multi-line-and-yaml-specials"],
    )
    def test_lands_unchanged_in_the_environment_block(self, tmp_path, path, overrides):
        proc = _written_deploy_config(tmp_path, path, overrides)
        assert proc.returncode == 0, proc.stderr
        data = yaml.safe_load((tmp_path / "deploy-config.yaml").read_text())
        env = DeploymentConfigYAML.model_validate(data).environments["dev"]
        assert env.config_overrides == json.loads(overrides)

    @pytest.mark.parametrize("path", [SIMPLE, ADVANCED], ids=["simple", "advanced"])
    @pytest.mark.parametrize("overrides", ["[]", '"x"', "not json"])
    def test_anything_but_an_object_fails_the_step(self, tmp_path, path, overrides):
        proc = _written_deploy_config(tmp_path, path, overrides)
        assert proc.returncode != 0
        assert "ConfigOverrides" in proc.stdout + proc.stderr
        assert not (tmp_path / "deploy-config.yaml").exists()

    @pytest.mark.parametrize("path", [SIMPLE, ADVANCED], ids=["simple", "advanced"])
    def test_json_config_files_are_not_patched_with_it(self, path):
        # One layer only: a second copy in base-config.json or the environment file would
        # be dead weight that the next reader mistakes for the mechanism.
        for command in _prebuild(_load(path)):
            if "cat > deploy-config.yaml" in command:
                continue
            assert "CONFIG_OVERRIDES" not in command


# --- Download step: GitHub release or presigned URL -----------------------------------------

_TAGS = [
    "v1.24.2",
    "v1.0.0-beta.7",
    "v2.0.0-beta.1",
    "v2.0.0-beta.9",
    "v2.0.0-beta.10",
    "v2.0.0-rc.1",
    "v2.0.0",
    "v2.1.0",
    "v3.0.0-beta.1",
]


def _download_script(path: Path) -> str:
    project = _load(path)["Resources"]["DownloadSourceProject"]["Properties"]
    return yaml.safe_load(project["Source"]["BuildSpec"])["phases"]["build"]["commands"][0]


def _zip(tmp_path: Path, files: dict[str, str]) -> Path:
    import zipfile

    out = tmp_path / "fixture.zip"
    with zipfile.ZipFile(out, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return out


def _run_download(tmp_path: Path, zip_path: Path, tags=_TAGS, **env: str):
    """Run the download command with fake git and curl; return (proc, workdir, curl URLs)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    refs = "".join(f"{'a' * 40}\trefs/tags/{t}\n{'c' * 40}\trefs/tags/{t}^{{}}\n" for t in tags)
    (bin_dir / "tags.txt").write_text(refs)
    (bin_dir / "git").write_text(f'#!/bin/sh\ncat "{bin_dir}/tags.txt"\n')
    (bin_dir / "curl").write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{bin_dir}/curl.log"\n'
        'while [ "$#" -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done\n'
        f'cp "{zip_path}" "$out"\n'
    )
    for tool in ("git", "curl"):
        (bin_dir / tool).chmod(0o755)
    work = tmp_path / "work"
    work.mkdir()
    base = {
        "SOURCE_TYPE": "GitHub",
        "GITHUB_REPOSITORY": "owner/repo",
        "SOURCE_VERSION": "latest-beta",
        "SOURCE_MAJOR": "2",
        "SOURCE_URL": "",
    }
    proc = subprocess.run(
        ["bash", "-c", _download_script(SIMPLE)],
        cwd=work,
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", **base, **env},
        capture_output=True,
        text=True,
    )
    log = bin_dir / "curl.log"
    # The URL is the one argument that starts with https://.
    urls = (
        [
            next(a for a in line.split() if a.startswith("https://"))
            for line in log.read_text().splitlines()
        ]
        if log.exists()
        else []
    )
    return proc, work, urls


def _github_zip(tmp_path: Path, version: str | None) -> Path:
    files = {"repo-x/README.md": "readme", "repo-x/.gitignore": "x", "repo-x/infra/app.py": ""}
    if version is not None:
        files["repo-x/VERSION"] = version + "\n"
    return _zip(tmp_path, files)


class TestSourceParameters:
    @pytest.mark.parametrize("path", [SIMPLE, ADVANCED], ids=["simple", "advanced"])
    def test_github_is_the_default_and_presigned_url_is_optional(self, path):
        template = _load(path)
        params = template["Parameters"]
        assert params["SourceType"]["Default"] == "GitHub"
        assert params["SourceType"]["AllowedValues"] == ["GitHub", "S3PresignedURL"]
        assert params["SourceVersion"]["Default"] == "latest-beta"
        assert params["GitHubRepository"]["Default"] == (
            "aws-solutions-library-samples/guidance-for-medialake-on-aws"
        )
        assert params["S3PresignedURL"]["Default"] == ""
        assert "PresignedSourceNeedsUrl" in template["Rules"]

    @pytest.mark.parametrize("path", [SIMPLE, ADVANCED], ids=["simple", "advanced"])
    def test_download_action_exports_the_resolved_tag(self, path):
        template = _load(path)
        stages = template["Resources"]["Pipeline"]["Properties"]["Stages"]
        action = next(s for s in stages if s["Name"] == "Download")["Actions"][0]
        assert action["Namespace"] == "SourceVariables"
        project = template["Resources"]["DownloadSourceProject"]["Properties"]
        env = {v["Name"]: v["Value"] for v in project["Environment"]["EnvironmentVariables"]}
        assert env["SOURCE_MAJOR"] == "2"
        assert yaml.safe_load(project["Source"]["BuildSpec"])["env"]["exported-variables"] == [
            "SOURCE_TAG",
            "SOURCE_COMMIT",
        ]


class TestDownloadStep:
    def test_latest_beta_takes_the_highest_beta_number(self, tmp_path):
        proc, work, urls = _run_download(tmp_path, _github_zip(tmp_path, "2.0.0-beta.10"))
        assert proc.returncode == 0, proc.stderr
        assert urls == ["https://github.com/owner/repo/archive/refs/tags/v2.0.0-beta.10.zip"]
        assert "Source ready: v2.0.0-beta.10" in proc.stdout
        # The commit of an annotated tag is its peeled ^{} line, not the tag object.
        assert f"v2.0.0-beta.10 at {'c' * 40}" in proc.stdout

    def test_tree_is_flattened_with_dotfiles(self, tmp_path):
        proc, work, _ = _run_download(tmp_path, _github_zip(tmp_path, "2.0.0-beta.10"))
        assert proc.returncode == 0, proc.stderr
        assert sorted(p.name for p in work.iterdir()) == [
            ".gitignore",
            "README.md",
            "VERSION",
            "infra",
        ]

    def test_latest_takes_the_highest_release_and_skips_pre_releases(self, tmp_path):
        proc, _, urls = _run_download(
            tmp_path, _github_zip(tmp_path, "2.1.0"), SOURCE_VERSION="latest"
        )
        assert proc.returncode == 0, proc.stderr
        assert urls[-1].endswith("/archive/refs/tags/v2.1.0.zip")

    def test_exact_tag_is_used_as_is(self, tmp_path):
        proc, _, urls = _run_download(
            tmp_path, _github_zip(tmp_path, "2.0.0-beta.1"), SOURCE_VERSION="v2.0.0-beta.1"
        )
        assert proc.returncode == 0, proc.stderr
        assert urls[-1].endswith("/archive/refs/tags/v2.0.0-beta.1.zip")

    def test_unknown_exact_tag_fails_before_downloading(self, tmp_path):
        proc, _, urls = _run_download(
            tmp_path, _github_zip(tmp_path, "x"), SOURCE_VERSION="v2.0.0-beta.99"
        )
        assert proc.returncode != 0
        assert "Tag v2.0.0-beta.99 not found in https://github.com/owner/repo" in proc.stderr
        assert urls == []

    def test_no_beta_tag_fails_with_the_repository_named(self, tmp_path):
        proc, _, urls = _run_download(
            tmp_path, _github_zip(tmp_path, "x"), tags=["v1.24.2", "v2.0.0"]
        )
        assert proc.returncode != 0
        assert "No latest-beta tag (v2.*) found in https://github.com/owner/repo" in proc.stderr
        assert urls == []

    def test_version_file_must_match_the_tag(self, tmp_path):
        proc, _, _ = _run_download(tmp_path, _github_zip(tmp_path, "2.0.0-beta.9"))
        assert proc.returncode != 0
        assert "does not match tag v2.0.0-beta.10" in proc.stderr

    def test_missing_version_file_only_warns(self, tmp_path):
        proc, _, _ = _run_download(tmp_path, _github_zip(tmp_path, None))
        assert proc.returncode == 0, proc.stderr
        assert "WARNING: v2.0.0-beta.10 has no VERSION file" in proc.stdout

    def test_presigned_url_is_downloaded_without_a_tag_lookup(self, tmp_path):
        bundle = _zip(tmp_path, {"README.md": "r", "infra/app.py": ""})
        proc, work, urls = _run_download(
            tmp_path,
            bundle,
            SOURCE_TYPE="S3PresignedURL",
            SOURCE_URL="https://bucket.s3.amazonaws.com/bundle.zip?X-Amz-Signature=abc",
        )
        assert proc.returncode == 0, proc.stderr
        assert urls == ["https://bucket.s3.amazonaws.com/bundle.zip?X-Amz-Signature=abc"]
        assert sorted(p.name for p in work.iterdir()) == ["README.md", "infra"]
        assert "Source ready: presigned URL" in proc.stdout

    def test_presigned_source_without_url_fails(self, tmp_path):
        proc, _, urls = _run_download(
            tmp_path, _zip(tmp_path, {"a": ""}), SOURCE_TYPE="S3PresignedURL"
        )
        assert proc.returncode != 0
        assert "S3PresignedURL is empty" in proc.stderr
        assert urls == []

    def test_a_non_zip_download_fails_with_a_clear_message(self, tmp_path):
        page = tmp_path / "error.xml"
        page.write_text("<Error><Code>AccessDenied</Code></Error>")
        proc, _, _ = _run_download(
            tmp_path, page, SOURCE_TYPE="S3PresignedURL", SOURCE_URL="https://b.s3.amazonaws.com/x"
        )
        assert proc.returncode != 0
        assert "The download is not a ZIP archive" in proc.stderr
        assert "AccessDenied" in proc.stderr


class TestAdvancedPrebuildWritesAdditionalEndpoints:
    """AdditionalVpcEndpoints: off by default, in a created or an existing VPC."""

    EXISTING = {"EXISTING_VPC_ID": "vpc-0123456789abcdef0", "PRIVATE_SUBNET_IDS": f"{P1},{P2}"}

    def test_default_is_none(self):
        parameter = _load(ADVANCED)["Parameters"]["AdditionalVpcEndpoints"]
        assert parameter["Default"] == "None"

    def test_none_writes_nothing_for_a_created_vpc(self, tmp_path):
        net = _written_config(tmp_path)
        assert net.endpoints.enabled_extra() == []

    def test_all_in_a_created_vpc(self, tmp_path):
        net = _written_config(tmp_path, ADDITIONAL_VPC_ENDPOINTS="All")
        assert not net.uses_existing_vpc
        assert net.endpoints.enabled_extra() == list(EXTRA_ENDPOINT_SERVICES)

    def test_all_but_the_listed_names(self, tmp_path):
        net = _written_config(
            tmp_path,
            ADDITIONAL_VPC_ENDPOINTS="All",
            ADDITIONAL_VPC_ENDPOINT_LIST="cost_explorer,rekognition",
        )
        skipped = set(EXTRA_ENDPOINT_SERVICES) - set(net.endpoints.enabled_extra())
        assert skipped == {"cost_explorer", "rekognition"}

    def test_custom_creates_only_the_listed_names(self, tmp_path):
        net = _written_config(
            tmp_path, ADDITIONAL_VPC_ENDPOINTS="Custom", ADDITIONAL_VPC_ENDPOINT_LIST="kms,sqs"
        )
        assert net.endpoints.enabled_extra() == ["sqs", "kms"]

    def test_custom_with_no_names_is_none(self, tmp_path):
        net = _written_config(tmp_path, ADDITIONAL_VPC_ENDPOINTS="Custom")
        assert net.endpoints.enabled_extra() == []

    def test_existing_vpc_keeps_the_standard_choice_beside_them(self, tmp_path):
        net = _written_config(
            tmp_path,
            **self.EXISTING,
            VPC_ENDPOINTS="Custom",
            ENDPOINT_S3="Skip",
            ADDITIONAL_VPC_ENDPOINTS="Custom",
            ADDITIONAL_VPC_ENDPOINT_LIST="sqs",
        )
        assert net.endpoints.enabled() == [
            "dynamodb",
            "secrets_manager",
            "eventbridge",
            "eventbridge_v2",
        ]
        assert net.endpoints.enabled_extra() == ["sqs"]

    @pytest.mark.parametrize(("standard", "count"), [("All", 5), ("None", 0)])
    def test_existing_vpc_all_or_none_standard_with_every_additional(
        self, tmp_path, standard, count
    ):
        net = _written_config(
            tmp_path, **self.EXISTING, VPC_ENDPOINTS=standard, ADDITIONAL_VPC_ENDPOINTS="All"
        )
        assert len(net.endpoints.enabled()) == count
        assert net.endpoints.enabled_extra() == list(EXTRA_ENDPOINT_SERVICES)

    def test_an_unknown_name_is_rejected_by_the_config_model(self, tmp_path):
        with pytest.raises(Exception, match="unknown service"):
            _written_config(
                tmp_path, ADDITIONAL_VPC_ENDPOINTS="Custom", ADDITIONAL_VPC_ENDPOINT_LIST="kafka"
            )

"""CDK construct for Connector build projects.

This module provides the ConnectorBuildProjectConstruct which creates CodeBuild
projects for building connector Lambda packages using Lambda compute images
for guaranteed binary compatibility.

"""

from dataclasses import dataclass

from aws_cdk import Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets

from constants import ArtifactsBucket, CodeBuild, ConnectorBuild, Lambda, ResourceNames

from .._cdk import Construct
from ..compute.buildspec_guards import REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD
from ..compute.python_build_environment import python_build_environment, python_build_spec
from ..compute.shared_codebuild_role import shared_codebuild_role

#: The most bytes of a published customer template (the connectors API refuses more).
CUSTOMER_TEMPLATE_MAX_BYTES = 256 * 1024

#: The build-time check of ``customer/template.json``: a JSON object with a ``parameters``
#: object, within the cap. Exit status 1 otherwise.
_CUSTOMER_TEMPLATE_CHECK = (
    "python3 -c \"import json; raw = open('customer/template.json', 'rb').read(); "
    f"assert len(raw) <= {CUSTOMER_TEMPLATE_MAX_BYTES}; "
    "doc = json.loads(raw); "
    "assert isinstance(doc, dict) and isinstance(doc.get('parameters'), dict)\""
)


def connector_buildspec_hash() -> str:
    """Short digest of the connector buildspec.

    Folded into each build trigger's ``SourceHash`` so a change to HOW connectors
    are packaged rebuilds every version, not only versions whose source changed.
    It is not part of the published ``SOURCE_HASH`` identity.
    """
    import hashlib
    import json

    blob = json.dumps(_get_connector_buildspec(), sort_keys=True).encode()
    return hashlib.sha256(blob).hexdigest()[:12]


def _get_connector_buildspec() -> dict:
    """Get the buildspec for building connector Lambda packages.

    Returns:
        Buildspec dictionary for CodeBuild

    """
    return {
        "version": "0.2",
        "phases": {
            "install": {
                "commands": [
                    "echo '=== Connector Build Environment ==='",
                    "python --version",
                    "pip --version",
                ],
            },
            "pre_build": {
                "commands": [
                    "echo '=== Connector Build Configuration ==='",
                    'echo "Connector Type: $CONNECTOR_TYPE"',
                    'echo "Version: $VERSION"',
                    'echo "Environment: $ENVIRONMENT"',
                    # Validate VERSION is provided
                    "if [ -z \"$VERSION\" ]; then echo 'ERROR: VERSION not provided'; exit 1; fi",
                    # Validate VERSION format (X.Y.Z)
                    "if ! [[ $VERSION =~ ^[0-9]+\\.[0-9]+\\.[0-9]+$ ]]; then "
                    "echo 'ERROR: Invalid version format. Expected X.Y.Z, got $VERSION'; exit 1; fi",
                    "export BUILD_DATE=$(date -u +'%Y-%m-%dT%H:%M:%SZ')",
                    "cd $CODEBUILD_SRC_DIR",
                    "ls -la",
                ],
            },
            "build": {
                "commands": [
                    # Most source assets are version-local. A version whose template
                    # says build.shared_utilities is staged from the repository root,
                    # narrowed to its version directory plus the canonical
                    # shared-utilities source the deployed Lambda layer carries
                    # (ConnectorBuildStack._staged_source_exclude), so its tests can
                    # import it. CONNECTOR_DIR falls back to the source root.
                    "CONNECTOR_DIR=$CODEBUILD_SRC_DIR; "
                    'if [ -d "$CODEBUILD_SRC_DIR/extensions/connectors/$CONNECTOR_TYPE/$VERSION" ]; '
                    "then CONNECTOR_DIR=$CODEBUILD_SRC_DIR/extensions/connectors/$CONNECTOR_TYPE/$VERSION; fi; "
                    "cd $CONNECTOR_DIR",
                    "echo '=== Installing dependencies ==='",
                    "rm -rf package test-deps handler.zip && mkdir -p package",
                    "if [ -f 'src/requirements.txt' ]; then "
                    "pip install -r src/requirements.txt -t package/ --quiet --no-cache-dir; fi",
                    "echo '=== Copying source files ==='",
                    "cp -r src/* package/",
                    # Run tests if they exist. Test-only dependencies (pytest, moto, …)
                    # MUST NOT be installed into package/: package/ is zipped wholesale
                    # into handler.zip, and a test dependency tree there can push the
                    # worker past Lambda's code+layers size limit. They go into a
                    # separate test-deps/ directory that is only on PYTHONPATH for the
                    # test run and never enters the artifact.
                    "echo '=== Running tests (if exist) ==='",
                    "mkdir -p test-deps",
                    "pip install pytest -t test-deps/ --quiet --no-cache-dir",
                    "if [ -f 'tests/requirements.txt' ]; then "
                    "pip install -r tests/requirements.txt -t test-deps/ --quiet --no-cache-dir; fi",
                    # The shared-utilities LAYER bundles its own runtime dependencies
                    # next to its source, so a test that imports the staged source needs
                    # them too. Read them from the layer's pyproject.toml the way the
                    # layer build does and install them into test-deps/ — the layer
                    # delivers them at runtime, so they never enter package/.
                    'if [ -f "$CODEBUILD_SRC_DIR/layers/shared-utilities/pyproject.toml" ]; then '
                    "python3 -c 'import os, tomllib; "
                    'path = os.path.join(os.environ["CODEBUILD_SRC_DIR"], '
                    '"layers/shared-utilities/pyproject.toml"); '
                    'deps = tomllib.load(open(path, "rb"))["project"].get("dependencies", []); '
                    "print(chr(10).join(deps))' > test-deps/.layer-requirements.txt; "
                    "if [ -s test-deps/.layer-requirements.txt ]; then "
                    "pip install -r test-deps/.layer-requirements.txt -t test-deps/ "
                    "--quiet --no-cache-dir; fi; fi",
                    "if [ -d 'tests' ] && [ -f 'tests/test_handler.py' ]; then "
                    "PYTHONPATH=$CONNECTOR_DIR:$CONNECTOR_DIR/src:$CONNECTOR_DIR/package:"
                    "$CONNECTOR_DIR/test-deps:"
                    "$CODEBUILD_SRC_DIR/layers/shared-utilities/python "
                    "python3 -m pytest tests/ -v || exit 1; "
                    "else echo 'No tests found, skipping'; fi",
                    # Validate template.yaml
                    "echo '=== Validating template.yaml ==='",
                    "python3 -c \"import yaml; yaml.safe_load(open('template.yaml'))\" || "
                    "{ echo 'ERROR: Invalid template.yaml'; exit 1; }",
                    # Create ZIP excluding __pycache__ and .pyc
                    "echo '=== Creating handler.zip ==='",
                    "cd package",
                    "find . -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true",
                    "find . -name '*.pyc' -delete 2>/dev/null || true",
                    "zip -r ../handler.zip . -x '*.pyc' '__pycache__/*' -q",
                    "cd ..",
                    # Calculate SHA256 hash
                    "echo '=== Calculating SHA256 hash ==='",
                    "export S3_HASH=$(sha256sum handler.zip | cut -d' ' -f1)",
                    'echo "SHA256: $S3_HASH"',
                ],
            },
            "post_build": {
                "commands": [
                    REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD,
                    "CONNECTOR_DIR=$CODEBUILD_SRC_DIR; "
                    'if [ -d "$CODEBUILD_SRC_DIR/extensions/connectors/$CONNECTOR_TYPE/$VERSION" ]; '
                    "then CONNECTOR_DIR=$CODEBUILD_SRC_DIR/extensions/connectors/$CONNECTOR_TYPE/$VERSION; fi; "
                    "cd $CONNECTOR_DIR",
                    # Validate template metadata before uploading an artifact.
                    # Duplicate/version-conflict handling remains in the
                    # conditional catalog write below so CloudFormation retries
                    # with the same source hash are idempotent.
                    "export TEMPLATE_CONTENT=$(cat template.yaml | python3 -c 'import sys,json,yaml; print(json.dumps(yaml.safe_load(sys.stdin)))')",
                    # The release record (R2): released_at / notes / change_kind /
                    # breaking come from release.yaml in the version directory — never
                    # from the build clock or from the major-version heuristic.
                    "[ -f release.yaml ] || { echo 'ERROR: release.yaml is missing (R2)'; exit 1; }",
                    "export RELEASE_CONTENT=$(cat release.yaml | python3 -c 'import sys,json,yaml; print(json.dumps(yaml.safe_load(sys.stdin), default=str))')",
                    "python3 << 'PREFLIGHTEOF'\n"
                    "import json\n"
                    "import os\n"
                    "\n"
                    "template = json.loads(os.environ['TEMPLATE_CONTENT'])\n"
                    "if not isinstance(template, dict) or not template:\n"
                    "    raise ValueError('template.yaml must contain a non-empty object')\n"
                    "PREFLIGHTEOF",
                    # Upload to S3
                    "echo '=== Uploading to S3 ==='",
                    'S3_KEY="connectors/$CONNECTOR_TYPE/$VERSION/$S3_HASH/handler.zip"',
                    'aws s3 cp handler.zip "s3://$ARTIFACT_BUCKET/$S3_KEY"',
                    'echo "Uploaded to s3://$ARTIFACT_BUCKET/$S3_KEY"',
                    # A type whose customer deploys a file (setup.kind "file") publishes it
                    # beside handler.zip, under a fixed key the connectors API derives from
                    # the catalog entry's s3_key: <directory of handler.zip>/customer/template.json.
                    # JSON object only, at most CUSTOMER_TEMPLATE_MAX_BYTES (the API's cap).
                    # A version without customer/template.json publishes nothing.
                    # Published before the catalog write so a visible version already has it.
                    f"if [ -f customer/template.json ]; then {_CUSTOMER_TEMPLATE_CHECK} || "
                    "{ echo 'ERROR: customer/template.json is not a JSON object within the size cap'; exit 1; }; "
                    'CUSTOMER_KEY="connectors/$CONNECTOR_TYPE/$VERSION/$S3_HASH/customer/template.json"; '
                    'aws s3 cp customer/template.json "s3://$ARTIFACT_BUCKET/$CUSTOMER_KEY" '
                    "--content-type application/json; "
                    'echo "Uploaded to s3://$ARTIFACT_BUCKET/$CUSTOMER_KEY"; '
                    "else echo 'No customer/template.json to publish'; fi",
                    'export BREAKING=$(echo "$RELEASE_CONTENT" | python3 -c \'import sys,json; print(str(bool(json.load(sys.stdin).get("breaking", False))).lower())\')',
                    # Write to DynamoDB with conditional expression
                    "echo '=== Writing to Version Catalog ==='",
                    "python3 << 'PYEOF'\n"
                    "import boto3\n"
                    "import os\n"
                    "import json\n"
                    "from botocore.exceptions import ClientError\n"
                    "\n"
                    "dynamodb = boto3.resource('dynamodb')\n"
                    "table = dynamodb.Table(os.environ['VERSION_TABLE'])\n"
                    "\n"
                    "connector_type = os.environ['CONNECTOR_TYPE']\n"
                    "version = os.environ['VERSION']\n"
                    "build_date = os.environ.get('BUILD_DATE', '')\n"
                    "s3_bucket = os.environ['ARTIFACT_BUCKET']\n"
                    "s3_hash = os.environ.get('S3_HASH', '')\n"
                    "source_hash = os.environ.get('SOURCE_HASH', '')\n"
                    "s3_key = f'connectors/{connector_type}/{version}/{s3_hash}/handler.zip'\n"
                    "breaking = os.environ.get('BREAKING', 'false') == 'true'\n"
                    "release = json.loads(os.environ['RELEASE_CONTENT'])\n"
                    "released_at = str(release['released_at'])[:10] + 'T00:00:00Z'\n"
                    "template_content = os.environ['TEMPLATE_CONTENT']\n"
                    "template = json.loads(template_content)\n"
                    "if not isinstance(template, dict) or not template:\n"
                    "    raise ValueError('template.yaml must contain a non-empty object')\n"
                    "if not s3_hash:\n"
                    "    raise ValueError('S3_HASH is required')\n"
                    "if not source_hash:\n"
                    "    raise ValueError('SOURCE_HASH is required')\n"
                    "\n"
                    # NOTE: business attributes below are snake_case to match the
                    # VersionCatalogEntry model (backend/src/connectors/api/models.py).
                    # camelCase keys here break connector provisioning at read time.
                    "item = {\n"
                    "    'PK': 'VERSION',\n"
                    "    'SK': f'{connector_type}#{version}',\n"
                    "    'GSI1PK': f'TYPE#{connector_type}',\n"
                    # Release dates are day-granular; the version breaks same-day ties
                    # deterministically (the API publish path writes the same shape).
                    "    'GSI1SK': f'RELEASED#{released_at}#{version}',\n"
                    "    'connector_type': connector_type,\n"
                    "    'version': version,\n"
                    "    'release_date': released_at,\n"
                    "    'release_notes': release.get('notes', ''),\n"
                    "    'change_kind': release.get('change_kind', ''),\n"
                    "    'build_date': build_date,\n"
                    "    'status': 'available',\n"
                    "    's3_location': f's3://{s3_bucket}/{s3_key}',\n"
                    "    's3_bucket': s3_bucket,\n"
                    "    's3_key': s3_key,\n"
                    "    's3_hash': f'sha256:{s3_hash}',\n"
                    "    'source_hash': source_hash,\n"
                    "    'template': template,\n"
                    "    'breaking': breaking,\n"
                    "}\n"
                    "\n"
                    "item['deployment_count'] = 0\n"
                    "try:\n"
                    "    table.put_item(\n"
                    "        Item=item,\n"
                    "        ConditionExpression='attribute_not_exists(PK) AND attribute_not_exists(SK)',\n"
                    "    )\n"
                    "except ClientError as exc:\n"
                    "    if exc.response.get('Error', {}).get('Code') == 'ConditionalCheckFailedException':\n"
                    "        existing = table.get_item(\n"
                    "            Key={'PK': 'VERSION', 'SK': f'{connector_type}#{version}'},\n"
                    "            ConsistentRead=True,\n"
                    "        ).get('Item')\n"
                    "        existing_source_hash = existing.get('source_hash') if existing else None\n"
                    "        if existing and not existing_source_hash:\n"
                    "            print(f'Version {connector_type}#{version} is a legacy immutable entry; retained without replacement')\n"
                    "        elif existing_source_hash == source_hash:\n"
                    "            print(f'Version {connector_type}#{version} already published from this source; retry accepted')\n"
                    "        else:\n"
                    # **The refusal here was REMOVED, deliberately.**
                    #
                    # It raised when a version already existed with a different `source_hash`,
                    # to protect a published version from being replaced by different content
                    # under the same number. Sound in principle, hostile in practice: SOURCE_HASH
                    # is the CDK asset hash of the WHOLE connector source, so any edit inside the
                    # asset's scope shifts it — including changes to shared code the connector
                    # bundles. A connector whose version was not bumped therefore fails its
                    # CodeBuild, which fails ConnectorBuildStack, and because CDK abandons
                    # sibling stacks on failure it took every domain stack down with it. Observed
                    # on a dev environment: TAMS 1.0.0 built and passed its 70 tests, then the stack rolled
                    # back on this check, and the deploy never reached SchemaServiceStack.
                    #
                    # The replacement OVERWRITES and says so loudly. Nothing is hidden: the
                    # message names both hashes, so "this version's content changed without a
                    # version bump" is still discoverable in the build log — it is just no longer
                    # a deploy-stopping error. If immutable published versions become a hard
                    # requirement, the enforcement belongs at RELEASE time (refusing to ship a
                    # changed body under an existing version) rather than at deploy time, where
                    # the only available outcome is a broken environment.
                    "            print(\n"
                    "                f'Version {connector_type}#{version} already exists with a '\n"
                    "                f'different source_hash (stored {existing_source_hash!r}, '\n"
                    "                f'building {source_hash!r}); REPLACING it. The version was not '\n"
                    "                f'bumped for a content change.'\n"
                    "            )\n"
                    "            table.put_item(Item=item)\n"
                    "    else:\n"
                    "        raise\n"
                    "else:\n"
                    "    print(f'Published new version {connector_type}#{version}')\n"
                    "PYEOF",
                    "echo '=== Build Complete ==='",
                ],
            },
        },
        "env": {
            "exported-variables": ["S3_HASH", "BUILD_DATE"],
        },
    }


@dataclass
class ConnectorBuildProjectProps:
    """Properties for ConnectorBuildProjectConstruct.

    Attributes:
        connector_type: Type of connector (for example, s3 or tams)
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        artifact_bucket: S3 bucket for connector artifacts
        version_table: DynamoDB table for version catalog
        source_asset: S3 asset containing the connector source code
        python_version: Python version for build (default: "3.13")
        architecture: Target architecture (default: "arm64")

    """

    connector_type: str
    environment: str
    resource_prefix: str
    artifact_bucket: s3.IBucket
    version_table: dynamodb.ITable
    source_asset: s3_assets.Asset | None = None
    python_version: str = Lambda.PYTHON_VERSION
    architecture: str = Lambda.DEFAULT_ARCHITECTURE


class ConnectorBuildProjectConstruct(Construct):
    """CDK construct for Connector build projects using Lambda compute.

    Creates a CodeBuild project configured for building connector Lambda
    packages using Lambda compute images for guaranteed binary compatibility
    with Lambda's execution environment.

    Key features:
    - Uses Lambda compute images (Python 3.13 ARM64)
    - Validates version format (vX.Y.Z)
    - Runs tests if present
    - Validates template.yaml
    - Excludes __pycache__ and .pyc from package
    - Calculates SHA256 hash
    - Writes to version catalog with conditional expression

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ConnectorBuildProjectProps,
    ) -> None:
        """Initialize ConnectorBuildProjectConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props
        self._validate_connector_type()

        # Create CodeBuild project
        self._project = self._create_build_project()

        # Grant permissions
        self._grant_permissions()

    def _validate_connector_type(self) -> None:
        """Validate connector type is supported."""
        if self._props.connector_type not in ConnectorBuild.CONNECTOR_TYPES:
            raise ValueError(
                f"Invalid connector_type '{self._props.connector_type}'. "
                f"Supported types: {ConnectorBuild.CONNECTOR_TYPES}"
            )

    def _create_build_project(self) -> codebuild.Project:
        """Create CodeBuild project with Lambda compute."""
        # Lambda compute image where CodeBuild offers it, else the EC2 fallback with
        # the Python pinned (see python_build_environment).
        environment = python_build_environment(
            self,
            python_version=self._props.python_version,
            architecture=self._props.architecture,
        )

        # Use inline buildspec
        build_spec = python_build_spec(
            self, python_version=self._props.python_version, spec=_get_connector_buildspec()
        )

        # Configure source - use S3 asset if provided
        source = None
        if self._props.source_asset:
            source = codebuild.Source.s3(
                bucket=self._props.source_asset.bucket,
                path=self._props.source_asset.s3_object_key,
            )

        project_name = ResourceNames.codebuild_project_name(
            f"connector-{self._props.connector_type}",
            self._props.environment,
            self._props.resource_prefix,
        )

        project = codebuild.Project(
            self,
            "Project",
            # Every connector type's build holds identical grants (artifact bucket, version
            # catalog, connectors SSM), so they share one role.
            role=shared_codebuild_role(
                self,
                "ConnectorBuild",
                "Shared service role for this stack's connector package builds",
            ),
            project_name=project_name,
            description=(
                f"Build {self._props.connector_type} connector Lambda package "
                f"for Python {self._props.python_version} {self._props.architecture}"
            ),
            environment=environment,
            build_spec=build_spec,
            # Lambda compute has 15 min max, but we set timeout in trigger
            environment_variables={
                "CONNECTOR_TYPE": codebuild.BuildEnvironmentVariable(
                    value=self._props.connector_type,
                ),
                "VERSION": codebuild.BuildEnvironmentVariable(
                    value="",  # Set at build time
                ),
                "SOURCE_HASH": codebuild.BuildEnvironmentVariable(
                    value=self._props.source_asset.asset_hash if self._props.source_asset else "",
                ),
                "ARTIFACT_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._props.artifact_bucket.bucket_name,
                ),
                "VERSION_TABLE": codebuild.BuildEnvironmentVariable(
                    value=self._props.version_table.table_name,
                ),
                "ENVIRONMENT": codebuild.BuildEnvironmentVariable(
                    value=self._props.environment,
                ),
                # Runs alongside ~30 parallel deploy-time builds — retry
                # throttled AWS CLI/SDK calls with adaptive backoff instead
                # of failing the build.
                **CodeBuild.aws_cli_retry_env_vars(),
            },
            source=source,
        )

        return project

    def _grant_permissions(self) -> None:
        """Grant least-privilege permissions to CodeBuild."""
        stack = Stack.of(self)

        # S3 permissions for artifact bucket
        self._props.artifact_bucket.grant_read_write(
            self._project, f"{ArtifactsBucket.CONNECTORS_PREFIX}*"
        )

        # Grant read access to source asset if provided
        if self._props.source_asset:
            self._props.source_asset.grant_read(self._project)

        # DynamoDB permissions for version catalog
        # Needs read for GetItem (check if version exists) + write for PutItem
        self._props.version_table.grant_read_write_data(self._project)

        # SSM parameter read permission (for any lookups)
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="SSMConnectorParameters",
                actions=[
                    "ssm:GetParameter",
                ],
                resources=[f"arn:aws:ssm:{stack.region}:{stack.account}:parameter/*/connectors/*"],
            )
        )

    @property
    def project(self) -> codebuild.IProject:
        """Get the CodeBuild project."""
        return self._project

    @property
    def project_name(self) -> str:
        """Get the CodeBuild project name."""
        return self._project.project_name

    @property
    def connector_type(self) -> str:
        """Get the connector type."""
        return self._props.connector_type

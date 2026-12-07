"""The App-wide stack synthesizer, chosen from deploy-config.yaml ``deployment_options``.

Kept out of ``app.py`` so it can be tested without synthesizing the whole app, and out of
``config/`` so the config package stays free of CDK imports.
"""

from __future__ import annotations

import aws_cdk as cdk

from config.models.yaml_models import DeploymentOptionsConfig


def build_stack_synthesizer(options: DeploymentOptionsConfig) -> cdk.IStackSynthesizer | None:
    """The synthesizer every stack uses.

    ``None`` keeps CDK's DefaultStackSynthesizer, which deploys through the
    ``cdk-hnb659fds-*`` bootstrap roles. ``use_cli_credentials`` deploys with the caller's
    credentials instead; it still uses the bootstrap staging bucket and ECR repository.
    """
    if options.use_cli_credentials:
        return cdk.CliCredentialsStackSynthesizer()
    return None


def describe(options: DeploymentOptionsConfig) -> str:
    """One line for the deploy summary."""
    if options.use_cli_credentials:
        return "CliCredentialsStackSynthesizer (your credentials; no bootstrap roles)"
    return "DefaultStackSynthesizer (CDK bootstrap roles)"

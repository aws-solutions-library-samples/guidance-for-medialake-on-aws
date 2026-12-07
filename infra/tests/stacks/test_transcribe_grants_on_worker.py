"""The Transcribe grants must sit on the role that actually submits the job.

This guards a failure that unit tests structurally cannot catch and that a live
deploy found: the batch-transcription submit moved out of the API function and
into the async job worker when `POST /models/transcribe` was retired, but the IAM
grant stayed behind on the API function. The job was then accepted by the service
and rejected by IAM:

    User: ...<prefix>-<env>-models-async-job-worker is not authorized to perform:
    transcribe:StartTranscriptionJob

Nothing in the TypeScript suite can see this — those tests mock the Transcribe
client, so the code under test never needs a credential — and the failure surfaces
only after a real submit against real IAM. Hence a template assertion.

Asserted on the SYNTHESIZED template rather than on the construct, because the
thing that was wrong was which role the policy attached to, and only the template
answers that.
"""

from __future__ import annotations

import json

import pytest

TRANSCRIBE_ACTIONS = {
    "transcribe:StartTranscriptionJob",
    "transcribe:GetTranscriptionJob",
}


def _policies_granting(template: dict, actions: set[str]) -> list[tuple[str, list]]:
    """Every IAM policy in the template granting any of ``actions``, with its roles."""
    found = []
    for logical_id, resource in template.get("Resources", {}).items():
        if resource.get("Type") != "AWS::IAM::Policy":
            continue
        document = resource.get("Properties", {}).get("PolicyDocument", {})
        for statement in document.get("Statement", []):
            granted = statement.get("Action")
            granted = [granted] if isinstance(granted, str) else (granted or [])
            if actions & set(granted):
                found.append((logical_id, resource["Properties"].get("Roles", [])))
                break
    return found


def _role_refs(roles: list) -> set[str]:
    """The logical ids of the roles a policy attaches to."""
    refs = set()
    for role in roles:
        if isinstance(role, dict) and "Ref" in role:
            refs.add(role["Ref"])
        elif isinstance(role, str):
            refs.add(role)
    return refs


def test_transcribe_is_granted_to_the_async_worker_not_the_api(models_service_template):
    """The submit runs in the worker, so the worker's role must carry the grant."""
    granting = _policies_granting(models_service_template, TRANSCRIBE_ACTIONS)
    assert granting, (
        "no IAM policy grants transcribe:StartTranscriptionJob. Batch transcription "
        "submits from the async job worker (processors/transcribe.ts); without the "
        "grant every job fails with AccessDenied at submit time."
    )

    roles = set()
    for _logical_id, attached in granting:
        roles |= _role_refs(attached)

    worker_roles = {r for r in roles if "AsyncJobWorker" in r}
    assert worker_roles, (
        "transcribe:StartTranscriptionJob is granted, but not to the async job "
        f"worker's role. Roles found: {sorted(roles)}. The worker is what calls "
        "StartTranscriptionJob, so the grant has to be on its execution role — "
        "granting the API function instead is what caused the live AccessDenied."
    )


def test_media_read_is_granted_to_the_async_worker(models_service_template):
    """Transcribe reads the media as the CALLER, which is now the worker.

    Without this the job is accepted and then fails INSIDE Transcribe with an S3
    error attributed to the job rather than to a missing grant — a much harder
    failure to read than an outright AccessDenied.
    """
    granting = _policies_granting(models_service_template, {"s3:GetObject"})
    roles = set()
    for _logical_id, attached in granting:
        roles |= _role_refs(attached)
    assert {r for r in roles if "AsyncJobWorker" in r}, (
        "s3:GetObject is not granted to the async job worker's role; Transcribe "
        f"reads the media with the submitter's credentials. Roles found: {sorted(roles)}"
    )


@pytest.fixture(scope="module")
def models_service_template() -> dict:
    """The synthesized ModelsServiceStack template.

    ``cdk.out`` ACCUMULATES: it keeps templates from every prefix ever synthesized in this
    checkout, so a glob can match several stacks that differ by generations of code. Taking
    the first alphabetically made this assertion depend on which prefix happened to sort
    first, and a stale template from an earlier account produced a confident, completely
    false failure — it reported the Transcribe grant sitting on the API role long after the
    fix had moved it to the worker, because the file it read predated the fix.

    The newest template by mtime is the one the current synth wrote, so that is the one
    asserted against. Kept as a skip rather than a hard failure when nothing is there: this
    reads an artifact it does not produce.
    """
    from pathlib import Path

    # infra/tests/stacks/<file> → parents[3] is the repo root, which is where
    # `cdk synth` writes cdk.out (matching REPO_ROOT in
    # tests/test_no_secrets_in_lambda_env.py).
    repo_root = Path(__file__).resolve().parents[3]
    candidates = sorted(
        repo_root.glob("cdk.out/*-ModelsServiceStack.template.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        pytest.skip("no synthesized ModelsServiceStack template in cdk.out — run `cdk synth` first")
    return json.loads(candidates[0].read_text(encoding="utf-8"))
